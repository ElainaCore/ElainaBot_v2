"""API 测试: 消息管理模块 (message/chats, history, send, nickname, nicknames, recall)"""

import pytest

from tests.helpers import assert_success_response


class TestMessageChats:
    """聊天列表接口测试"""

    async def test_get_chats(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/chats',
            json={'type': 'group'},
            cookies=auth_cookies,
        )
        assert resp.status == 200
        data = await resp.json()
        assert_success_response(data)
        assert 'data' in data
        chat_data = data['data']
        assert 'chats' in chat_data
        assert 'total' in chat_data

    async def test_get_chats_with_search(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/chats',
            json={'type': 'group', 'search': 'nonexistent'},
            cookies=auth_cookies,
        )
        assert resp.status == 200

    async def test_get_chats_pagination(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/chats',
            json={'type': 'group', 'page': 1, 'page_size': 10},
            cookies=auth_cookies,
        )
        assert resp.status == 200

    async def test_get_chats_no_auth(self, api_client):
        resp = await api_client.post('/api/message/chats', json={'type': 'group'})
        assert resp.status == 401


class TestMessageHistory:
    """聊天记录接口测试"""

    async def test_get_history_missing_chat_id(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/history',
            json={},
            cookies=auth_cookies,
        )
        assert resp.status == 200
        data = await resp.json()
        chat_data = data.get('data', {})
        assert chat_data.get('messages') == []

    async def test_get_history_with_chat_id(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/history',
            json={'chat_type': 'group', 'chat_id': 'test_group'},
            cookies=auth_cookies,
        )
        assert resp.status == 200
        data = await resp.json()
        assert_success_response(data)
        assert 'data' in data

    async def test_get_history_with_before_date(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/history',
            json={
                'chat_type': 'group',
                'chat_id': 'test_group',
                'before_date': '2026-01-01',
            },
            cookies=auth_cookies,
        )
        assert resp.status == 200


class TestMessageSend:
    """发送消息接口测试"""

    async def test_send_missing_params(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/send',
            json={},
            cookies=auth_cookies,
        )
        assert resp.status in (400, 500)

    async def test_send_empty_content(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/send',
            json={'chat_type': 'group', 'chat_id': 'test', 'msg_type': 'text', 'content': ''},
            cookies=auth_cookies,
        )
        assert resp.status in (400, 500)

    async def test_send_no_auth(self, api_client):
        resp = await api_client.post('/api/message/send', json={})
        assert resp.status == 401


class TestMessageNickname:
    """昵称查询接口测试"""

    async def test_get_nickname_missing_uid(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/nickname',
            json={},
            cookies=auth_cookies,
        )
        assert resp.status == 400

    async def test_get_nickname(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/nickname',
            json={'user_id': 'test_user_001'},
            cookies=auth_cookies,
        )
        assert resp.status == 200
        data = await resp.json()
        assert_success_response(data)

    async def test_get_nicknames_batch_missing_uids(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/nicknames',
            json={},
            cookies=auth_cookies,
        )
        assert resp.status == 400

    async def test_get_nicknames_batch(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/nicknames',
            json={'user_ids': ['user_001', 'user_002']},
            cookies=auth_cookies,
        )
        assert resp.status == 200
        data = await resp.json()
        assert_success_response(data)
        assert 'data' in data


class TestMessageRecall:
    """撤回消息接口测试"""

    async def test_recall_missing_params(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/message/recall',
            json={},
            cookies=auth_cookies,
        )
        assert resp.status in (400, 500)

    async def test_recall_no_auth(self, api_client):
        resp = await api_client.post('/api/message/recall', json={})
        assert resp.status == 401


