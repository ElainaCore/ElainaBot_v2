"""插件市场 — 安装/卸载/预览/版本对比"""

import asyncio
import io
import os
import shutil
import tempfile
import zipfile
from contextlib import ExitStack, asynccontextmanager, contextmanager
from importlib.util import cache_from_source
from pathlib import Path

from aiohttp import web

from core.application import get_app
from core.base.python_source import read_dict_assignment
from core.base.tasks import finish_before_cancel, finish_in_thread
from core.module.manager import ModuleManager
from web.tools._market.fetch import (
    _download_file,
)
from web.tools._market.shared import (
    _convert_github_url,
    _github_to_archive,
    _modules_dir,
    _plugins_dir,
    _repo_raw_url,
    _safe_name,
    get_github_mirror,
    log,
)
from web.tools._zipsafe import InstallationRecoveryError, extension_install_lock, installed_path, is_runtime_cache, is_within, remove_path, staged_zip

# 共享单文件插件目录 (位于 plugins/ 下), 仅当 single 插件显式声明 alone=True 时使用
_ALONE_DIR = 'alone'
_PERSISTENT_DIRS = frozenset({'config', 'data'})
_MODULE_UNAVAILABLE = '框架正在关闭或模块管理器已变更，请稍后重试'

# 插件类型 (来源于市场清单的 type 字段, 不再依据是否有 path 推断)
TYPE_COMPLETE = 'complete'  # 完整插件: 整仓库 / 仓库内某子目录, 装到 plugins/<name>/
TYPE_SINGLE = 'single'  # 独立插件: 单/多文件, 默认装到专属目录 plugins/<name>/
TYPE_MODULE = 'module'  # 模块: 装到 modules/<name>/


def _canonical_type(item_type):
    """规范化插件类型为 complete / single / module"""
    t = (item_type or '').strip().lower()
    if t in ('module', 'mod'):
        return TYPE_MODULE
    if t in ('single', 'standalone', 'alone'):
        return TYPE_SINGLE
    return TYPE_COMPLETE


# ==================== 版本/已安装 ====================


async def _download_repo_zip(github_url, branch, mirror):
    """下载仓库 archive zip, 失败时在 main/master 分支间回退重试"""
    url = _github_to_archive(github_url, branch)
    content = await _download_file(url, mirror=mirror)
    if content is None and branch in ('main', 'master'):
        alt_url = _github_to_archive(github_url, 'master' if branch == 'main' else 'main')
        if alt_url != url:
            log.info(f'分支 {branch} 下载失败, 尝试备选分支: {alt_url}')
            content = await _download_file(alt_url, mirror=mirror)
    return content


def _alone_dir():
    """单文件插件目录 plugins/alone/"""
    return os.path.join(_plugins_dir(), _ALONE_DIR)


def _get_installed_alone_names():
    """plugins/alone/ 下的单文件插件 (文件名去掉 .py) 视为已安装插件名"""
    alone_dir = _alone_dir()
    if not os.path.isdir(alone_dir):
        return set()
    return {f[:-3] for f in os.listdir(alone_dir) if f.endswith('.py') and not f.startswith(('.', '_'))}


def _get_installed_names():
    """获取已安装的插件名列表 (独立目录 + plugins/alone/ 下的单文件插件)"""
    plugins_dir = _plugins_dir()
    if not os.path.isdir(plugins_dir):
        return set()
    names = {d for d in os.listdir(plugins_dir) if os.path.isdir(os.path.join(plugins_dir, d)) and not d.startswith(('.', '__'))}
    return names | _get_installed_alone_names()


def _get_installed_module_names():
    """获取已安装的模块目录名列表"""
    modules_dir = _modules_dir()
    if not os.path.isdir(modules_dir):
        return set()
    return {d for d in os.listdir(modules_dir) if os.path.isdir(os.path.join(modules_dir, d)) and not d.startswith(('.', '__'))}


_PLUGIN_ENTRY_NAMES = ('index.py', 'app.py', 'main.py')


def _read_meta_version(py_path, meta_var):
    """从单个 .py 文件解析 <meta_var>['version'] (静态 AST, 不执行代码)"""
    meta = read_dict_assignment(py_path, meta_var)
    return str(meta.get('version', '')) if meta else ''


