from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from modules.image_hosting.beds.qq_channel import Bed
from modules.image_hosting.main import ImageHosting


@pytest.mark.parametrize(('status', 'body', 'fallback_expected'), [
    (403, {'message': 'forbidden'}, True),
    (200, {'code': 40001, 'message': 'rejected'}, True),
    (200, {'err_code': 40001}, True),
    (200, {}, True),
    (200, {'code': 0}, True),
    (202, {'code': 0, 'data': {'message_audit': {'audit_id': 'pending'}}}, True),
    (200, {'id': 'channel-message'}, False),
    (200, {'id': 'channel-message', 'code': 40001}, False),
    (200, {'id': 'channel-message', 'code': 0, 'err_code': 40001}, True),
])
async def test_unconfirmed_channel_upload_uses_next_bed(monkeypatch, status, body, fallback_expected):
    bed = Bed({'enabled': True, 'channel_id': '123'})
    token = SimpleNamespace(get_token=AsyncMock(return_value='token'), api_base='https://qq.invalid')
    spare = SimpleNamespace(is_available=lambda: True, upload=AsyncMock(return_value='https://backup.invalid/image'))
    hosting = ImageHosting({}, None, {'qq_channel': bed, 'backup': spare})

    def post(url, **kwargs):
        assert url.endswith('/channels/123/messages')
        assert kwargs['files']['file_image'][1] == b'image'
        return httpx.Response(status, json=body)

    monkeypatch.setattr(httpx, 'post', post)
    url = await hosting.upload_any(b'image', token_manager=token)
    if fallback_expected:
        assert url == 'https://backup.invalid/image'
        spare.upload.assert_awaited_once()
    else:
        assert url.startswith('https://gchat.qpic.cn/')
        spare.upload.assert_not_awaited()
