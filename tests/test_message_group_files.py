"""群文件在推送、精简历史和下载之间保留文件名、顺序及签名地址。"""

import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from core.base.config import cfg
from core.bot.event import EventHandlerMixin
from core.message.event import Event
from core.storage.log import LogService
from web.tools._message import group_files, shared
from web.tools._message.handlers import _mark_recalled
from web.tools._message.history import _restore_media_content

BASE = 'https://njc-download.ftn.qq.com/ftn_handler/'
VIDEO = dict(content_type='file', filename='clip.mp4', url=BASE + 'clip?fname=clip.mp4&key=x%2By', size=8760562)
DATA = b'file-data' * 20000
AUDIO = dict(content_type='file', filename='录音.MP3', url=BASE + 'audio?fname=录音.MP3&key=x%2By', size=len(DATA))
ROUTE = '/api/message/group-file'


@pytest.fixture
async def bot(tmp_path, monkeypatch, api_client):
    logs = LogService(tmp_path, 'app')
    instance = SimpleNamespace(appid='app', name='bot', log_service=logs)
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'app': instance}))
    monkeypatch.setattr(shared, '_base_dir', str(tmp_path))
    try:
        yield instance
    finally:
        await logs.shutdown()


@pytest.mark.parametrize('keep_raw', [False, True])
@pytest.mark.parametrize('caption', ['', '配文'])
async def test_group_file_history(api_client, auth_cookies, bot, monkeypatch, keep_raw, caption):
    original = cfg.get
    monkeypatch.setattr(cfg, 'get', lambda section, key, default=None:
                        keep_raw if key == 'logging.record_raw_message' else original(section, key, default))
    data = dict(id='mid', group_openid='group', author={'member_openid': 'member'}, content=caption,
                attachments=[dict(VIDEO, url=VIDEO['url'].replace('&', '&amp;'), extra='omit'), None, AUDIO],
                message_scene={'ext': ['omit']})
    event = Event.from_websocket('app', {'t': 'GROUP_MESSAGE_CREATE', 'd': data})
    handler = EventHandlerMixin()
    handler._push_web_log = Mock()
    handler._record_message_event(bot, event, 'app')
    live = handler._push_web_log.call_args.args[1]
    assert live['group_files'] == [VIDEO, AUDIO]
    assert live['content'] == (caption or '[群文件]')
    assert await bot.log_service._flush_type('message')
    stored, = bot.log_service.query('message', 'SELECT group_files,raw_message FROM log')
    assert bool(stored['raw_message']) == keep_raw
    assert bool(stored['group_files']) != keep_raw

    async def history(include_raw):
        body = dict(appid='app', chat_type='group', chat_id='group', include_raw=include_raw)
        response = await api_client.post('/api/message/history', json=body, cookies=auth_cookies)
        assert response.status == 200
        message, = (await response.json())['data']['messages']
        return message

    for include_raw in (False, True):
        message = await history(include_raw)
        assert message['group_files'] == [VIDEO, AUDIO]
        assert message['content'] == live['content']
        assert message['raw_available'] == keep_raw
        if not (include_raw and keep_raw):
            assert 'omit' not in json.dumps(message)
    _mark_recalled(bot, 'mid')
    recalled = await history(False)
    assert recalled['recalled'] and not recalled.get('group_files')


def test_legacy_group_files_ignore_quoted_attachments():
    data = dict(attachments=[VIDEO], msg_elements=[dict(attachments=[AUDIO])])
    for raw in (data, {'d': data}):
        row = dict(raw_message=json.dumps(raw), direction='receive', group_id='group', content='')
        _restore_media_content(row)
        assert row['group_files'] == [VIDEO] and row['content'] == '[群文件]'
        for change in (dict(group_id='c2c'), dict(direction='send'), dict(raw_message='[recalled]')):
            other = row | change
            _restore_media_content(other)
            assert not other.get('group_files')


async def test_download_by_message_and_index(api_client, auth_cookies, bot, monkeypatch):
    requests = []

    async def serve(request):
        requests.append(request.raw_path)
        assert 'Cookie' not in request.headers and 'Authorization' not in request.headers
        if request.path.endswith('/audio'):
            return web.Response(status=302, headers={'Location': BASE + 'file?key=x%2By'})
        if request.path.endswith('/clip'):
            return web.Response(status=302, headers={'Location': 'https://example.invalid/file'})
        return web.Response(body=DATA)

    cdn = web.Application()
    cdn.router.add_get('/ftn_handler/{name}', serve)
    params = dict(appid='app', group_id='group', date=date.today().isoformat(), message_id='mid', index='1')
    files = [VIDEO, AUDIO, dict(AUDIO, url=BASE + 'file', size=1)]
    bot.log_service.add_sync('message', dict(group_id='group', message_id='mid', direction='receive', group_files=files))
    async with TestServer(cdn) as server:
        # 仅替换远端传输，保留真实的鉴权、日志查询、重定向检查和流式写入。
        class LocalTransport:
            def __init__(self, **kwargs):
                self.session = ClientSession(**kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                await self.session.close()

            def get(self, url, **kwargs):
                assert url.host == 'njc-download.ftn.qq.com'
                return self.session.get(url.with_scheme('http').with_host(server.host).with_port(server.port), **kwargs)

        monkeypatch.setattr(group_files, 'ClientSession', LocalTransport)
        assert (await api_client.get(ROUTE, params=params)).status == 401
        assert not requests
        response = await api_client.get(ROUTE, params=params, cookies=auth_cookies)
        assert response.status == 200
        assert response.content_disposition.filename == AUDIO['filename']
        assert await response.read() == DATA
        assert requests == ['/ftn_handler/audio?fname=%E5%BD%95%E9%9F%B3.MP3&key=x%2By', '/ftn_handler/file?key=x%2By']
        stored, = bot.log_service.query('message', 'SELECT id FROM log')
        del params['message_id']
        params['id'] = str(stored['id'])
        for change, status in [({'index': '0'}, 502), ({'index': '2'}, 502), ({'index': '3'}, 404),
                               ({'group_id': 'other'}, 404), ({'appid': 'other'}, 404)]:
            result = await api_client.get(ROUTE, params=params | change, cookies=auth_cookies)
            assert result.status == status
        _mark_recalled(bot, 'mid')
        result = await api_client.get(ROUTE, params=params, cookies=auth_cookies)
        assert result.status == 404