def _get_local_module_version(name):
    """读取本地模块的 __module_meta__['version']"""
    return _read_meta_version(os.path.join(_modules_dir(), name, 'main.py'), '__module_meta__')


def _get_local_plugin_version(name):
    """读取本地插件的 __plugin_meta__['version'] (入口文件优先, 否则扫描目录内其它 .py)"""
    pdir = os.path.join(_plugins_dir(), name)
    if not os.path.isdir(pdir):
        # 单文件插件: plugins/alone/<name>.py
        return _read_meta_version(os.path.join(_alone_dir(), f'{name}.py'), '__plugin_meta__')
    for entry in _PLUGIN_ENTRY_NAMES:
        ver = _read_meta_version(os.path.join(pdir, entry), '__plugin_meta__')
        if ver:
            return ver
    try:
        for f in sorted(os.listdir(pdir)):
            if f.endswith('.py') and not f.startswith('_') and f not in _PLUGIN_ENTRY_NAMES:
                ver = _read_meta_version(os.path.join(pdir, f), '__plugin_meta__')
                if ver:
                    return ver
    except OSError:
        pass
    return ''


def _version_lt(local, remote):
    """简单版本号对比: local < remote 则有更新"""
    if not local or not remote:
        return False
    try:
        lp = [int(x) for x in local.split('.')]
        rp = [int(x) for x in remote.split('.')]
        return lp < rp
    except (ValueError, AttributeError):
        return local != remote


# ==================== 预览 ====================


def _preview_markdown_zip(content, plugin_path=''):
    """读取插件所在目录的 Markdown 文件，不暴露源码。"""
    try:
        with zipfile.ZipFile(io.BytesIO(content), 'r') as zf:
            names = zf.namelist()
            roots = {name.split('/')[0] for name in names if '/' in name and name.split('/')[0]}
            root_prefix = (next(iter(roots)) + '/') if len(roots) == 1 else ''

            paths = _split_paths(plugin_path)
            target = paths[0].replace('\\', '/').strip('/') if paths else ''
            if target and any(name.startswith(f'{root_prefix}{target}/') for name in names):
                directory = target
            elif target:
                directory = target.rsplit('/', 1)[0] if '/' in target else ''
            else:
                directory = ''

            directory_prefix = f'{root_prefix}{directory}/' if directory else root_prefix
            md_files = [
                name
                for name in names
                if name.lower().endswith('.md')
                and name.startswith(directory_prefix)
                and '/' not in name[len(directory_prefix) :]
            ]
            files = []
            for md_path in sorted(md_files, key=lambda path: (os.path.basename(path).lower() != 'readme.md', path.lower())):
                try:
                    content_text = zf.read(md_path).decode('utf-8', errors='replace')
                    files.append(
                        {
                            'name': os.path.basename(md_path),
                            'path': md_path[len(root_prefix) :],
                            'content': content_text[:200000],
                            'size': len(content_text.encode('utf-8')),
                        }
                    )
                except Exception as e:
                    log.debug(f'读取 Markdown 预览文件 {md_path} 失败: {e}')
            return web.json_response(
                {
                    'success': True,
                    'type': 'markdown',
                    'files': files,
                    'total_files': len(md_files),
                    'directory': directory,
                }
            )
    except Exception as e:
        return web.json_response({'success': False, 'message': str(e)})


async def handle_market_preview(request: web.Request):
    body = await request.json()
    github = body.get('github', '')
    branch = body.get('branch', 'main')
    plugin_path = body.get('path', '')
    if not github:
        return web.json_response({'success': False, 'message': '缺少 GitHub 仓库地址'}, status=400)

    try:
        content = await _download_repo_zip(github, branch, get_github_mirror())
        if content is None:
            return web.json_response({'success': False, 'message': '下载失败'})
        if content[:4] != b'PK\x03\x04':
            return web.json_response({'success': False, 'message': '仓库下载内容无效'})
        return _preview_markdown_zip(content, plugin_path)
    except Exception as e:
        return web.json_response({'success': False, 'message': str(e)})


# ==================== 安装 ====================


