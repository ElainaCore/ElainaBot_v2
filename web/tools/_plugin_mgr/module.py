"""模块管理 — scan/toggle/upload + 元数据 + 配置文件列表"""

import contextlib
import json
import os
import re
import tempfile
import zipfile
from datetime import datetime
from typing import cast

from aiohttp import BodyPartReader, web

from core.base.python_source import read_dict_assignment
from core.module.manager import ModuleManager
from web.tools._plugin_mgr.shared import (
    bot_manager,
    get_mm,
    list_config_files,
    modules_dir,
)
from web.tools._zipsafe import extension_install_lock, is_within, replace_staged_dir, staged_zip

_SAFE_MODULE_NAME = re.compile(r'^[\w .-]+$')


def _manager_unavailable(mm):
    """等待上传或目录锁期间可能已经进入停机，旧请求不能操作新实例。"""
    return mm is not get_mm() or getattr(mm, 'closing', False)


def _module_unavailable_response():
    return web.json_response({'success': False, 'message': '模块管理器不可用，框架可能正在关闭或重启'}, status=503)


# ==================== 元数据读取 ====================


def _read_module_meta(entry_path):
    """通过 AST 读取 main.py 中的 __module_meta__"""
    return read_dict_assignment(entry_path, '__module_meta__') or {}


# ==================== 扫描 ====================


def _scan_modules():
    """扫描所有模块, 包含运行时状态"""
    mdir = modules_dir()
    result = []
    if not os.path.isdir(mdir):
        return result

    runtime, persist_map = {}, {}
    mm = get_mm()
    if mm:
        for m in mm.list_modules():
            runtime[m['name']] = m
    enabled_file = os.path.join(mdir, 'modules_enabled.json')
    if os.path.isfile(enabled_file):
        try:
            with open(enabled_file, encoding='utf-8') as f:
                persist_map = json.load(f) or {}
        except (OSError, ValueError):
            pass

    for name in sorted(os.listdir(mdir)):
        mod_dir = os.path.join(mdir, name)
        if not os.path.isdir(mod_dir) or name.startswith('_'):
            continue
        entry = os.path.join(mod_dir, 'main.py')
        if not os.path.isfile(entry):
            continue

        meta = _read_module_meta(entry)
        config_files = list_config_files(os.path.join(mod_dir, 'data'))
        rt = runtime.get(name, {})
        mtime = datetime.fromtimestamp(os.path.getmtime(entry)).strftime('%Y-%m-%d %H:%M:%S')

        result.append(
            {
                'name': name,
                'display_name': meta.get('name') or rt.get('display_name') or name,
                'description': meta.get('description') or rt.get('description', ''),
                'version': meta.get('version') or rt.get('version', '1.0.0'),
                'author': meta.get('author') or rt.get('author', ''),
                'enabled': rt.get('enabled', False),
                'persist_enabled': rt.get('persist_enabled', persist_map.get(name, False)),
                'error': rt.get('error'),
                'last_modified': mtime,
                'config_files': config_files,
            }
        )
    return result


async def handle_scan_modules(request: web.Request):
    return web.json_response({'success': True, 'modules': _scan_modules()})


# ==================== 启停 ====================


async def handle_module_toggle(request: web.Request):
    body = await request.json()
    name = body.get('name', '')
    action = body.get('action', '')
    if not name or action not in ('enable', 'disable'):
        return web.json_response({'success': False, 'message': '参数错误'}, status=400)
    if not bot_manager():
        return web.json_response({'success': False, 'message': '框架未启动'}, status=503)
    mm = get_mm()
    if not mm or getattr(mm, 'closing', False):
        return _module_unavailable_response()
    try:
        # 切换期间目录可能处于暂存版本，等安装完成或回滚后再操作。
        async with extension_install_lock(os.path.join(modules_dir(), name)):
            if _manager_unavailable(mm):
                return _module_unavailable_response()
            ok = await mm.enable(name) if action == 'enable' else await mm.disable(name)
        if _manager_unavailable(mm):
            return _module_unavailable_response()
        if action == 'disable' and not ok:
            return web.json_response({'success': True, 'message': f'模块 {name} 已关闭'})
        if ok:
            verb = '开启' if action == 'enable' else '关闭'
            return web.json_response({'success': True, 'message': f'模块 {name} 已{verb}'})
        return web.json_response({'success': False, 'message': '操作失败'})
    except Exception as e:
        return web.json_response({'success': False, 'message': str(e)}, status=500)


