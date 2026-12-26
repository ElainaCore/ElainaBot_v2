"""配置文件读写 (YAML 注释保留 + JSON) + 插件机器人绑定"""

import contextlib
import json
import math
import os
import re
from pathlib import Path

import yaml
from aiohttp import web

from web.tools._plugin_mgr.shared import (
    create_backup_archive,
    detect_config_format,
    get_mm,
    get_pm,
    is_config_file,
    list_config_files,
    log,
    modules_dir,
    plugins_dir,
    validate_config_path,
)
from web.tools._zipsafe import extension_install_lock, is_within


def _scalar(value):
    return value is None or isinstance(value, str | bool | int) or (isinstance(value, float) and math.isfinite(value))


def _selector(spec):
    """将简写列表和完整声明统一成带类型的选项，忽略不支持的 YAML 值。"""
    if isinstance(spec, list):
        spec = {'options': spec}
    if not isinstance(spec, dict) or not isinstance(spec.get('options'), list):
        return None
    options = []
    for item in spec['options']:
        if not isinstance(item, dict):
            item = {'value': item}
        if 'value' not in item or not _scalar(item['value']):
            continue
        option = {k: item[k] for k in ('label', 'group', 'suffix_from') if isinstance(item.get(k), str)}
        option['value'] = item['value']
        if isinstance(item.get('aliases'), list):
            option['aliases'] = [alias for alias in item['aliases'] if _scalar(alias)]
        options.append(option)
    if not options:
        return None
    result = {k: spec[k] for k in ('label', 'help') if isinstance(spec.get(k), str)}
    if 'default' in spec and _scalar(spec['default']):
        result['default'] = spec['default']
    return {**result, 'options': options}


def _read_selectors(abs_path):
    """按插件或模块及 data 下的文件名读取声明，不加载扩展代码。"""
    path = Path(abs_path)
    owner = path.parent.parent
    if path.parent.name != 'data' or owner.parent not in (Path(plugins_dir()).absolute(), Path(modules_dir()).absolute()):
        return {}
    declaration = owner / 'config.options.yaml'
    if not declaration.is_file() or not is_within(owner.parent, owner) or not is_within(owner, declaration) or not is_within(owner, path):
        return {}
    try:
        declarations = yaml.safe_load(declaration.read_text(encoding='utf-8'))
        fields = declarations.get(path.name) if isinstance(declarations, dict) else None
        if isinstance(fields, dict):
            return {key: rule for key, spec in fields.items() if isinstance(key, str) and key and (rule := _selector(spec))}
    except (OSError, UnicodeError, yaml.YAMLError, ValueError, RecursionError) as exc:
        log.debug(f'读取配置选择器失败 {declaration}: {exc}')
    return {}


# ==================== YAML 序列化 (保留注释) ====================


def _ys(v):
    """YAML 标量序列化, 必要时加引号"""
    if v is None:
        return 'null'
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if not isinstance(v, str):
        return str(v)
    # 保留字符串类型，避免带注释的配置在保存时将 '1'、'false' 等转成数字或布尔值。
    if '\n' in v or '\r' in v:
        return json.dumps(v, ensure_ascii=False)
    return yaml.safe_dump(v, allow_unicode=True, width=float('inf')).removesuffix('\n...\n').rstrip()


def _rebuild_yaml(data, cmt, pre='', ind=0):
    """以原始注释字典重建 YAML 文本 (保留行尾/上方注释)"""
    if not isinstance(data, dict):
        return []
    out, pad = [], '  ' * ind
    for k, v in data.items():
        p = f'{pre}.{k}' if pre else k
        c = cmt.get(p, '')
        if isinstance(v, dict):
            if c:
                out.append(f'{pad}# {c}')
            out.append(f'{pad}{k}:')
            out.extend(_rebuild_yaml(v, cmt, p, ind + 1))
        elif isinstance(v, list):
            if c:
                out.append(f'{pad}# {c}')
            if not v:
                out.append(f'{pad}{k}: []')
            else:
                out.append(f'{pad}{k}:')
                cp = '  ' * (ind + 1)
                for it in v:
                    if isinstance(it, dict):
                        for i, (ik, iv) in enumerate(it.items()):
                            out.append(f'{cp}{"- " if not i else "  "}{ik}: {_ys(iv)}')
                    else:
                        out.append(f'{cp}- {_ys(it)}')
        else:
            s = _ys(v)
            out.append(f'{pad}{k}: {s}  # {c}' if c else f'{pad}{k}: {s}')
    return out