def _alone_safe_name(plugin_name, url):
    """alone 单文件插件的安全名: 优先插件名, 否则回退到 URL 文件名。"""
    safe = _safe_name(plugin_name)
    if not safe:
        fname = url.split('/')[-1].split('?')[0]
        safe = _safe_name(fname[:-3] if fname.endswith('.py') else fname) or 'plugin'
    return safe


def _install_py(content, plugin_name, url):
    """单文件插件安装到 plugins/alone/<name>.py。"""
    safe = _alone_safe_name(plugin_name, url)
    alone_dir = _alone_dir()
    os.makedirs(alone_dir, exist_ok=True)
    rel = f'{_ALONE_DIR}/{safe}.py'
    with tempfile.TemporaryDirectory(dir=alone_dir, prefix='__update-') as stage:
        source = Path(stage) / f'{safe}.py'
        compile(content, str(source), 'exec', dont_inherit=True)
        source.write_bytes(content)
        os.replace(source, os.path.join(alone_dir, source.name))
    return {'success': True, 'message': f'已安装到 plugins/{rel}', 'path': f'plugins/{rel}', 'safe': safe}


def _split_paths(path):
    """path 归一为文件路径列表 (兼容数组/逗号串/单字符串)。"""
    items = [str(p) for p in path] if isinstance(path, list | tuple) else str(path or '').split(',')
    return [p.strip().strip('/') for p in items if p and p.strip()]


def _alone_dep_dest_name(basename, safe):
    """alone 依赖文件落盘名: requirements.txt→<safe>_requirements.txt, 已命名的原样保留, 其它返回 None。"""
    if basename == 'requirements.txt':
        return f'{safe}_requirements.txt'
    if basename.endswith('_requirements.txt'):
        return basename
    return None


def _resolve_subdir(flist, root_prefix, subdir_path):
    """解析仓库内子目录的提取前缀, 找不到返回 None"""
    p = (subdir_path or '').strip('/').replace('\\', '/')
    if not p:
        return root_prefix
    # 候选: path 本身是目录, 或 path 是文件时取其父目录
    candidates = [p]
    if '/' in p:
        candidates.append(p.rsplit('/', 1)[0])
    for cand in candidates:
        if not cand:
            continue
        prefix = f'{root_prefix}{cand}/'
        if any(f.startswith(prefix) for f in flist):
            return prefix
    return None


@contextmanager
def _staged_subset(content, subdir_path, dest_root):
    """选取 GitHub 归档中的模块或插件，并在同卷暂存。"""
    os.makedirs(dest_root, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(content)) as archive, staged_zip(archive, dest_root) as stage:
        files = archive.namelist()
        roots = {path.partition('/')[0] for path in files}
        root = next(iter(roots)) + '/' if len(roots) == 1 and '/' in files[0] else ''
        prefix = _resolve_subdir(files, root, subdir_path)
        if prefix is None:
            raise ValueError(f'仓库内未找到: {subdir_path}')
        source = Path(stage) / prefix
        if not is_within(stage, str(source)) or not source.is_dir():
            raise ValueError('无效的仓库子目录')
        for gitdir in source.rglob('.git'):
            remove_path(str(gitdir))
        paths = [path for path in source.rglob('*') if path.is_file()]
        if not paths:
            raise ValueError('未找到要安装的文件')
        yield source, len(paths)


def _preserve_local(source, target):
    for name in _PERSISTENT_DIRS:
        previous = target / name
        if previous.is_dir():
            shutil.copytree(previous, source / name, dirs_exist_ok=True, symlinks=True)
    if target.name.casefold() in ('groupguard', '群管'):
        legacy = target / 'reply_templates.json'
        if legacy.is_file() and not (target / 'data' / 'reply_templates.json').is_file():
            (source / 'data').mkdir(exist_ok=True)
            shutil.copy2(legacy, source / 'data' / 'reply_templates.json')


def _install_result(target, total):
    return {'success': True, 'message': f'已安装到 {target} ({total} 个文件)', 'path': target, 'files': total}


