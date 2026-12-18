"""Regression coverage for media preparation and network retry boundaries."""

import asyncio
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import httpx
import pytest

from core.message import media, silk
from core.message.sender import MessageSender
from core.module.hook import HookManager
from core.network import http_compat
from core.network.http_compat import AsyncHttpClient, _httpx_redirect


def test_old_aiohttp_without_dedicated_connect_timeout(monkeypatch):
    monkeypatch.delattr(aiohttp, 'ConnectionTimeoutError', raising=False)
    compat = runpy.run_path(http_compat.__file__)
    assert aiohttp.ClientConnectorError in compat['_CONNECT_ERRORS']
    assert not compat['failed_before_connect'](TimeoutError('phase unknown'))


@pytest.mark.parametrize('split', [False, True])
async def test_fallback_voice_hook_can_wait_for_a_second_voice(monkeypatch, split):
    sender = MessageSender(SimpleNamespace(appid='test'))
    event = SimpleNamespace(media_upload_endpoint='/v2/users/u/files', error=None, needs_msg_id=True,
                            message_id='msg', reply_endpoint='/v2/users/u/messages')
    hooks = HookManager()
    audio = b'\x02#!SILK_V3abcd'

    async def post(self, endpoint, payload):
        if 'url' in payload:
            return False, {'err_code': 40093013 if split else 123}
        return True, {'file_info': 'media', 'id': 'sent'}

    async def forward(data):
        if data['payload']['content'] == 'original':
            assert asyncio.current_task() not in silk._active_inputs
            await asyncio.gather(sender.reply_voice(event, audio, 'forwarded', target_group_id='g'))

    # HookManager logs callback exceptions. Count completed sends outside its error handler.
    sent = []

    async def record(data):
        sent.append(data['payload']['content'])

    hooks.register('after_send', forward)
    hooks.register('after_send', record)
    monkeypatch.setattr('core.message._sender_log._get_hooks', lambda: hooks)
    monkeypatch.setattr(MessageSender, 'post_json', post)
    monkeypatch.setattr(MessageSender, 'download_media', AsyncMock(return_value=audio))
    monkeypatch.setattr(MessageSender, '_log_sent', lambda *args: None)
    monkeypatch.setattr('core.message._media_send.split_voice', lambda data: [data, data])
    result = await asyncio.wait_for(sender.reply_voice(event, 'https://example.test/input', 'original'), 2)
    assert result['id'] == 'sent'
    assert sent == (['forwarded', 'original', ''] if split else ['forwarded', 'original'])
    assert not silk._active_inputs and not silk._waiting_inputs


async def test_growing_file_is_uploaded_from_an_immutable_snapshot(monkeypatch, tmp_path):
    source = tmp_path / 'active.log'
    original = b'z' * (media.CHUNK_THRESHOLD + 1)
    source.write_bytes(original)
    cache = tmp_path / 'media'
    cache.mkdir()
    sender = MessageSender(SimpleNamespace(appid='test'))
    sender.bind_instance(media_dir=str(cache))
    event = SimpleNamespace(media_upload_endpoint='/v2/users/u/files', error=None)
    hashes = media.compute_file_hashes

    def append_then_hash(path, size):
        if Path(path) == source:
            with source.open('ab') as stream:
                stream.write(b'new log entry')
        return hashes(path, size)

    async def check_upload(sender, path, file_type, endpoint, *, file_name, prepared):
        assert Path(path).read_bytes() == original
        assert prepared[0] == len(original)
        return 'file_info'

    monkeypatch.setattr(media, 'compute_file_hashes', append_then_hash)
    monkeypatch.setattr(media, 'chunked_upload', check_upload)
    monkeypatch.setattr(MessageSender, '_send_media_payload', AsyncMock(return_value='sent'))
    assert await sender.reply_file(event, str(source)) == 'sent'
    assert source.stat().st_size > len(original)


@pytest.mark.parametrize('truncated', [False, True])
async def test_unavailable_large_file_records_upload_error(tmp_path, truncated, monkeypatch):
    event = SimpleNamespace(error=None)
    sender = MessageSender(SimpleNamespace(appid='test'))
    source = tmp_path / 'active.log'
    if truncated:
        source.write_bytes(b'short')
    upload = AsyncMock()
    monkeypatch.setattr(media, 'chunked_upload', upload)
    info, _ = await media.upload_local_file(sender, source, media.CHUNK_THRESHOLD + 1,
                                            '/v2/users/u/files', file_name='file', event=event)
    assert info is None
    assert event.error['code'] == -1
    upload.assert_not_awaited()


@pytest.mark.parametrize('exception, attempts', [(httpx.ConnectTimeout, 2), (httpx.ReadTimeout, 1)])
async def test_proactive_send_retries_only_before_transmission(monkeypatch, exception, attempts):
    sender = MessageSender(SimpleNamespace(appid='test', get_token=AsyncMock(return_value='token')))
    request = AsyncMock(side_effect=[exception('timeout'), SimpleNamespace(status_code=200, content=b'{}')])
    sender._client = SimpleNamespace(request=request, is_closed=False)
    monkeypatch.setattr('core.message._http._NET_RETRY_DELAY', 0)
    ok, _ = await sender.post_json('/v2/users/u/messages', {'content': 'hello'})
    assert ok == (attempts == 2)
    assert request.await_count == attempts


async def test_redirect_connection_failure_does_not_replay_original_post(monkeypatch):
    seen = []

    async def respond(request):
        seen.append(request.url.path)
        if request.url.path == '/original':
            return httpx.Response(307, headers={'Location': '/destination'})
        raise httpx.ConnectError('connect failed')

    sender = MessageSender(SimpleNamespace(appid='test', get_token=AsyncMock(return_value='token')))
    wrapper = AsyncHttpClient.__new__(AsyncHttpClient)
    wrapper._is_httpx = True
    async with httpx.AsyncClient(base_url='https://example.test', transport=httpx.MockTransport(respond),
                                 follow_redirects=True, event_hooks={'response': [_httpx_redirect]}) as http:
        wrapper._client = http
        sender._client = wrapper
        monkeypatch.setattr('core.message._http._NET_RETRY_DELAY', 0)
        ok, _ = await sender.post_json('/original', {})
    assert not ok
    assert seen == ['/original', '/destination']
