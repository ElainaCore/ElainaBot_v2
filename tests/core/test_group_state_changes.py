"""QQ 群公告和机器人状态事件。"""

import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.base.logger import now_str
from core.bot.event import EventHandlerMixin
from core.message.event import (
    GROUP_BOT_PERMISSION_CHANGE,
    GROUP_BOT_PROACTIVE_MSG_CHANGE,
    GROUP_BOT_RECV_SCOPE_CHANGE,
    GROUP_MEMBER_ROLE_CHANGE,
    Event,
)
from core.message.sender import MessageSender
from core.module.hook import HookManager
from core.storage._schema import _SCHEMAS, _migrate_data_tables
from core.storage.log import LogService
from web.tools._message import handlers, shared


def frame(event_type, **fields):
    return {
        'op': 0, 't': event_type, 'id': 'id-' + event_type,
        'd': {'timestamp': 1796119332, 'group_openid': 'g', 'op_member_openid': 'operator', **fields},
    }


@pytest.mark.parametrize('transport', ['websocket', 'webhook'])
@pytest.mark.parametrize(('kind', 'fields'), [
    (GROUP_BOT_PERMISSION_CHANGE, {'changes': [{'permission': 'remove_member', 'enabled': False}]}),
    (GROUP_BOT_PROACTIVE_MSG_CHANGE, {'allow_proactive_msg': False, 'previous_allow_proactive_msg': True}),
    (GROUP_BOT_RECV_SCOPE_CHANGE, {'recv_msg_setting': 'mention_and_context', 'previous_recv_msg_setting': 'all'}),
    (GROUP_MEMBER_ROLE_CHANGE, {'member_openid': 'self', 'member_role': 'admin', 'previous_member_role': 'member',
                                'admin_permissions': [{'permission': 'at_all_members', 'group_authorized': False}]}),
])
def test_group_events(transport, kind, fields):
    if kind != GROUP_MEMBER_ROLE_CHANGE:
        fields = {**fields, 'bot_openid': 'self'}
    raw = frame(kind, **fields)
    event = Event.from_webhook({'X-Bot-Appid': 'app'}, json.dumps(raw)) if transport == 'webhook' else Event.from_websocket('app', raw)
    assert event.is_lifecycle and event.is_group and not event.needs_msg_id
    assert event.needs_event_id == (kind == GROUP_BOT_RECV_SCOPE_CHANGE)
    assert event.reply_endpoint == ('/v2/groups/g/messages' if kind == GROUP_BOT_RECV_SCOPE_CHANGE else '')
    assert event.group_id == 'g' and event.timestamp == 1796119332
    assert event.op_member_openid == 'operator'
    assert event.user_id == event.raw_user_id == ('self' if kind == GROUP_MEMBER_ROLE_CHANGE else 'operator')
    for key, value in fields.items():
        assert getattr(event, key) == value


@pytest.fixture
async def bot(tmp_path, monkeypatch):
    sender = MessageSender(SimpleNamespace(appid='app'))
    logs = LogService(tmp_path, 'app')
    sender.bind_instance(log_service=logs)
    monkeypatch.setattr(MessageSender, 'get_json', AsyncMock())
    try:
        yield SimpleNamespace(appid='app', sender=sender, log_service=logs, name='Bot')
    finally:
        await logs.shutdown()