def _extract_zip_subset(content, item_name, subdir_path='', *, dest_root=None, dest_label='plugins', preserve_data=False):
    dest_root = dest_root or _plugins_dir()
    name = _safe_name(item_name) or 'unknown'
    target = Path(dest_root) / name
    try:
        with _staged_subset(content, subdir_path, dest_root) as (source, total):
            if preserve_data:
                _preserve_local(source, target)
            with installed_path(str(source), str(target)):
                pass
        return _install_result(f'{dest_label}/{name}', total)
    except Exception as exc:
        return {'success': False, 'message': str(exc)}


@asynccontextmanager
async def _retire_install_backups():
    retired = []
    try:
        yield retired
    finally:
        if retired:
            def cleanup():
                for path in retired:
                    remove_path(path, ignore_errors=True)
            await finish_in_thread(cleanup)


def _active_module_manager():
    app = get_app()
    mm = app.module_manager if app else None
    return mm if mm and not getattr(mm, 'closing', False) else None


async def _activate_stage(source, target, *, module=False, overlay=False):
    """切换、启动和回滚使用同一份旧代码，并串行化短暂的切换阶段。"""
    app = get_app()
    mm = app.module_manager if app and module else None
    pm = app.plugin_manager if app and not module else None
    name = target.name
    async with _retire_install_backups() as retired, extension_install_lock(target):
        if module and (mm is None or mm is not _active_module_manager()):
            raise RuntimeError(_MODULE_UNAVAILABLE)
        previous_plugin = pm.plugins.get(name) if pm else None
        was_running = mm.is_enabled(name) if mm else bool(previous_plugin and previous_plugin.enabled)
        existing_module = module and (target / 'main.py').is_file()
        strict_files = {file.stem for file in source.glob('*.py')} if overlay and name == _ALONE_DIR else None
        overlay = overlay and target.is_dir()
        bytecode = [cache_from_source(str(target / file.name)) for file in source.glob('*.py')] if overlay else []
        try:
            if was_running:
                teardown = mm.disable(name, _persist=False) if mm else pm.unload(name)
                await finish_before_cancel(asyncio.create_task(teardown))
            with ExitStack() as installation:
                if overlay:
                    for file in source.iterdir():
                        installation.enter_context(installed_path(str(file), str(target / file.name), retired=retired))
                    for path in bytecode:
                        remove_path(path)
                else:
                    await finish_in_thread(_preserve_local, source, target)
                    if mm and mm is not _active_module_manager():
                        raise RuntimeError(_MODULE_UNAVAILABLE)
                    installation.enter_context(installed_path(str(source), str(target), retired=retired))
                if mm:
                    if mm.discover_module(name) is None:
                        raise RuntimeError(f'未能发现已安装模块 {name}')
                    if was_running or not existing_module:
                        enabled = await mm.enable(name, _persist=False)
                        if mm is not _active_module_manager():
                            if enabled:
                                await mm.disable(name, _persist=False)
                            raise RuntimeError(_MODULE_UNAVAILABLE)
                        if not enabled:
                            raise RuntimeError(f'新版模块 {name} 启动失败')
                        if not existing_module and not mm.set_module_enabled_persist(name, True):
                            await mm.disable(name, _persist=False)
                            raise RuntimeError(f'模块 {name} 启用状态保存失败')
                elif pm and not pm.is_load_disabled(name):
                    await pm.reload(name, strict=True, strict_files=strict_files)
                elif pm and previous_plugin is not None and not was_running:
                    # 文件全部切换后才释放停用的旧实例。切换失败时保留原插件的状态和元数据。
                    await pm.unload(name)
        except InstallationRecoveryError:
            raise
        except BaseException:
            for path in bytecode:
                remove_path(path, ignore_errors=True)
            if mm:
                mm.forget_stopped(name)
                mm.discover_module(name)
                if was_running and mm is _active_module_manager():
                    restore = mm.enable(name, _persist=False, _skip_deps=True)
                    if not await finish_before_cancel(asyncio.create_task(restore)) and mm is _active_module_manager():
                        raise RuntimeError(f'旧代码已恢复，模块 {name} 重新启用失败') from None
            elif was_running and pm:
                await finish_before_cancel(asyncio.create_task(pm.reload(name)))
            raise


