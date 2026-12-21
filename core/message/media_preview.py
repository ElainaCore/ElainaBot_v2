"""用上传时的媒体类型和地址预览 file_info，凭据本身不能当作地址。"""

import asyncio
import hashlib
import logging
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from core.base.cache import ExpiringCache

MEDIA_TYPES = {1: '图片', 2: '视频', 3: '语音', 4: '文件'}
MEDIA_EXTENSIONS = {1: '.png', 2: '.mp4', 3: '.silk', 4: '.dat'}
_LOCAL_TYPES = {ext: kind for kind, ext in MEDIA_EXTENSIONS.items()}
_LOCAL = re.compile(r'/api/media/[a-f0-9]{32}(\.[a-z0-9]+)')
_previews = ExpiringCache(2048)
log = logging.getLogger(__name__)


def preview_url(value):
    if not isinstance(value, str) or not value or len(value) > 8192:
        return ''
    local = _LOCAL.fullmatch(value)
    if local and local[1] in _LOCAL_TYPES:
        return value
    if not value.startswith(('https://', 'http://')) or any(c.isspace() or ord(c) < 32 for c in value):
        return ''
    try:
        url = urlsplit(value)
        if url.hostname and url.username is None:
            return value
    except ValueError:
        pass
    return ''


def media_type(value):
    return int(value) if str(value) in ('1', '2', '3', '4') else 0


def _key(appid, file_info):
    return hashlib.sha256(f'{appid}\0{file_info}'.encode('utf-8', errors='replace')).hexdigest()


def remember_preview(appid, file_info, file_type, url):
    if appid and isinstance(file_info, str) and file_info and file_type in MEDIA_TYPES and preview_url(url):
        _previews.put(_key(appid, file_info), (file_type, url), 3 * 86400)


def cached_preview(appid, file_info):
    if appid and isinstance(file_info, str) and file_info:
        return _previews.get(_key(appid, file_info))
    return None


def _bind_local(directory, key, url):
    # 与媒体文件共用清理周期。索引只记录受限的本地路径，不保留凭据或签名链接。
    root = Path(directory)
    try:
        os.utime(root / url.rsplit('/', 1)[1])
        (root / f'{key}.ref').write_text(url, encoding='ascii')
    except OSError as exc:
        log.debug('媒体预览索引写入失败: %s', exc)


async def bind_preview(sender, file_info, label):
    appid = getattr(sender, '_appid', '')
    preview = preview_from_label(label)
    if not appid or not isinstance(file_info, str) or not file_info or not preview:
        return
    kind, url = preview
    remember_preview(appid, file_info, kind, url)
    directory = getattr(sender, '_media_dir', '')
    if directory and url.startswith('/'):
        await asyncio.to_thread(_bind_local, directory, _key(appid, file_info), url)


def find_preview(sender, file_info):
    """在工作线程中查找，重启后可从 data/media 恢复关联。"""
    appid = getattr(sender, '_appid', '')
    if not appid or not isinstance(file_info, str) or not file_info:
        return None
    cached = cached_preview(appid, file_info)
    if cached and not cached[1].startswith('/'):
        return cached
    directory = getattr(sender, '_media_dir', '')
    if not directory:
        return None
    root = Path(directory)
    try:
        url = cached[1] if cached else (root / f'{_key(appid, file_info)}.ref').read_text(encoding='ascii')
        match = _LOCAL.fullmatch(url)
        if match and match[1] in _LOCAL_TYPES and (root / url.rsplit('/', 1)[1]).is_file():
            return _LOCAL_TYPES[match[1]], url
    except (OSError, UnicodeError):
        pass
    return None


def preview_from_media(media):
    """兼容 QQ 上传响应、原始消息和语音的 WAV 预览。"""
    if url := preview_url(media.get('voice_wav_url')):
        return 3, url
    file_type = media_type(media.get('file_type'))
    url = preview_url(media.get('raw_url')) or preview_url(media.get('url'))
    if url and not file_type:
        suffix = urlsplit(url).path.lower()
        if suffix.endswith(('.silk', '.amr', '.wav', '.mp3', '.ogg', '.m4a', '.aac')):
            file_type = 3
        elif suffix.endswith(('.mp4', '.webm', '.mov')):
            file_type = 2
        elif suffix.endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp', '.avif')):
            file_type = 1
    return file_type, url


def preview_label(file_type, url=''):
    if file_type not in MEDIA_TYPES:
        return '[媒体]'
    return f'[{MEDIA_TYPES[file_type]}]{url}'


def preview_from_label(label):
    """只取日志中的附件地址，不复用旧配文。"""
    if not isinstance(label, str) or not label.startswith('['):
        return None
    name, _, tail = label.partition(']')
    for file_type, title in MEDIA_TYPES.items():
        if name == f'[{title}':
            url = preview_url(tail.strip().partition(' ')[0])
            if url:
                return file_type, url
    return None
