"""智谱 ChatGLM 图床。旧上传接口不可用时暂时跳过。"""

import time
from urllib.parse import urlsplit

import httpx

from ._common import UA, BaseBed, detect_mime, log, run_sync

_UPLOAD_URL = 'https://chatglm.cn/chatglm/backend-api/assistant/file_upload'
_RETRY_SECONDS = 600


class Bed(BaseBed):
    name = 'chatglm'
    display_name = 'ChatGLM'
    priority = 10
    defaults = {
        'enabled': False,
    }
    comments = {
        '__desc__': '智谱 ChatGLM 图床 (旧上传接口可能不可用，建议保持关闭)',
        'enabled': '是否启用 ChatGLM 图床',
    }

    __slots__ = ('_retry_at',)

    def __init__(self, cfg):
        super().__init__(cfg)
        self._retry_at = 0.0

    def is_available(self):
        return super().is_available() and time.monotonic() >= self._retry_at

    async def upload(self, image_data):
        """上传到智谱ChatGLM图床, 返回 URL 字符串或 (False, 原因)"""
        if not super().is_available():
            return (False, 'ChatGLM 图床未开启, 请在 image_hosting 模块配置中启用')
        if not self.is_available():
            return (False, 'ChatGLM 上传接口暂不可用，已跳过，请稍后重试')
        if not isinstance(image_data, bytes) or not image_data or len(image_data) > 20 * 1024 * 1024:
            return (False, '无效数据或超过20MB限制')
        result = await run_sync(self._upload_sync, image_data)
        if isinstance(result, tuple):
            log.warning('%s，已跳过智谱图床', result[1])
        return result

    def _upload_sync(self, image_data):
        mime = detect_mime(image_data)
        ext = mime.split('/')[-1]
        try:
            resp = httpx.post(
                _UPLOAD_URL,
                files={'file': (f'image.{ext}', image_data, mime)},
                headers={'User-Agent': UA},
                timeout=30)
        except httpx.TimeoutException:
            return (False, 'ChatGLM 上传超时')
        except httpx.HTTPError as exc:
            return (False, f'ChatGLM 上传请求失败 ({type(exc).__name__})')

        if resp.status_code in (404, 410):
            self._retry_at = time.monotonic() + _RETRY_SECONDS
            return (False, f'ChatGLM 上传接口不存在 (HTTP {resp.status_code})，{_RETRY_SECONDS // 60} 分钟后可重试')
        if not resp.is_success:
            return (False, f'ChatGLM 上传失败 (HTTP {resp.status_code})')
        try:
            body = resp.json()
        except ValueError:
            return (False, 'ChatGLM 上传接口未返回 JSON')
        if not isinstance(body, dict):
            return (False, 'ChatGLM 上传响应格式错误')
        for key in ('code', 'status'):
            if key in body and str(body[key]) not in ('0', '200'):
                code = str(body[key])
                return (False, f'ChatGLM 拒绝上传 ({key}={code if code.isdecimal() else "未知"})')

        result = body.get('result')
        url = result.get('file_url') if isinstance(result, dict) else None
        if isinstance(url, str):
            try:
                parsed = urlsplit(url)
                if parsed.scheme in ('http', 'https') and parsed.hostname and not any(c.isspace() for c in url):
                    return url
            except ValueError:
                pass
        return (False, 'ChatGLM 上传响应缺少有效的 file_url')