def _clear_dir_except_persistent(dest_dir):
    """清理插件代码，保留 data/ 与 config/ 中的用户持久化内容。"""
    if not os.path.isdir(dest_dir):
        return

    for item in os.listdir(dest_dir):
        if item in _PERSISTENT_DIRS:
            continue
        p = os.path.join(dest_dir, item)
        # Python 字节码缓存可能被当前解释器占用；缓存删除失败不应阻止更新。
        # 源码和其它资源仍严格删除，避免旧版本文件静默残留。
        remove_path(p, ignore_errors=is_runtime_cache(p))


def _migrate_legacy_groupguard_templates(dest_dir):
    """将群管旧版根目录模板移入会被保留的 data/。"""
    if os.path.basename(os.path.normpath(dest_dir)).casefold() not in {
        'groupguard',
        '群管',
    }:
        return
    legacy_path = os.path.join(dest_dir, 'reply_templates.json')
    data_path = os.path.join(dest_dir, 'data', 'reply_templates.json')
    if not os.path.isfile(legacy_path) or os.path.exists(data_path):
        return
    os.makedirs(os.path.dirname(data_path), exist_ok=True)
    shutil.copy2(legacy_path, data_path)


def _prepare_repository(stack, content, subdir_path, dest_root, name, module):
    source, total = stack.enter_context(_staged_subset(content, subdir_path, dest_root))
    if module:
        if name.startswith('_') or ModuleManager.inspect_directory(str(source)) is None:
            raise ValueError('模块缺少有效的 main.py 入口')
    elif not any(p.is_file() and not p.name.startswith('_') for p in source.glob('*.py')):
        raise ValueError('插件缺少 Python 入口')
    return source, total


async def _install_repository_item(
    github_url,
    item_name,
    subdir_path='',
    *,
    branch='main',
    mirror=None,
    dest_root=None,
    dest_label='plugins',
):
    """下载仓库 ZIP，并将指定目录安装到目标根目录。"""
    module = dest_label == 'modules'
    mm = _active_module_manager() if module else None
    if module and mm is None:
        return {'success': False, 'message': _MODULE_UNAVAILABLE}
    content = await _download_repo_zip(github_url, branch, mirror)
    if content is None:
        return {'success': False, 'message': '下载失败, 请检查网络或镜像'}
    if content[:4] != b'PK\x03\x04':
        return {'success': False, 'message': '下载内容不是有效的 zip 文件'}
    dest_root = dest_root or _plugins_dir()
    name = _safe_name(item_name) or 'unknown'
    stack = ExitStack()
    try:
        source, total = await finish_in_thread(_prepare_repository, stack, content, subdir_path, dest_root, name, module)
        # 下载和解压可能跨越一次重启，旧请求不能操作新实例。
        if module and mm is not _active_module_manager():
            raise RuntimeError(_MODULE_UNAVAILABLE)
        await _activate_stage(source, Path(dest_root) / name, module=module)
        return _install_result(f'{dest_label}/{name}', total)
    except Exception as exc:
        return {'success': False, 'message': str(exc)}
    finally:
        await finish_in_thread(stack.close)


async def _install_module(github_url, module_name, subdir_path='', branch='main', mirror=None):
    """安装/更新模块。"""
    safe = _safe_name(module_name) or 'unknown'
    log.info(f'模块安装: {safe} ← {_github_to_archive(github_url, branch)}')
    return await _install_repository_item(
        github_url,
        module_name,
        subdir_path or f'modules/{safe}',
        branch=branch,
        mirror=mirror,
        dest_root=_modules_dir(),
        dest_label='modules',
    )


async def _install_complete(github_url, plugin_name, subdir_path='', branch='main', mirror=None):
    """完整插件: 拉取仓库 zip, 解压整仓库或指定子目录到 plugins/<name>/ (支持一仓库多插件)"""
    label = f' [子目录 {subdir_path}]' if subdir_path else ''
    log.info(f'完整插件安装: {_safe_name(plugin_name)} ← {_github_to_archive(github_url, branch)}{label}')
    return await _install_repository_item(
        github_url,
        plugin_name,
        subdir_path,
        branch=branch,
        mirror=mirror,
    )


