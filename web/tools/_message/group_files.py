"""以原文件名下载已收到的 QQ 群文件。"""

import asyncio
import re
from datetime import date
from urllib.parse import quote

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, web
from yarl import URL

from web.response import error
from web.tools._message.history import _read
from web.tools._message.shared import _get_bot


def _file_url(url):
    # 仅从消息日志读取地址，重定向的每一跳也必须是允许的媒体站点。
    host = url.raw_host or ''
    if not (host in ('multimedia.nt.qq.com.cn', 'qqbot.ugcimg.cn')
            or re.fullmatch(r'[a-zA-Z0-9.-]+\.(?:qq\.com|qpic\.cn|myqcloud\.com|gtimg\.cn)', host)):
        raise ValueError
    if url.scheme != 'https' or url.raw_user is not None or url.port != 443 or '\\' in str(url) or len(str(url)) > 8192:
        raise ValueError
    return url


def _encoded_url(value):
    # 只转义文件名中的非 ASCII 字符，避免把签名中的 %2B、%2F 等重新编码。
    return URL(quote(value, safe=":/?#[]@!$&'()*+,;=%"), encoded=True)


def _find_file(bot, day, group, row_id, message_id, index):
    key = 'id' if row_id else 'message_id'
    rows = _read(bot, 'message', day,
                 f"group_id=? AND direction='receive' AND {key}=? ORDER BY id DESC LIMIT 1",
                 (group, row_id or message_id), details=True, include_raw=False)
    files = rows[0].get('group_files', []) if rows else []
    return files[index] if 0 <= index < len(files) else None


async def _stream_file(request, file):
    # 签名路径和查询参数按原样发送，不传递面板 Cookie，也不在内存中缓存大文件。
    url = _file_url(_encoded_url(re.sub(r'^http:', 'https:', file['url'])))
    name = (file.get('filename') or '').strip() or url.query.get('fname') or '未命名文件'
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', '_', name)
    if not name.strip('. '):
        name = '未命名文件'
    timeout = ClientTimeout(total=None, connect=10, sock_read=60)
    async with ClientSession(timeout=timeout, cookie_jar=DummyCookieJar(), auto_decompress=False) as session:
        for _ in range(5):
            async with session.get(url, headers={'Accept-Encoding': 'identity'}, allow_redirects=False) as upstream:
                if upstream.status in (301, 302, 303, 307, 308) and upstream.headers.get('Location'):
                    url = _file_url(url.join(_encoded_url(upstream.headers['Location'])))
                    continue
                if upstream.status != 200:
                    return error('文件已过期或暂时无法下载', status=502)
                size = int(file['size']) if 'size' in file else upstream.content_length
                if upstream.content_length is not None and size != upstream.content_length:
                    return error('群文件大小不匹配', status=502)
                result = web.StreamResponse(headers={
                    'Content-Type': 'application/octet-stream',
                    'Content-Disposition': "attachment; filename*=UTF-8''" + quote(name, safe=''),
                    'Cache-Control': 'private, no-store',
                    'X-Content-Type-Options': 'nosniff',
                })
                result.content_length = size
                await result.prepare(request)
                try:
                    sent = 0
                    async for chunk in upstream.content.iter_chunked(65536):
                        sent += len(chunk)
                        if size is not None and sent > size:
                            raise ClientError
                        await result.write(chunk)
                    if size is not None and sent != size:
                        raise ClientError
                except (ClientError, TimeoutError, ConnectionError):
                    # 已发送响应头，断开连接让浏览器将本次传输标记为失败。
                    if request.transport:
                        request.transport.close()
                return result
    return error('群文件重定向过多', status=502)


async def handle_group_file(request: web.Request):
    query = request.query
    group, appid = query.get('group_id'), query.get('appid')
    try:
        day = date.fromisoformat(query.get('date', '')).isoformat()
        index = int(query.get('index', ''))
        row_id = int(query.get('id', '0'))
        message_id = query.get('message_id')
        if not group or group == 'c2c' or not appid or index < 0 or not 0 <= row_id < 2**63 or not (row_id or message_id):
            raise ValueError
    except ValueError:
        return error('无效的群文件参数')
    bot = _get_bot(appid)
    if not bot:
        return error('机器人不存在', status=404)
    args = (bot, day, group, row_id, message_id, index)
    file = await asyncio.to_thread(_find_file, *args)
    # 实时推送可能早于消息日志批量写入，仅在尚未查到消息时刷新。
    if not file and not row_id:
        await bot.log_service._flush_type('message')
        file = await asyncio.to_thread(_find_file, *args)
    if not file or not file.get('url'):
        return error('群文件不存在或已撤回', status=404)
    try:
        return await _stream_file(request, file)
    except (ValueError, ClientError, TimeoutError):
        return error('无法下载群文件，请检查链接是否已过期', status=502)