async def test_state_committed_before_dispatch_and_cached_record_invalidated(bot, monkeypatch):
    monkeypatch.setattr('core.bot.event.cfg', SimpleNamespace(get_bot_setting=lambda appid, key, default: default))
    manager = EventHandlerMixin()
    manager._init_event_state()
    manager._hook_manager = HookManager()
    manager.get_bot = lambda appid: bot
    manager._push_web_log = Mock()
    sender = bot.sender
    seen = []

    async def dispatch(event, bound_sender, **kwargs):
        seen.append(await bound_sender.get_group_record(event.group_id))

    manager._plugin_manager = SimpleNamespace(dispatch=dispatch)

    async def receive(kind, **fields):
        event = Event.from_websocket('app', frame(kind, **fields))
        await manager._on_event(event)
        assert event._group_lifecycle_scope == ('app', 'g')
        assert manager._push_web_log.call_args.args[1]['type'] == kind.lower()
        return seen[-1]

    snapshot = [{'permission': 'remove_member', 'group_authorized': True},
                {'permission': 'at_all_members', 'group_authorized': False}]
    sender.get_json.side_effect = [
        (True, {'group_name': 'Group', 'group_member_num': 5, 'owner_openid': 'owner', 'owner_union_openid': 'union'}),
        (True, {'member_role': 'admin', 'allow_proactive_msg': True, 'recv_msg_setting': 'all', 'admin_permissions': snapshot}),
    ]
    await sender.get_group_info('g')
    await sender.get_group_bot_state('g')
    original = await sender.get_group_record('g')
    assert original['admin_permissions'] == snapshot
    assert original['owner_openid'] == 'owner' and original['owner_union_openid'] == 'union'
    assert original['is_full_access'] and original['is_admin'] and original['allow_proactive_msg']
    manager._record_full_access_group(bot, 'g')
    manager._record_bot_admin(bot, 'g')
    state = await receive(GROUP_BOT_PROACTIVE_MSG_CHANGE, bot_openid='self', allow_proactive_msg=False)
    assert not state['allow_proactive_msg'] and state['is_full_access']
    state = await receive(GROUP_BOT_RECV_SCOPE_CHANGE, bot_openid='self', recv_msg_setting='mention_and_context')
    assert state['recv_msg_setting'] == 'mention_and_context' and not state['is_full_access']
    assert ('app', 'g') not in manager._full_access_cache
    state = await receive(GROUP_BOT_PERMISSION_CHANGE, bot_openid='self', changes=[
        {'permission': 'remove_member', 'enabled': False}, {'permission': 'recall_others_message', 'enabled': True},
        {'permission': 'at_all_members', 'enabled': 'false'}, None,
    ])
    assert {p['permission']: p['group_authorized'] for p in state['admin_permissions']} == {
        'remove_member': False, 'at_all_members': False, 'recall_others_message': True,
    }
    await bot.log_service.group_member_set('g', 'self', '2026-12-01', 'admin', '{"username":"Bot"}')
    state = await receive(GROUP_MEMBER_ROLE_CHANGE, member_openid='self', member_role='member')
    assert not state['is_admin'] and state['admin_permissions'] == []
    assert state['group_member_num'] == 5 and state['owner_openid'] == 'owner'
    member, = state['users']
    assert member['username'] == 'Bot' and member['last_active'] == '2026-12-01'
    assert member['member_role'] == 'member' and member['is_bot']
    await bot.log_service._flush_all()
    row = await bot.log_service.db_fetch_one('SELECT * FROM groups_users WHERE group_id=?', ('g',))
    assert not row['is_admin'] and not row['is_full_access']
    state = await receive(GROUP_MEMBER_ROLE_CHANGE, member_openid='self', member_role='admin', admin_permissions=snapshot)
    assert state['admin_permissions'] == snapshot and state['is_admin']
    assert not state['allow_proactive_msg'] and not state['is_full_access']
    assert sender.get_json.await_count == 2


async def test_concurrent_permission_deltas_survive(bot):
    await asyncio.gather(*(
        bot.log_service.group_bot_permission_change('g', [{'permission': name, 'enabled': True}])
        for name in ('remove_member', 'at_all_members')
    ))
    state = await bot.sender.get_group_record('g')
    assert {p['permission'] for p in state['admin_permissions']} == {'remove_member', 'at_all_members'}