async def test_selected_offline_bot_never_uses_online_sender(api_client, auth_cookies, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    sender = SimpleNamespace(
        send_to_user=AsyncMock(return_value=(True, {}, {})),
        delete=AsyncMock(return_value=(True, {})),
        get_group_record=AsyncMock(),
    )
    other_sender = SimpleNamespace(send_to_user=AsyncMock(return_value=(True, {}, {})))
    bots = {'first': SimpleNamespace(appid='first', sender=sender)}
    manager = SimpleNamespace(_bots=bots)
    monkeypatch.setattr('web.tools._message.shared._bot_manager', manager)
    message = {'chat_type': 'user', 'chat_id': 'user', 'content': 'test'}

    for route, payload in (
        ('send', message),
        ('recall', {'chat_type': 'user', 'chat_id': 'user', 'message_id': 'message'}),
        ('group-member/mute', {'group_id': 'group', 'user_id': 'user'}),
        ('group-member/unmute', {'group_id': 'group', 'user_id': 'user'}),
        ('group-member/remove', {'group_id': 'group', 'user_id': 'user'}),
    ):
        response = await api_client.post('/api/message/' + route, json={**payload, 'appid': 'selected'}, cookies=auth_cookies)
        assert response.status == 400
        assert (await response.json())['success'] is False
    sender.send_to_user.assert_not_awaited()
    sender.delete.assert_not_awaited()
    sender.get_group_record.assert_not_awaited()

    response = await api_client.post('/api/message/send', json=message, cookies=auth_cookies)
    assert_success_response(await response.json())
    sender.send_to_user.assert_awaited_once()
    bots['selected'] = SimpleNamespace(appid='selected', sender=other_sender)
    response = await api_client.post('/api/message/send', json={**message, 'appid': 'selected'}, cookies=auth_cookies)
    assert_success_response(await response.json())
    other_sender.send_to_user.assert_awaited_once()
    sender.send_to_user.assert_awaited_once()


@pytest.fixture
async def moderation(api_client, auth_cookies, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from core.message.sender import MessageSender
    from core.storage.log import LogService

    logs = LogService(tmp_path, 'app')
    sender = MessageSender(SimpleNamespace(appid='app'))
    sender.bind_instance(log_service=logs)
    post = AsyncMock(return_value=(True, {}))
    monkeypatch.setattr(MessageSender, 'post_json', post)
    bot = SimpleNamespace(appid='app', sender=sender, log_service=logs)
    monkeypatch.setattr('web.tools._message.shared._bot_manager', SimpleNamespace(_bots={'app': bot}))
    monkeypatch.setattr('core.message.bot_openid.known_ids', lambda appid: ['self'])

    async def call(action, **params):
        route = {'roles': 'group-roles', 'blocked': 'group-blacklist'}.get(action, 'group-member/' + action)
        body = {'appid': 'app', 'group_id': 'g', 'user_id': 'u', **params}
        return await api_client.post('/api/message/' + route, json=body, cookies=auth_cookies)

    try:
        await logs.db_execute("INSERT INTO groups_users(group_id, in_group, is_admin, group_member_num, owner_openid) "
                              "VALUES ('g',1,1,20,'owner')")
        await logs.group_bot_permission_change('g', [{'permission': 'remove_member', 'enabled': True}])
        for uid, role in [('u', 'member'), ('admin', 'admin'), ('owner', ''), ('bot', ''), ('self', '')]:
            await logs.group_member_set('g', uid, '2026-01-01', role, is_bot=uid == 'bot')
        yield call, post, logs, sender
    finally:
        await logs.shutdown()


async def test_group_blacklist_roundtrip_without_removing_member(moderation, monkeypatch):
    from unittest.mock import AsyncMock

    from core.message.sender import MessageSender

    call, post, logs, sender = moderation
    get = AsyncMock(return_value=(True, {'users': [
        {'member_openid': 'u', 'username': '小白', 'union_openid': 'private'}, 'left',
    ], 'next_cursor': 'next'}))
    monkeypatch.setattr(MessageSender, 'get_json', get)
    roles = await (await call('roles')).json()
    assert roles['bot_can_blacklist'] and roles['data']['owner']['role'] == 'owner'
    assert (await call('blacklist')).status == 200
    post.assert_awaited_once_with('/v2/groups/g/member_blacklist', {'op': 'add', 'member_openids': ['u']})
    assert (await sender.get_group_record('g'))['group_member_num'] == 20
    assert (await logs.group_moderation_info('g', 'u'))[2]
    page = await (await call('blocked', cursor='start')).json()
    get.assert_awaited_once_with('/v2/groups/g/member_blacklist', params={'cursor': 'start', 'limit': 50})
    assert page['data'] == {'users': [{'user_id': 'u', 'nickname': '小白'}, {'user_id': 'left', 'nickname': ''}], 'next_cursor': 'next'}
    post.reset_mock()
    assert (await call('unblacklist', user_id='left')).status == 200
    post.assert_awaited_once_with('/v2/groups/g/member_blacklist', {'op': 'del', 'member_openids': ['left']})
    for action in ('blacklist', 'unblacklist'):
        post.return_value = True, {'fail_openids': ['u']}
        assert (await call(action)).status == 502
    get.return_value = False, {'message': '无权读取'}
    assert (await call('blocked')).status == 502
    post.reset_mock()
    get.reset_mock()
    for uid in ('admin', 'owner', 'bot', 'self'):
        assert (await call('blacklist', user_id=uid)).status == 400
    assert (await call('blacklist', user_id='left')).status == 409
    await logs.db_execute("UPDATE groups_users SET is_admin=0 WHERE group_id='g'")
    roles = await (await call('roles')).json()
    assert not roles['bot_can_blacklist'] and roles['data']['owner']['role'] == 'owner'
    for action in ('blacklist', 'unblacklist', 'blocked'):
        assert (await call(action, appid='')).status == 400
        assert (await call(action, appid='offline')).status == 400
        assert (await call(action)).status == 403
    await logs.db_execute("UPDATE groups_users SET is_admin=1,in_group=0 WHERE group_id='g'")
    for action in ('blacklist', 'unblacklist', 'blocked'):
        assert (await call(action)).status == 409
    post.assert_not_awaited()
    get.assert_not_awaited()


async def test_panel_moderation_checks_ids_and_missing_group(moderation):
    call, post, _, _ = moderation
    roles = await (await call('roles', group_id='missing', user_ids=['u'])).json()
    assert not roles['bot_is_admin'] and not roles['bot_can_unmute'] and not roles['bot_can_remove']

    for key in ('group_id', 'user_id'):
        for invalid in (None, 42, [], '  '):
            assert (await call('unmute', **{key: invalid})).status == 400
    post.assert_not_awaited()
    assert (await call('unmute', group_id=' g ', user_id=' u ')).status == 200
    post.assert_awaited_once_with('/v2/groups/g/restrict_chat_setting', {'members': [{'op': 'del', 'member_openid': 'u'}]})


async def test_panel_unmute_and_remove_one_member(moderation):
    call, post, logs, sender = moderation
    roles = await (await call('roles', user_ids=['u'])).json()
    assert roles['bot_can_remove'] and roles['bot_can_unmute']
    assert (await call('mute', minutes=0)).status == 400
    mute = await (await call('mute', minutes=60)).json()
    post.assert_awaited_once_with('/v2/groups/g/restrict_chat_setting', {'members': [
        {'op': 'add', 'member_openid': 'u', 'mute_expire_at': mute['data']['mute_expire_at']},
    ]})
    post.reset_mock()
    assert (await call('unmute')).status == 200
    post.assert_awaited_once_with('/v2/groups/g/restrict_chat_setting', {'members': [{'op': 'del', 'member_openid': 'u'}]})
    post.reset_mock()
    assert (await sender.get_group_record('g'))['group_member_num'] == 20
    assert (await call('remove')).status == 200
    assert (await call('remove')).status == 409
    post.assert_awaited_once_with('/v2/groups/g/batch_remove_members', {'member_openids': ['u']})
    assert not await logs.group_member_remove('g', 'u', adjust_count=True)
    assert (await sender.get_group_record('g'))['group_member_num'] == 19
    assert (await (await call('roles', user_ids=['u'])).json())['data'] == {}


async def test_panel_rechecks_membership_permissions_and_qq_failures(moderation):
    call, post, logs, sender = moderation
    for action in ('unmute', 'remove'):
        assert (await call(action, appid='')).status == 400
        for uid in ('admin', 'owner', 'bot', 'self'):
            assert (await call(action, user_id=uid)).status == 400
        assert (await call(action, user_id='unknown')).status == 409
    await logs.group_bot_permission_change('g', [{'permission': 'remove_member', 'enabled': False}])
    roles = await (await call('roles', user_ids=['u'])).json()
    assert not roles['bot_can_remove'] and roles['bot_can_unmute']
    assert (await call('remove')).status == 403
    post.assert_not_awaited()
    assert (await call('unmute')).status == 200
    await logs.group_bot_permission_change('g', [{'permission': 'remove_member', 'enabled': True}])
    post.return_value = True, {'fail_openids': ['u']}
    assert (await call('remove')).status == 502
    assert (await call('unmute')).status == 502
    post.return_value = False, {'code': 40103012}
    rejected = await call('remove')
    assert rejected.status == 502 and '群主' in (await rejected.json())['message']
    assert (await sender.get_group_record('g'))['group_member_num'] == 20
    post.reset_mock()
    await logs.db_execute("UPDATE groups_users SET is_admin=0 WHERE group_id='g'")
    assert (await call('unmute')).status == 403
    assert (await call('remove')).status == 403
    await logs.db_execute("UPDATE groups_users SET is_admin=1,in_group=0 WHERE group_id='g'")
    assert (await call('remove')).status == 409
    post.assert_not_awaited()


async def test_panel_moderation_resolves_only_this_group_member_openid(moderation, monkeypatch):
    from datetime import date

    from core.base.config import cfg

    call, post, logs, sender = moderation
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda app, key, default: True if key == 'identity.use_union_id_for_group' else default)
    today = date.today().isoformat()
    await logs.group_member_touch('g', 'u', today)
    for group, raw in [('g', 'native'), ('different', 'unrelated')]:
        logs.add_sync('message', dict(group_id=group, user_id='u', raw_user_id=raw, direction='receive'))
    await logs._flush_type('message')
    assert (await call('unmute')).status == 200
    post.assert_awaited_once_with('/v2/groups/g/restrict_chat_setting', {'members': [{'op': 'del', 'member_openid': 'native'}]})
    post.reset_mock()
    assert (await call('blacklist')).status == 200
    post.assert_awaited_once_with('/v2/groups/g/member_blacklist', {'op': 'add', 'member_openids': ['native']})
    post.reset_mock()
    await logs.group_member_set('g', 'native', today, 'admin', '{"union_openid":"u"}')
    assert (await call('remove')).status == 400
    assert (await call('blacklist')).status == 400
    post.assert_not_awaited()
    await logs.group_member_set('g', 'native', today, 'member', '{"union_openid":"u"}')
    response = await call('remove')
    assert (await response.json())['data']['removed_ids'] == ['u', 'native']
    post.assert_awaited_once_with('/v2/groups/g/batch_remove_members', {'member_openids': ['native']})
    assert (await sender.get_group_record('g'))['group_member_num'] == 19
    assert (await (await call('roles', user_ids=['native', 'u'])).json())['data'] == {}


async def test_group_member_nicknames(api_client, auth_cookies, monkeypatch):
    import sqlite3
    from contextlib import closing
    from types import SimpleNamespace

    def query_data(sql, params):
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            db.executescript("""
                CREATE TABLE users (user_id TEXT PRIMARY KEY, name TEXT);
                CREATE TABLE group_members (group_id TEXT, user_id TEXT, extra TEXT);
                INSERT INTO users VALUES ('a', '小花'), ('b', ' ');
                INSERT INTO group_members VALUES
                    ('g', 'a', '{"username":"旧昵称"}'),
                    ('g', 'b', '{"username":"小白","union_openid":"private"}'),
                    ('g', 'c', 'invalid'), ('other', 'd', '');
            """)
            return [dict(row) for row in db.execute(sql, params)]

    bot = SimpleNamespace(appid='bot', log_service=SimpleNamespace(query_data=query_data))
    monkeypatch.setattr('web.tools._message.shared._bot_manager', SimpleNamespace(_bots={'bot': bot}))
    resp = await api_client.post('/api/message/group-members', json={'group_id': 'g', 'appid': 'bot'}, cookies=auth_cookies)
    assert (await resp.json())['data']['members'] == [
        {'appid': 'bot', 'user_id': 'a', 'nickname': '小花'},
        {'appid': 'bot', 'user_id': 'b', 'nickname': '小白'},
        {'appid': 'bot', 'user_id': 'c', 'nickname': ''},
    ]


def test_nickname_search_only_looks_up_ids_in_selected_chats(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    from types import SimpleNamespace

    from core.base.cache import ExpiringCache
    from web.tools._message import query, shared

    calls = []

    class Store:
        def __init__(self, name):
            self.directory = tmp_path / name
            self.directory.mkdir()

        def _resolve_db_path(self, kind, day=None):
            return self.directory / f'{kind}.db'

        def query_data(self, sql, params):
            calls.append(params)
            with closing(sqlite3.connect(self._resolve_db_path('data'))) as conn:
                conn.row_factory = sqlite3.Row
                return [dict(row) for row in conn.execute(sql, params)]

    bots = {name: SimpleNamespace(log_service=Store(name)) for name in ('first', 'second')}
    for name, bot in bots.items():
        with closing(sqlite3.connect(bot.log_service._resolve_db_path('data'))) as conn, conn:
            conn.execute('CREATE TABLE users (user_id TEXT PRIMARY KEY, name TEXT)')
            conn.executemany('INSERT INTO users VALUES (?,?)', [('active', name), ('historic', name)])
    with closing(sqlite3.connect(bots['second'].log_service._resolve_db_path('message'))) as conn, conn:
        conn.execute('CREATE TABLE log (id INTEGER PRIMARY KEY, timestamp, group_id, user_id)')
        conn.execute("INSERT INTO log VALUES (1,'12:00','','active')")
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots=bots))
    monkeypatch.setattr(shared, '_base_dir', str(tmp_path))
    monkeypatch.setattr(shared, '_nickname_cache', ExpiringCache(10))
    monkeypatch.setattr('web.tools._message.chat_index._schedule', lambda *args: None)
    rows, total, _, _ = query.query_chats_page('user', 'second', 'first', 1, 10, {})
    assert [row['chat_id'] for row in rows] == ['active']
    assert total == 1
    assert calls and all(params == ('active',) for params in calls)
    assert query.query_chats_page('user', 'second', 'second', 1, 10, {})[1] == 0
