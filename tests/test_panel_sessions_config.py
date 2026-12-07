import asyncio
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from core.base.config import ConfigManager
from web import auth, ws
from web.tools._config import handler


@pytest.fixture
def settings(tmp_path, monkeypatch):
    config_dir = tmp_path / 'config'
    config_dir.mkdir()
    (config_dir / 'settings.yaml').write_text('web: {admin_password: previous}\n', encoding='utf8')
    config = object.__new__(ConfigManager)
    config._ready = False
    config.init(config_dir)
    monkeypatch.setattr(auth, 'cfg', config)
    monkeypatch.setattr(handler, 'cfg', config)
    monkeypatch.setattr(handler, '_base_dir', str(tmp_path))
    for name in ('_data_dir', '_instance_file', '_session_file', '_ip_file', 'SESSION_COOKIE'):
        monkeypatch.setattr(auth, name, '')
    monkeypatch.setattr(auth, '_session_loop', None)
    monkeypatch.setattr(auth, 'valid_sessions', {})
    monkeypatch.setattr(auth, '_session_listeners', {})
    monkeypatch.setattr(auth, 'ip_access_data', {})
    monkeypatch.setattr(ws, '_broadcast', ws.WSBroadcast())
    auth.init(str(tmp_path))
    return config_dir


@pytest.mark.parametrize('action', ['logout', 'rotate', 'hot_reload', 'expire'])
async def test_end_session_closes_ws_and_sse(settings, action):
    async def logout(request):
        auth.revoke_session(request)
        return web.Response()

    app = web.Application()
    app.router.add_routes([web.get('/ws', ws.handle_ws), web.get('/sse', ws.handle_sse),
                           web.post('/save', auth.require_auth(handler.handle_save_config)),
                           web.post('/logout', auth.require_auth(logout))])
    token = auth.create_session(make_mocked_request('GET', '/'))
    other_token = auth.create_session(make_mocked_request('GET', '/'))
    if action == 'expire':
        auth.valid_sessions[token]['expires'] = datetime.now() + timedelta(seconds=0.4)
    headers = {'Cookie': f'{auth.SESSION_COOKIE}={token}'}
    async with TestClient(TestServer(app)) as client:
        socket = await client.ws_connect('/ws', headers=headers)
        assert (await socket.receive_json())['type'] == 'init'
        stream = await client.get('/sse', headers=headers)
        assert b'init' in await stream.content.readuntil(b'\n\n')
        if action == 'rotate':
            res = await client.post('/save', headers=headers,
                                    json={'file': 'settings', 'content': 'web: {admin_password: updated}\n'})
            assert res.status == 200
        elif action == 'logout':
            assert (await client.post('/logout', headers=headers)).status == 200
        elif action == 'hot_reload':
            path = settings / 'settings.yaml'
            path.write_text('web: {admin_password: previous, framework_name: custom}\n', encoding='utf8')
            await asyncio.to_thread(auth.cfg._do_reload, 'settings', path, path.stat().st_mtime)
            await ws.broadcast('status', {})
            assert (await socket.receive_json())['type'] == 'status'
            assert b'status' in await stream.content.readuntil(b'\n\n')
            path.write_text('web: {admin_password: updated}\n', encoding='utf8')
            await asyncio.to_thread(auth.cfg._do_reload, 'settings', path, path.stat().st_mtime)
        async with asyncio.timeout(3):
            assert (await socket.receive()).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
            assert await stream.read() == b''
        assert not ws.get_broadcast().has_clients()
        assert token not in auth.valid_sessions
        auth._load_session_data()
        assert token not in auth.valid_sessions
        assert (other_token in auth.valid_sessions) == (action not in ('rotate', 'hot_reload'))


async def test_template_round_trip_and_invalid_save(settings):
    path = settings / 'templates.yaml'
    previous = '# existing heading\nwelcome: old\nother: preserved\n'
    path.write_text(previous, encoding='utf8')
    template = {'message': 'she said "on": yes', 'id': '00123', 'enabled': 'on',
                'markdown': 'first\nsecond\n\n', 'buttons': [[{'list': ['001', 'on'], 'data': '"foo"'}]]}
    content = yaml.safe_dump({'welcome': template, 'new': '00101'})
    def save(value):
        request = SimpleNamespace(json=AsyncMock(return_value={'file': 'templates', 'content': value}))
        return handler.handle_save_config(request)

    assert (await save(content)).status == 200
    text = path.read_text(encoding='utf8')
    assert '# existing heading' in text
    assert yaml.safe_load(text) == {'welcome': template, 'other': 'preserved', 'new': '00101'}
    assert (await save('welcome: [')).status == 400
    assert path.read_text(encoding='utf8') == text


async def test_password_rotation_queued_from_worker(settings):
    token = auth.create_session(make_mocked_request('GET', '/'))
    path = settings / 'settings.yaml'

    def reload_twice():
        for password in ('temporary', 'previous'):
            path.write_text(f'web: {{admin_password: {password}}}\n', encoding='utf8')
            auth.cfg._do_reload('settings', path, path.stat().st_mtime)

    # 两次重载都在面板事件循环处理撤销前完成。
    worker = threading.Thread(target=reload_twice)
    worker.start()
    worker.join(timeout=2)
    assert not worker.is_alive()
    fresh = auth.create_session(make_mocked_request('GET', '/'))
    await asyncio.sleep(0)
    assert token not in auth.valid_sessions
    assert fresh in auth.valid_sessions


async def test_template_raw_editor_and_visual_edits_preserve_comments(settings):
    path = settings / 'templates.yaml'
    path.write_text('# header\nwelcome:\n  text: initial\n  # disabled button sample\nother: kept', encoding='utf8')

    async def save(content):
        request = SimpleNamespace(json=AsyncMock(return_value={'file': 'templates', 'content': content}))
        assert (await handler.handle_save_config(request)).status == 200
        return path.read_text(encoding='utf8')

    visual = await save('welcome:\n  text: updated\nnew: value\n')
    assert '# header' in visual and '  # disabled button sample' in visual
    assert yaml.safe_load(visual) == {'welcome': {'text': 'updated'}, 'other': 'kept', 'new': 'value'}
    raw = visual.replace('# header', '# edited header').replace('updated', 'updated # inline note')
    assert await save(raw) == raw
    path.write_text('# flow header\n--- {welcome: old, other: kept} # flow note\n...\n', encoding='utf8')
    flow = await save("welcome: 'on'\n")
    assert '# flow header' in flow and '# flow note' in flow
    assert yaml.safe_load(flow) == {'welcome': 'on', 'other': 'kept'}