async def test_group_change_notices_match_history_across_pages(bot, monkeypatch):
    manager = EventHandlerMixin()
    manager._init_event_state()
    manager._push_web_log = Mock()
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'app': bot}))
    await bot.log_service.db_execute("INSERT INTO users (user_id, name) VALUES ('operator', '小花')")
    cases = [
        (GROUP_MEMBER_ROLE_CHANGE, dict(member_openid='self', member_role='admin'), '将机器人设为了管理员'),
        (GROUP_BOT_PERMISSION_CHANGE, dict(changes=[
            {'permission': 'remove_member', 'enabled': True},
            {'permission': 'at_all_members', 'enabled': False},
            {'permission': 'recall_others_message', 'enabled': 'false'},
        ]), '调整了机器人管理权限：授予「移除成员」、收回「@全体成员」'),
        (GROUP_MEMBER_ROLE_CHANGE, dict(member_openid='self', previous_member_role='admin', member_role='member'), '撤销了机器人的管理员身份'),
        (GROUP_BOT_RECV_SCOPE_CHANGE, dict(previous_recv_msg_setting='all', recv_msg_setting='mention_and_context'),
         '将消息接收范围从「全部消息」改为「@ 消息及上下文」'),
        (GROUP_BOT_RECV_SCOPE_CHANGE, dict(recv_msg_setting='only_mention'), '将消息接收范围改为「仅 @ 消息」'),
        (GROUP_BOT_PROACTIVE_MSG_CHANGE, dict(allow_proactive_msg=False), '禁止机器人在本群主动发送消息'),
    ]
    live = []
    for i, (kind, fields, text) in enumerate(cases):
        payload = frame(kind, **fields) | {'id': f'change-{i}'}
        await manager._handle_group_state_change(bot, Event.from_websocket('app', payload))
        _, entry = manager._push_web_log.call_args.args
        assert entry['user_id'] == ('self' if kind == GROUP_MEMBER_ROLE_CHANGE else 'operator')
        expected = dict(event_type=kind.lower(), user_id='operator', content=text, event_id=payload['id'])
        assert entry['group_notice'] == expected
        live.append(expected | {'timestamp': entry['timestamp']})
    bot.log_service.add_sync('lifecycle', dict(type='group_join_request', group_id='g', user_id='not-visible'))
    bot.log_service.add_sync('lifecycle', dict(type='group_member_add', group_id='other', user_id='not-visible'))
    await bot.log_service._flush_all()

    async def history(**params):
        body = dict(chat_id='g', appid='app', limit=2, include_raw=False, **params)
        response = await handlers.handle_get_chat_history(SimpleNamespace(json=AsyncMock(return_value=body)))
        return json.loads(response.text)['data']

    messages = []
    cursor = ''
    for _ in range(3):
        page = await history(cursor=cursor)
        messages[:0] = page['messages']
        cursor = page['next_cursor']
    assert not cursor and len(messages) == len(live)
    for row, notice in zip(messages, live, strict=True):
        assert {key: row[key] for key in notice} == notice
        assert row['nickname'] == '小花' and not row['raw_message'] and not row['message_id']
    assert (await history(chat_type='user'))['messages'] == []


async def test_missing_operator_and_same_second_history(bot, monkeypatch):
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'app': bot}))
    row = dict(group_id='g', user_id='self', timestamp=now_str())
    bot.log_service.add_sync('lifecycle', dict(row, type='group_member_role_change', extra='{"d":{"member_role":"admin"}}'))
    bot.log_service.add_sync('lifecycle', dict(row, type='group_bot_recv_scope_change', extra='invalid'))
    bot.log_service.add_sync('lifecycle', dict(row, type='group_member_del'))
    bot.log_service.add_sync('message', dict(row, message_id='reply', direction='receive', content='你好'))
    await bot.log_service._flush_all()

    async def page(**params):
        body = dict(chat_id='g', appid='app', **params)
        response = await handlers.handle_get_chat_history(SimpleNamespace(json=AsyncMock(return_value=body)))
        return json.loads(response.text)['data']

    full = await page()
    assert full['last_msg_id'] == 'reply'
    messages = full['messages']
    assert len(messages) == 4
    role, scope, member = [item for item in messages if item.get('event_type')]
    assert role['user_id'] == '' and role['content'] == '将机器人设为了管理员'
    assert scope['content'] == '调整了消息接收范围'
    assert member['event_type'] == 'member_remove' and member['user_id'] == 'self'
    cursor, ids = '', []
    for _ in messages:
        part = await page(limit=1, cursor=cursor)
        ids.insert(0, part['messages'][0]['id'])
        cursor = part['next_cursor']
    assert not cursor and ids == [item['id'] for item in messages]


async def test_announcement_pages_and_errors(bot, monkeypatch):
    sender = bot.sender
    first = {'announces': [{'type': 'instruction'}, {'type': 'announcement', 'images': ['https://example.org/1']}], 'next_cursor': 'x+y='}
    sender.get_json.return_value = True, first
    assert await sender.get_group_announces('g') == first
    sender.get_json.assert_awaited_with('/v2/groups/g/announces', params={'limit': 10})
    sender.get_json.return_value = True, {}
    assert await sender.get_group_announces('g', limit=99, cursor='x+y=', return_error=True) == ({'announces': [], 'next_cursor': ''}, None)
    sender.get_json.assert_awaited_with('/v2/groups/g/announces', params={'limit': 50, 'cursor': 'x+y='})
    failure = {'code': 123, 'err_code': 11253}
    sender.get_json.return_value = False, failure
    assert await sender.get_group_announcements('g', return_error=True) == (None, failure)
    assert await sender.get_group_announces('g') is None
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'app': bot}))
    request = SimpleNamespace(json=AsyncMock(return_value={'appid': 'app', 'group_id': 'g', 'cursor': 'x+y='}))
    result = await handlers.handle_get_group_announces(request)
    assert result.status == 403 and json.loads(result.text)['code'] == 11253
    sender.get_json.return_value = True, first
    result = await handlers.handle_get_group_announces(request)
    assert json.loads(result.text)['data'] == first
    sender.get_json.assert_awaited_with('/v2/groups/g/announces', params={'limit': 10, 'cursor': 'x+y='})


