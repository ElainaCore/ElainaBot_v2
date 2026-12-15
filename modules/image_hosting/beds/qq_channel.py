"""QQ频道图床"""

import hashlib

from core.network.api_errors import read_qq_json, report_http_error

from ._common import BaseBed, detect_mime, run_sync


class Bed(BaseBed):
    name = 'qq_channel'
    display_name = 'QQ频道'
    priority = 70
    defaults = {
        'enabled': False,
        'channel_id': '',
    }
    comments = {
        '__desc__': 'QQ频道图床配置',
        'enabled': '是否启用 QQ频道图床',
        'channel_id': '用于上传图片的子频道 ID',
    }

    __slots__ = ()

    def is_available(self):
        return self._cfg.get('enabled') and self._cfg.get('channel_id')

    async def upload(self, image_data, token_manager=None):
        """上传到QQ频道图床, 返回 URL 字符串或 (False, 原因)

        token_manager: TokenManager 实例 (用于获取 access_token)
        """
        if not self._cfg.get('enabled'):
            return (False, 'QQ频道图床未开启, 请在 image_hosting 模块配置中启用')
        channel_id = self._cfg.get('channel_id', '')
        if not channel_id:
            return (False, 'QQ频道图床未配置 channel_id')
        if not isinstance(image_data, bytes):
            return (False, '无效的图片数据')
        if not token_manager:
            return (False, '需要传入 token_manager 以获取 access_token')

        access_token = await token_manager.get_token()
        if not access_token:
            return (False, '获取 access_token 失败')

        return await run_sync(self._upload_sync, image_data, channel_id, access_token, token_manager.api_base, getattr(token_manager, 'appid', ''))

    def _upload_sync(self, image_data, channel_id, access_token, api_base, appid=''):
        try:
            import httpx

            mime_type = detect_mime(image_data)
            ext = mime_type.split('/')[-1] if '/' in mime_type else 'jpg'
            endpoint = f'/channels/{channel_id}/messages'
            response = httpx.post(
                f'{api_base}{endpoint}',
                files={'file_image': (f'image.{ext}', image_data, mime_type)},
                data={'msg_id': '1'},
                headers={'Authorization': f'QQBot {access_token}'},
                timeout=30)
            if not 200 <= response.status_code < 300:
                report_http_error(response, 'POST', endpoint, appid)
                return (False, f'QQ频道上传失败 (HTTP {response.status_code})')
            result = read_qq_json(response, 'POST', endpoint, appid, required='id')
            if not isinstance(result, dict):
                return (False, 'QQ频道上传响应格式错误')
            for key in ('code', 'err_code'):
                if key in result and str(result[key]) != '0':
                    return (False, f'QQ频道上传失败 ({result[key]}): {result.get("message", "")}')
            if response.status_code == 202 or not result.get('id'):
                return (False, 'QQ频道未确认图片上传')
            md5hash = hashlib.md5(image_data).hexdigest().upper()
            return f'https://gchat.qpic.cn/qmeetpic/0/0-0-{md5hash}/0'
        except Exception as e:
            return (False, str(e))
