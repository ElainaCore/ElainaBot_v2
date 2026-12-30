"""消息记录用原始 OpenID 加载头像，业务 ID 随机器人配置切换。"""

import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.base.config import cfg
from core.bot.event import EventHandlerMixin
from core.message.event import AT_MESSAGE_CREATE, C2C_MESSAGE_CREATE, DIRECT_MESSAGE_CREATE, GROUP_AT_MESSAGE_CREATE, Event
from core.module.hook import HookManager
from core.storage.log import LogService
from web.tools._message import shared


@pytest.mark.parametrize(('kind', 'author', 'target', 'native'), [
    (GROUP_AT_MESSAGE_CREATE, {'member_openid': 'member'}, {'group_openid': 'group'}, 'member'),
    (C2C_MESSAGE_CREATE, {'user_openid': 'private'}, {}, 'private'),
    (AT_MESSAGE_CREATE, {}, {'channel_id': 'channel'}, 'original'),
    (DIRECT_MESSAGE_CREATE, {}, {}, 'original'),
])
@pytest.mark.parametrize('swap', [True, False])
async def test_avatar_survives_disabled_raw_logging(api_client, auth_cookies, tmp_path, monkeypatch, kind, author, target, native, swap):
    logs = LogService(tmp_path, 'app')
    bot = SimpleNamespace(appid='app', name='bot', log_service=logs)
    tracker = EventHandlerMixin()
    tracker._hook_manager = HookManager()
    tracker._plugin_manager = None
    tracker._enqueue_track = Mock(return_value=None)
    tracker._push_web_log = Mock()
    tracker.get_bot = {'app': bot}.get
    mode = 'identity.use_union_id_for_channel' if kind in (AT_MESSAGE_CREATE, DIRECT_MESSAGE_CREATE) else 'identity.use_union_id_for_group'
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default=None: swap if key == mode else default)
    get_setting = cfg.get
    monkeypatch.setattr(cfg, 'get', lambda section, key, default=None: False if key == 'logging.record_raw_message' else get_setting(section, key, default))
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'app': bot}))
    monkeypatch.setattr(shared, '_base_dir', str(tmp_path))
    monkeypatch.setattr('web.tools._message.chat_index._schedule', lambda *args: None)
    payload = dict(t=kind, d=dict(target, content='你好', author=dict(author, id='original', union_openid='union')))
    event = Event.from_websocket('app', payload)
    uid = 'union' if swap else native
    try:
        await tracker._on_event(event)
        live = tracker._push_web_log.call_args.args[1]
        assert live['user_id'] == uid and (live.get('raw_user_id') or uid) == native
        assert not live['raw_message']
        await logs._flush_type('message')
        body = dict(appid='app', chat_type='group' if target else 'user', chat_id=event.group_id or uid, include_raw=False)
        response = await api_client.post('/api/message/history', json=body, cookies=auth_cookies)
        assert response.status == 200, await response.text()
        message, = (await response.json())['data']['messages']
        assert message['user_id'] == uid and (message.get('raw_user_id') or uid) == native
        assert not message['raw_available']
        if not target:
            logs.add_sync('message', dict(user_id=uid, direction='send', content='回复'))
            await logs._flush_type('message')
            response = await api_client.post('/api/message/chats', json={'type': 'user'}, cookies=auth_cookies)
            chat, = (await response.json())['data']['chats']
            assert chat['chat_id'] == uid and (chat.get('raw_user_id') or uid) == native
            assert chat['last_content'] == '回复'
    finally:
        await logs.shutdown()


async def test_legacy_avatars_are_scoped_to_sender_and_bot(api_client, auth_cookies, tmp_path, monkeypatch):
    bots = {app: SimpleNamespace(log_service=LogService(tmp_path, app)) for app in ('a', 'b')}
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots=bots))
    monkeypatch.setattr(shared, '_base_dir', str(tmp_path))
    monkeypatch.setattr('web.tools._message.chat_index._schedule', lambda *args: None)
    today = date.today().isoformat()
    raw = json.dumps(dict(t=GROUP_AT_MESSAGE_CREATE, d=dict(author=dict(id='other', member_openid='member', union_openid='union'))))
    direct = json.dumps(dict(t=C2C_MESSAGE_CREATE, d=dict(author=dict(id='other', user_openid='private', union_openid='legacy'))))

    async def get(endpoint, **body):
        response = await api_client.post('/api/message/' + endpoint, json=body, cookies=auth_cookies)
        return (await response.json())['data']

    try:
        for app, bot in bots.items():
            await bot.log_service.remember_c2c_openid('union', f'private-{app}')
            path = Path(bot.log_service._resolve_db_path('message'))
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('CREATE TABLE log (id INTEGER PRIMARY KEY, timestamp, message_id, reference_id, user_id, group_id, content, raw_message, plugin_name, direction)')
                db.executemany("INSERT INTO log VALUES (NULL, ?, '', '', ?, ?, '正文', ?, '', ?)", [
                    (today, 'union', 'group', raw, 'receive'),
                    (today, 'member', 'group', raw, 'receive'),
                    (today, 'union', 'group', raw, 'send'),
                    (today, 'union', '', '', 'receive'),
                    (today, 'union', '', '', 'send'),
                    (today, 'legacy', 'c2c', direct, 'receive'),
                    (today, 'legacy', 'c2c', '', 'send'),
                ])
        for include_raw in (True, False):
            history = await get('history', chat_type='group', chat_id='group', appid='a', include_raw=include_raw)
            assert [m.get('raw_user_id') for m in history['messages']] == ['member', None, None]
            assert history['messages'][0]['raw_message'] == (raw if include_raw else '')
        chats = await get('chats', type='user')
        assert {(c['appid'], c['chat_id'], c['raw_user_id']) for c in chats['chats']} == {
            ('a', 'union', 'private-a'), ('b', 'union', 'private-b'), ('a', 'legacy', 'private'), ('b', 'legacy', 'private'),
        }
        private = await get('history', chat_type='user', chat_id='union', include_raw=False)
        assert {m['raw_user_id'] for m in private['messages'] if not m['is_self']} == {'private-a', 'private-b'}
    finally:
        for bot in bots.values():
            await bot.log_service.shutdown()
