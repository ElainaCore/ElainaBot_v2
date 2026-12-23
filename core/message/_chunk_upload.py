"""QQ 分片 PUT 共用的 COS 地址选择与回退。"""

import re
from urllib.parse import parse_qsl, urlsplit

from core.base.logger import FRAMEWORK, get_logger

log = get_logger(FRAMEWORK, '媒体上传')

_REGION = r'[a-z]{2}-[a-z0-9]+(?:-[a-z0-9]+)*'
_COS_HOST = re.compile(rf'(?:(?P<bucket>[a-z0-9-]+)\.)?cos\.(?P<region>{_REGION}|accelerate)\.myqcloud\.com')


def _cos_host(value):
    """接受地域、COS 地域域名或含桶名的完整 Host，不允许将预签名链接转发到其他站点。"""
    if not isinstance(value, str):
        return None
    host = value.strip().lower()
    if host in ('', '默认', 'default'):
        return None
    if re.fullmatch(_REGION, host):
        host = f'cos.{host}.myqcloud.com'
    return _COS_HOST.fullmatch(host)


class ChunkUploader:
    """每次上传独立选择线路。首选 Host 失败后，本文件剩余分片沿用 QQ 原地址。"""

    def __init__(self, upload_host=None):
        self._host = _cos_host(upload_host)

    def _preferred_request(self, url):
        if not self._host:
            return None
        parsed = urlsplit(url)
        source = _COS_HOST.fullmatch(parsed.netloc.lower())
        if parsed.scheme != 'https' or not source or not source['bucket']:
            return None
        if self._host['bucket'] and self._host['bucket'] != source['bucket']:
            return None
        region = self._host['region']
        # 加速域名与地域域名可以互换，不把已知地域的桶指向其他地域。
        if region == source['region'] or 'accelerate' not in (region, source['region']):
            return None
        host = f"{source['bucket']}.cos.{region}.myqcloud.com"
        # Host 参与签名时只更换连接地址，HTTP 请求头仍须与原签名一致。
        signed_host = any(key.lower() == 'q-header-list' and 'host' in value.lower().split(';') for key, value in parse_qsl(parsed.query))
        return parsed._replace(netloc=host).geturl(), {'Host': parsed.netloc} if signed_host else {}

    async def put(self, client, url, chunk):
        headers = {'Content-Length': str(len(chunk))}
        preferred = self._preferred_request(url)
        if preferred:
            target, extra_headers = preferred
            try:
                response = await client.put(target, content=chunk, headers=headers | extra_headers, timeout=300.0)
                if 200 <= response.status_code < 300:
                    return response
                reason = f'HTTP {response.status_code}'
            except Exception as exc:
                reason = type(exc).__name__
            log.warning(f'分片上传首选 COS Host 失败 ({reason})，本次上传回退到 QQ 原地址')
            self._host = None
        return await client.put(url, content=chunk, headers=headers, timeout=300.0)