def _extract_yaml_comments(raw_text):
    """从 YAML 原文提取注释 → {key_path: comment} 扁平 dict"""
    comments = {}
    pending_comment = None
    path_stack = []  # [(indent, key)]

    for line in raw_text.split('\n'):
        stripped = line.rstrip()
        if not stripped:
            pending_comment = None
            continue

        m_comment = re.match(r'^(\s*)#\s*(.*)', stripped)
        if m_comment:
            pending_comment = m_comment.group(2).strip()
            continue

        m_kv = re.match(r'^(\s*)([A-Za-z_][\w]*)\s*:', stripped)
        if not m_kv:
            pending_comment = None
            continue

        indent = len(m_kv.group(1))
        key = m_kv.group(2)
        while path_stack and path_stack[-1][0] >= indent:
            path_stack.pop()

        inline = ''
        m_inline = re.search(r'#\s*(.+)$', stripped)
        if m_inline:
            before_hash = stripped[: m_inline.start()].rstrip()
            if ':' in before_hash:
                inline = m_inline.group(1).strip()

        comment = inline or pending_comment or ''
        if comment:
            full_path = '.'.join([p[1] for p in path_stack] + [key])
            comments[full_path] = comment

        path_stack.append((indent, key))
        pending_comment = None
    return comments


# ==================== 配置读取/保存 ====================


async def handle_read_config(request: web.Request):
    body = await request.json()
    if not body.get('path', ''):
        return web.json_response({'success': False, 'message': '缺少路径'}, status=400)
    abs_path, err = validate_config_path(body['path'])
    if err:
        return err
    if not os.path.isfile(abs_path):
        return web.json_response({'success': False, 'message': '文件不存在'}, status=404)
    if not is_config_file(abs_path):
        return web.json_response({'success': False, 'message': '不支持的配置文件类型'}, status=400)

    ext = os.path.splitext(abs_path)[1].lower()
    fmt = detect_config_format(ext)
    try:
        with open(abs_path, encoding='utf-8') as f:
            raw = f.read()
    except Exception as e:
        return web.json_response({'success': False, 'message': str(e)}, status=500)

    parsed, comments = None, {}
    if fmt == 'yaml':
        with contextlib.suppress(Exception):
            parsed = yaml.safe_load(raw)
            comments = _extract_yaml_comments(raw)
    elif fmt == 'json':
        with contextlib.suppress(Exception):
            parsed = json.loads(raw)

    return web.json_response(
        {
            'success': True,
            'format': fmt,
            'raw': raw,
            'parsed': parsed,
            'comments': comments,
            'selectors': _read_selectors(abs_path) if fmt in ('yaml', 'json') else {},
            'filename': os.path.basename(abs_path),
        }
    )


async def handle_save_config(request: web.Request):
    body = await request.json()
    content = body.get('content')
    fmt = body.get('format', 'raw')
    if not body.get('path', '') or content is None:
        return web.json_response({'success': False, 'message': '缺少参数'}, status=400)
    abs_path, err = validate_config_path(body['path'])
    if err:
        return err
    if not is_config_file(abs_path):
        return web.json_response({'success': False, 'message': '不支持的配置文件类型'}, status=400)

    mdir = os.path.abspath(modules_dir())
    if not is_within(mdir, abs_path):
        return await _save_config(abs_path, content, fmt)

    mod_name = os.path.relpath(abs_path, mdir).split(os.sep)[0]
    mm = get_mm()
    # 读取旧配置、写入及自动重载必须针对同一版本，避免与市场更新交错。
    async with extension_install_lock(os.path.join(mdir, mod_name)):
        if mm is not get_mm() or getattr(mm, 'closing', False):
            return web.json_response({'success': False, 'message': '框架正在关闭或已重启'}, status=503)
        if not is_within(mdir, abs_path):
            return web.json_response({'success': False, 'message': '无效路径'}, status=403)
        return await _save_config(abs_path, content, fmt, mm, mod_name)


