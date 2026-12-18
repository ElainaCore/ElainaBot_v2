"""插件市场 — 本地插件管理"""

import os

from aiohttp import web

from core.base.tasks import finish_in_thread
from web.tools._market.shared import _plugins_dir
from web.tools._zipsafe import extension_install_lock, is_within


async def _local_files(operation, *args):
    # 批量读写和 JSON 编码放在线程中，避免阻塞收包。取消请求时先完成读写再释放锁。
    root = _plugins_dir()
    async with extension_install_lock(root):
        return await finish_in_thread(operation, root, *args)


async def handle_local_plugins(request: web.Request):
    return await _local_files(_list_plugins)


def _list_plugins(plugins_dir):
    plugins = []
    if not os.path.isdir(plugins_dir):
        return web.json_response({'success': True, 'plugins': []})
    for item in os.listdir(plugins_dir):
        item_path = os.path.join(plugins_dir, item)
        if item.startswith(('.', '__')):
            continue
        if os.path.isdir(item_path):
            if not is_within(plugins_dir, item_path):
                continue
            for f in os.listdir(item_path):
                if f.endswith('.py') and not f.startswith('__'):
                    plugins.append(
                        {
                            'name': f'{item}/{f[:-3]}',
                            'type': 'file',
                            'files': [f],
                            'path': f'{item}/{f}',
                        }
                    )
        elif item.endswith('.py'):
            plugins.append({'name': item[:-3], 'type': 'file', 'files': [item], 'path': item})
    return web.json_response({'success': True, 'plugins': plugins})


async def handle_local_plugin_read(request: web.Request):
    body = await request.json()
    path = body.get('path', '')
    if not isinstance(path, str) or not path or '..' in path:
        return web.json_response({'success': False, 'message': '无效路径'}, status=400)
    return await _local_files(_read_plugin, path)


def _read_plugin(plugins_dir, path):
    full = os.path.join(plugins_dir, path)
    if not is_within(plugins_dir, full):
        return web.json_response({'success': False, 'message': '无效路径'}, status=403)
    if os.path.isfile(full) and full.endswith('.py'):
        with open(full, encoding='utf-8') as f:
            content = f.read()
        return web.json_response(
            {
                'success': True,
                'type': 'single',
                'files': [
                    {
                        'name': os.path.basename(path),
                        'path': path,
                        'content': content,
                        'size': len(content),
                    }
                ],
            }
        )
    if os.path.isdir(full):
        files = list(_folder_files(plugins_dir, full))
        return web.json_response({'success': True, 'type': 'folder', 'files': files})
    return web.json_response({'success': False, 'message': '不存在'}, status=404)


def _folder_files(plugins_dir, folder):
    pending = [folder]
    visited = set()
    while pending:
        root = pending.pop()
        real = os.path.realpath(root)
        if real in visited or not is_within(plugins_dir, real):
            continue
        visited.add(real)
        relative = os.path.relpath(root, plugins_dir)
        subdirs = []
        with os.scandir(root) as entries:
            for entry in entries:
                name = entry.name
                if name.startswith(('__', '.')):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    subdirs.append(entry.path)
                    continue
                if entry.is_symlink() and not is_within(plugins_dir, entry.path):
                    continue
                if not entry.is_file():
                    continue
                path = os.path.join(relative, name) if relative != '.' else name
                if name.endswith('.py'):
                    with open(entry.path, encoding='utf-8') as f:
                        content = f.read()
                    yield {'name': name, 'path': path, 'content': content, 'size': len(content), 'editable': True}
                else:
                    yield {'name': name, 'path': path, 'size': entry.stat().st_size, 'editable': False}
        pending.extend(reversed(subdirs))


async def handle_local_plugin_save(request: web.Request):
    body = await request.json()
    files = body.get('files', [])
    if not isinstance(files, list) or not files:
        return web.json_response({'success': False, 'message': '没有文件'}, status=400)
    return await _local_files(_save_plugins, files)


def _save_plugins(plugins_dir, files):
    saved, errors = [], []
    for fi in files:
        if not isinstance(fi, dict):
            errors.append('无效文件')
            continue
        fp, content = fi.get('path', ''), fi.get('content')
        if not isinstance(fp, str) or not isinstance(content, str) or '..' in fp or not fp.endswith('.py'):
            errors.append(f'{fp}: 无效')
            continue
        full = os.path.join(plugins_dir, fp)
        if not is_within(plugins_dir, full):
            errors.append(f'{fp}: 无效')
            continue
        try:
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, 'w', encoding='utf-8') as f:
                f.write(content)
            saved.append(fp)
        except Exception as e:
            errors.append(f'{fp}: {e}')
    return web.json_response(
        {
            'success': bool(saved),
            'message': f'已保存 {len(saved)} 个文件' + (f', {len(errors)} 个失败' if errors else ''),
            'saved': saved,
            'errors': errors,
        }
    )