async def _install_single(github_url, plugin_name, path='', branch='main', alone=True, mirror=None):
    """独立插件安装: alone=True 装到共享 plugins/alone/, alone=False 装到专属目录; 返回 (result, reload_target)。"""
    safe = _safe_name(plugin_name) or 'plugin'

    # 共享 alone 目录: .py 为插件主体, path 里其余文件当依赖清单
    if alone:
        files = _split_paths(path)
        py_files = [f for f in files if f.lower().endswith('.py')]
        main = py_files[0] if py_files else (files[0] if files else '')  # 无 .py 时退回首个文件/raw
        url = _repo_raw_url(github_url, main, branch) if main else _convert_github_url(github_url)
        content = await _download_file(url, mirror=mirror)
        if content is None:
            return {'success': False, 'message': '文件下载失败, 请检查路径或网络'}, None
        safe = _alone_safe_name(plugin_name, url)
        payload = {f'{safe}.py': content}
        for extra in files:
            destination = _alone_dep_dest_name(os.path.basename(extra), safe)
            if destination:
                dep = await _download_file(_repo_raw_url(github_url, extra, branch), mirror=mirror)
                if not dep or b'<html' in dep[:200].lower() or dep.startswith(b'PK\x03\x04'):
                    return {'success': False, 'message': f'依赖清单下载失败: {extra}'}, None
                payload[destination] = dep
        await _install_single_files(Path(_alone_dir()), payload)
        return _install_result(f'plugins/{_ALONE_DIR}/{safe}.py', len(payload)), _ALONE_DIR

    # 专属目录: path 单字符串, 误传数组取首个
    if isinstance(path, list | tuple):
        _lst = _split_paths(path)
        path = _lst[0] if _lst else ''
    p = (path or '').strip('/').replace('\\', '/')
    # 根级单文件: 直接下载, 避免整仓库 zip
    if p and '/' not in p and p.endswith('.py'):
        url = _repo_raw_url(github_url, p, branch)
        content = await _download_file(url, mirror=mirror)
        if content is None:
            return {'success': False, 'message': '文件下载失败, 请检查路径或网络'}, None
        dest_dir = os.path.join(_plugins_dir(), safe)
        fname = os.path.basename(p)
        await _install_single_files(Path(dest_dir), {fname: content})
        log.info(f'独立插件安装: {safe}/{fname}')
        return {'success': True, 'message': f'已安装到 plugins/{safe}/{fname}', 'path': f'plugins/{safe}', 'files': 1}, safe

    # 子目录或整仓库: zip 解压 (自动带上同目录 html 等附属文件)
    return await _install_complete(github_url, plugin_name, subdir_path=p, branch=branch, mirror=mirror), safe


def _stage_single_files(stack, target, payload):
    target.parent.mkdir(parents=True, exist_ok=True)
    source = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='__update-', dir=target.parent)))
    for filename, content in payload.items():
        if filename.endswith('.py'):
            compile(content, filename, 'exec', dont_inherit=True)
        (source / filename).write_bytes(content)
    return source


async def _install_single_files(target, payload):
    stack = ExitStack()
    try:
        source = await finish_in_thread(_stage_single_files, stack, target, payload)
        await _activate_stage(source, target, overlay=True)
    finally:
        await finish_in_thread(stack.close)


async def handle_market_install(request: web.Request):
    """安装插件/模块"""
    body = await request.json()
    github_url = body.get('github', '') or body.get('url', '') or body.get('download_url', '')
    item_name = body.get('name', 'unknown')
    item_type = _canonical_type(body.get('type', ''))
    file_path = body.get('path', '')
    alone = bool(body.get('alone', True))
    branch = body.get('branch', 'main')
    mirror = get_github_mirror()
    if not github_url:
        return web.json_response({'success': False, 'message': '缺少下载地址'}, status=400)

    try:
        # 模块
        if item_type == TYPE_MODULE:
            result = await _install_module(github_url, item_name, file_path, branch, mirror)
        elif item_type == TYPE_SINGLE:
            result, _ = await _install_single(github_url, item_name, path=file_path, branch=branch, alone=alone, mirror=mirror)
        else:
            result = await _install_complete(github_url, item_name, subdir_path=file_path, branch=branch, mirror=mirror)
        if result.get('success'):
            log.info(f'安装成功 [{item_name}]: {result["message"]}')
        else:
            log.error(f'安装失败 [{item_name}]: {result["message"]}')
        return web.json_response(result)
    except Exception as e:
        log.error(f'安装失败 [{item_name}]: {e}')
        return web.json_response({'success': False, 'message': str(e)})