async def _save_config(abs_path, content, fmt, mm=None, mod_name=''):
    if fmt == 'yaml':
        try:
            parsed = yaml.safe_load(content)
        except Exception as e:
            return web.json_response({'success': False, 'message': f'YAML 格式错误: {e}'}, status=400)
        if isinstance(parsed, dict) and os.path.isfile(abs_path):
            try:
                with open(abs_path, encoding='utf-8') as f:
                    old_comments = _extract_yaml_comments(f.read())
                if old_comments:
                    content = '\n'.join(_rebuild_yaml(parsed, old_comments)) + '\n'
            except Exception as e:
                log.debug(f'YAML 注释保留失败: {e}')
    elif fmt == 'json':
        try:
            data = json.loads(content)
            content = json.dumps(data, ensure_ascii=False, indent=2)
        except Exception as e:
            return web.json_response({'success': False, 'message': f'JSON 格式错误: {e}'}, status=400)

    backup = create_backup_archive(abs_path, category='config') if os.path.isfile(abs_path) else None

    try:
        with open(abs_path, 'w', encoding='utf-8') as f:
            f.write(content)
    except Exception as e:
        return web.json_response({'success': False, 'message': str(e)}, status=500)

    # 自动重载所属模块
    reloaded = ''
    if mm and mm.is_enabled(mod_name):
        try:
            if await mm.reload(mod_name):
                reloaded = mod_name
        except Exception as e:
            log.warning(f'模块 {mod_name} 重载失败: {e}')

    msg = f'配置已保存, 模块 {reloaded} 已重载' if reloaded else '配置已保存'
    return web.json_response(
        {'success': True, 'message': msg, 'backup': backup.replace('\\', '/') if backup else None}
    )


# ==================== 插件 data/ 配置文件列表 ====================


async def handle_plugin_config_files(request: web.Request):
    body = await request.json()
    plugin_name = body.get('name', '')
    if not plugin_name:
        return web.json_response({'success': False, 'message': '缺少插件名'}, status=400)
    plugin_dir = os.path.join(plugins_dir(), plugin_name)
    files = list_config_files(os.path.join(plugin_dir, 'data'))
    return web.json_response({'success': True, 'config_files': files})


# ==================== 插件机器人绑定 ====================


async def handle_get_plugin_bots(request: web.Request):
    pm = get_pm()
    if not pm:
        return web.json_response({'success': False, 'message': '框架未启动或插件管理器未初始化'}, status=503)
    return web.json_response({'success': True, 'plugin_bots': pm.get_plugin_bots()})


async def handle_set_plugin_bots(request: web.Request):
    """body: {"plugin_bots": {"插件名或插件名/文件名": ["appid1", ...]}} 空列表=不限制"""
    pm = get_pm()
    if not pm:
        return web.json_response({'success': False, 'message': '框架未启动或插件管理器未初始化'}, status=503)
    body = await request.json()
    data = body.get('plugin_bots')
    if not isinstance(data, dict):
        return web.json_response({'success': False, 'message': 'plugin_bots 必须为 dict'}, status=400)
    try:
        pm.set_plugin_bots(data)
    except (OSError, UnicodeError, yaml.YAMLError) as e:
        log.error(f'保存插件机器人绑定失败: {e}')
        return web.json_response({'success': False, 'message': '保存插件机器人绑定失败，请查看框架日志'}, status=500)
    return web.json_response({'success': True, 'message': '插件机器人绑定已保存'})