def test_upgrade_existing_group_data_is_idempotent():
    with closing(sqlite3.connect(':memory:')) as conn:
        conn.executescript("""
            CREATE TABLE groups_users (
                group_id TEXT PRIMARY KEY, group_name TEXT, group_member_num INTEGER, is_admin INTEGER,
                is_full_access INTEGER, allow_proactive_msg INTEGER, in_group INTEGER,
                group_finger_memo TEXT, group_class_text TEXT, group_tags TEXT
            );
            INSERT INTO groups_users VALUES ('g', '群名', 7, 1, 0, 1, 1, '简介', '分类', '["标签"]');
            PRAGMA user_version = 20002;
        """)
        conn.executescript(_SCHEMAS['data'])
        _migrate_data_tables(conn)
        assert conn.execute('SELECT owner_openid,owner_union_openid,admin_permissions FROM groups_users').fetchone() == ('', '', '[]')
        conn.execute("UPDATE groups_users SET owner_openid='owner', recv_msg_setting='only_mention'")
        _migrate_data_tables(conn)
        row = conn.execute('SELECT group_name,group_member_num,group_tags,is_admin,allow_proactive_msg,owner_openid,recv_msg_setting FROM groups_users').fetchone()
        assert row == ('群名', 7, '["标签"]', 1, 1, 'owner', 'only_mention')


async def test_slow_member_lookup_cannot_restore_stale_group_cache(bot, monkeypatch):
    await bot.log_service.db_execute("INSERT INTO groups_users (group_id,allow_proactive_msg) VALUES ('g',1)")
    started = asyncio.Event()
    resume = asyncio.Event()

    async def slow_read(group_id):
        started.set()
        await resume.wait()
        return []

    monkeypatch.setattr(bot.log_service, 'group_member_entries', slow_read)
    pending = asyncio.create_task(bot.sender.get_group_record('g'))
    await asyncio.wait_for(started.wait(), 3)
    manager = EventHandlerMixin()
    manager._push_web_log = Mock()
    await manager._handle_group_state_change(bot, Event.from_websocket('app', frame(GROUP_BOT_PROACTIVE_MSG_CHANGE, allow_proactive_msg=False)))
    resume.set()
    await pending
    assert not (await bot.sender.get_group_record('g'))['allow_proactive_msg']


async def test_group_departure_clears_permissions_even_with_pending_writes(bot):
    manager = EventHandlerMixin()
    manager._init_event_state()
    manager._push_web_log = Mock()
    await bot.log_service.group_bot_role_change('g', 'bot', 'admin', [{'permission': 'at_all_members', 'group_authorized': True}])
    manager._record_full_access_group(bot, 'g')
    manager._record_bot_admin(bot, 'g')
    await manager._handle_group_del(bot, Event.from_websocket('app', frame('GROUP_DEL_ROBOT')))
    await bot.log_service._flush_all()
    record = await bot.sender.get_group_record('g')
    assert not record['in_group'] and not record['is_admin'] and not record['is_full_access']
    assert not record['admin_permissions']


async def test_panel_default_send_uses_current_group_switch(bot, monkeypatch):
    send = AsyncMock(return_value=(True, {}, {}))
    monkeypatch.setattr(MessageSender, 'send_to_group', send)
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'app': bot}))
    request = SimpleNamespace(content_type='application/json', json=AsyncMock(return_value={
        'appid': 'app', 'chat_type': 'group', 'chat_id': 'g', 'content': 'test', 'msg_id': 'reply',
    }))
    await bot.log_service.db_execute("INSERT INTO groups_users (group_id,is_full_access,allow_proactive_msg) VALUES ('g',1,1)")
    assert (await handlers.handle_send_message(request)).status == 200
    assert send.await_args.kwargs['msg_id'] == ''
    await bot.log_service.db_execute("UPDATE groups_users SET allow_proactive_msg=0 WHERE group_id='g'")
    assert (await handlers.handle_send_message(request)).status == 200
    assert send.await_args.kwargs['msg_id'] == 'reply'