# ==================== 卸载 ====================
async def _unload_plugin_runtime(plugin_name):
    """从运行时卸载插件"""
    try:
        app = get_app()
        if app and app.plugin_manager:
            await app.plugin_manager.unload(plugin_name)
    except Exception as e:
        log.debug(f'卸载插件 {plugin_name} 失败: {e}')


async def handle_market_uninstall(request: web.Request):
    """卸载已安装的插件/模块"""
    body = await request.json()
    item_name = body.get('name', '')
    item_type = _canonical_type(body.get('type', ''))
    keep_data = body.get('keep_data', False)
    if not item_name:
        return web.json_response({'success': False, 'message': '缺少名称'}, status=400)

    safe = _safe_name(item_name)
    if not safe:
        return web.json_response({'success': False, 'message': '无效名称'}, status=400)

    mm = _active_module_manager() if item_type == TYPE_MODULE else None
    if item_type == TYPE_MODULE:
        if mm is None:
            return web.json_response({'success': False, 'message': _MODULE_UNAVAILABLE}, status=503)
        dest_dir = os.path.join(_modules_dir(), safe)
        label = f'modules/{safe}'
    else:
        if safe == 'system':
            return web.json_response({'success': False, 'message': '系统插件不可卸载'})
        dest_dir = os.path.join(_plugins_dir(), safe)
        label = f'plugins/{safe}'
        # 单文件插件: 删除单个 .py 文件
        if not os.path.isdir(dest_dir):
            alone_py = os.path.join(_alone_dir(), f'{safe}.py')
            if os.path.isfile(alone_py):
                async with extension_install_lock(_alone_dir()):
                    return await _uninstall_alone(safe, alone_py)

    async with extension_install_lock(dest_dir):
        return await _uninstall_directory(safe, dest_dir, label, keep_data, mm)


async def _uninstall_alone(safe, alone_py):
    try:
        await _unload_plugin_runtime(_ALONE_DIR)
        os.remove(alone_py)
        # 一并清理该插件的依赖清单
        alone_req = os.path.join(_alone_dir(), f'{safe}_requirements.txt')
        if os.path.isfile(alone_req):
            os.remove(alone_req)
        log.info(f'plugins/{_ALONE_DIR}/{safe}.py 已卸载')
        return web.json_response({'success': True, 'message': f'已卸载 plugins/{_ALONE_DIR}/{safe}.py'})
    except Exception as e:
        return web.json_response({'success': False, 'message': f'删除失败: {e}'})


async def _uninstall_directory(safe, dest_dir, label, keep_data, mm=None):
    if not os.path.isdir(dest_dir):
        return web.json_response({'success': False, 'message': f'{label} 不存在'})

    try:
        if mm is not None:
            # 等锁或停用期间可能已开始停机，不能继续删除目录。
            if mm is not _active_module_manager():
                raise RuntimeError(_MODULE_UNAVAILABLE)
            await mm.disable(safe, _persist=False)
            if mm is not _active_module_manager():
                raise RuntimeError(_MODULE_UNAVAILABLE)
        else:
            await _unload_plugin_runtime(safe)
        if keep_data and any(
            os.path.isdir(os.path.join(dest_dir, name)) for name in _PERSISTENT_DIRS
        ):
            _migrate_legacy_groupguard_templates(dest_dir)
            _clear_dir_except_persistent(dest_dir)
            log.info(f'{label} 已卸载 (保留 data/ 与 config/)')
            return web.json_response(
                {'success': True, 'message': f'已卸载 {label} (保留 data/ 与 config/)'}
            )
        else:
            shutil.rmtree(dest_dir)
            log.info(f'{label} 已卸载')
            return web.json_response({'success': True, 'message': f'已卸载 {label}'})
    except Exception as e:
        return web.json_response({'success': False, 'message': f'删除失败: {e}'})