# ==================== 上传 ====================


async def handle_module_upload(request: web.Request):
    """在暂存目录中按运行加载器的规则验证模块 ZIP。"""
    mm = get_mm()
    reader = await request.multipart()
    field = cast(BodyPartReader, await reader.next())
    if not field or field.name != 'file':
        return web.json_response({'success': False, 'message': '缺少文件'}, status=400)

    filename = field.filename or ''
    if not filename.lower().endswith('.zip'):
        return web.json_response({'success': False, 'message': '仅支持 zip 格式'}, status=400)

    tmp = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix='.zip') as tmp:
            while True:
                chunk = await field.read_chunk()
                if not chunk:
                    break
                tmp.write(chunk)

        if not zipfile.is_zipfile(tmp.name):
            return web.json_response({'success': False, 'message': '无效的 zip 文件'}, status=400)

        mdir = modules_dir()
        os.makedirs(mdir, exist_ok=True)
        with zipfile.ZipFile(tmp.name) as zf, staged_zip(zf, mdir) as stage:
            source = stage
            if not os.path.isfile(os.path.join(stage, 'main.py')):
                with os.scandir(stage) as entries:
                    wrappers = [entry.path for entry in entries if entry.is_dir()]
                if len(wrappers) != 1 or not os.path.isfile(os.path.join(wrappers[0], 'main.py')):
                    return web.json_response({'success': False, 'message': '模块安装包缺少入口 main.py'}, status=400)
                source = wrappers[0]

            try:
                if ModuleManager.inspect_directory(source) is None:
                    raise ValueError('模块安装包缺少入口 main.py')
            except (ValueError, SyntaxError) as exc:
                return web.json_response({'success': False, 'message': f'无效的模块入口: {exc}'}, status=400)
            mod_name = os.path.splitext(filename)[0]
            # 兼容使用 module.json 指定安装目录名的旧包。
            with contextlib.suppress(FileNotFoundError, ValueError):
                with open(os.path.join(source, 'module.json'), encoding='utf-8') as manifest:
                    meta = json.load(manifest)
                if isinstance(meta, dict) and meta.get('name'):
                    mod_name = meta['name']
            mod_name = str(mod_name).strip()
            if not _SAFE_MODULE_NAME.fullmatch(mod_name) or mod_name.startswith('_') or mod_name in {'.', '..'}:
                return web.json_response({'success': False, 'message': '无效模块名'}, status=400)

            target_dir = os.path.join(mdir, mod_name)
            if not is_within(mdir, target_dir):
                return web.json_response({'success': False, 'message': '无效模块路径'}, status=400)
            async with extension_install_lock(target_dir):
                if _manager_unavailable(mm):
                    return _module_unavailable_response()
                was_running = mm is not None and await mm.disable(mod_name, _persist=False)
                if _manager_unavailable(mm):
                    return _module_unavailable_response()
                try:
                    replace_staged_dir(source, target_dir)
                except OSError:
                    if was_running and mm is not None:
                        await mm.enable(mod_name, _skip_deps=True, _persist=False)
                    raise

        return web.json_response(
            {
                'success': True,
                'message': f'模块 {mod_name} 上传成功，重启后生效',
                'module_name': mod_name,
            }
        )
    except Exception as e:
        return web.json_response({'success': False, 'message': str(e)}, status=500)
    finally:
        if tmp is not None:
            with contextlib.suppress(Exception):
                os.unlink(tmp.name)
