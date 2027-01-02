import importlib.util
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.bot.event import EventHandlerMixin, _TrackItem
from core.message.event import Event
from core.storage.log import LogService
from modules.image_hosting.beds.qq_file import Bed


@pytest.fixture
def openapi(monkeypatch):
    from core.plugin import decorators

    # 插件加载器按路径导入，测试也使用私有包名，隔离其它加载器测试的 plugins 命名空间。
    app_dir = Path(__file__).resolve().parents[1] / 'plugins' / 'system' / 'app'
    spec = importlib.util.spec_from_file_location('regression_private_openapi', app_dir / 'openapi.py', submodule_search_locations=[str(app_dir)])
    plugin = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, plugin)
    for attr in ('_pending_handlers', '_pending_on_load', '_pending_on_unload'):
        monkeypatch.setattr(decorators, attr, [])
    try:
        spec.loader.exec_module(plugin)
        yield plugin
    finally:
        sys.modules.pop(f'{spec.name}._reply', None)


@pytest.mark.asyncio
async def test_subscription_order_and_ties(tmp_path):
    logs = LogService(str(tmp_path), 'test')

    async def write(op, timestamp):
        record = {'template_id': 'template', 'op': op}
        if timestamp is not None:
            record['update_ts'] = timestamp
        return await logs.subscribe_record([record], user_id='user')

    assert await write(2, 200) == 1
    assert await write(1, 100) == 0
    assert await write(1, 200) == 0
    assert await write(1, None) == 0
    assert logs.subscribe_get_map(target_type='user') == {}
    assert await write(1, 300) == 1
    assert logs.subscribe_get_map(target_type='user') == {'template': ['user']}
    assert await write(2, 300) == 1
    assert logs.subscribe_get_map(target_type='user') == {}
    await logs.shutdown()


@pytest.mark.asyncio
async def test_known_user_written_once_per_bot(tmp_path):
    tracker = EventHandlerMixin()
    tracker._init_event_state()
    for appid in ('A', 'B'):
        logs = LogService(str(tmp_path), appid)
        item = _TrackItem(SimpleNamespace(log_service=logs), appid, 'same', '', '', '', False, False, None)
        await tracker._track_user(item)
        await tracker._track_user(item)
        assert logs._data_write_queue.qsize() == 1
        await logs.shutdown()
        with sqlite3.connect(tmp_path / appid / 'data.db') as db:
            assert db.execute('SELECT user_id FROM users').fetchall() == [('same',)]


@pytest.mark.asyncio
@pytest.mark.parametrize(('target_type', 'table', 'kind'), [('group', 'groups_users', 'groups'), ('user', 'members', 'users')])
async def test_upload_prepares_target_using_senders_own_database(tmp_path, monkeypatch, target_type, table, kind):
    bots = {}
    for appid in ('A', 'B'):
        logs = LogService(str(tmp_path), appid)
        await logs.db_execute(f'INSERT INTO {table} ({target_type}_id) VALUES (?)', (appid,))
        sender = SimpleNamespace(post_json=AsyncMock(return_value=(False, 'end of test')))
        bots[appid] = SimpleNamespace(log_service=logs, sender=sender)
    monkeypatch.setattr('core.bot.manager._bot_manager_ref', SimpleNamespace(_bots=bots))
    bed = Bed({'enabled': True, 'target_type': target_type})
    await bed.upload(b'file', sender=bots['B'].sender)
    assert bots['B'].sender.post_json.await_args.args[0] == f'/v2/{kind}/B/upload_prepare'
    bots['A'].sender.post_json.assert_not_awaited()
    bound = SimpleNamespace(_log_service=bots['B'].log_service, post_json=AsyncMock(return_value=(False, 'end of test')))
    await bed.upload(b'file', sender=bound)
    assert bound.post_json.await_args.args[0] == f'/v2/{kind}/B/upload_prepare'
    unknown = SimpleNamespace(post_json=AsyncMock(return_value=(False, 'end of test')))
    result = await bed.upload(b'file', sender=unknown)
    assert result[0] is False and 'target_id' in result[1]
    unknown.post_json.assert_not_awaited()
    await bed.upload(b'file', sender=unknown, target_id='explicit')
    assert unknown.post_json.await_args.args[0] == f'/v2/{kind}/explicit/upload_prepare'
    for bot in bots.values():
        await bot.log_service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(('event_type', 'payload'), [
    ('GROUP_AT_MESSAGE_CREATE', {'group_openid': 'group'}),
    ('INTERACTION_CREATE', {'chat_type': 1, 'group_openid': 'group'}),
    ('INTERACTION_CREATE', {'scene': 'channel', 'author': {'id': 'actor'}, 'channel_id': 'channel'}),
    ('INTERACTION_CREATE', {'author': {'id': 'actor'}}),
    ('MESSAGE_CREATE', {'channel_id': 'channel'}),
])
async def test_private_notifications_requested_in_shared_chat(event_type, payload, monkeypatch, openapi):
    event = Event.from_websocket('app', {'t': event_type, 'd': payload})
    get_api = Mock()
    lookup = Mock()
    reply = AsyncMock()
    monkeypatch.setattr(openapi, '_get_api', get_api)
    monkeypatch.setattr(openapi, '_get_ud', lookup)
    monkeypatch.setattr(openapi, 'reply', reply)
    await openapi.get_message(event, None)
    get_api.assert_not_called()
    lookup.assert_not_called()
    assert '私聊' in reply.await_args.args[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(('event_type', 'payload'), [
    ('C2C_MESSAGE_CREATE', {'author': {'user_openid': 'user'}}),
    ('INTERACTION_CREATE', {'chat_type': 2, 'user_openid': 'user'}),
])
async def test_private_notification_delivered_in_direct_chat(monkeypatch, openapi, event_type, payload):
    event = Event.from_websocket('app', {'t': event_type, 'd': payload})
    lookup = AsyncMock(return_value={'code': 0, 'messages': [{'content': 'private notification', 'send_time': 'now'}]})
    reply = AsyncMock()
    monkeypatch.setattr(openapi, '_get_api', lambda: SimpleNamespace(get_private_messages=lookup))
    monkeypatch.setattr(openapi, '_get_ud', lambda uid: {'uin': uid})
    monkeypatch.setattr('core.base.config.cfg.get_bot_setting', lambda appid, key, default: False if key == 'message.use_markdown' else default)
    monkeypatch.setattr(openapi, 'reply', reply)
    await openapi.get_message(event, None)
    lookup.assert_awaited_once()
    assert 'private notification' in reply.await_args.args[1]
    assert '```' not in reply.await_args.args[1]
