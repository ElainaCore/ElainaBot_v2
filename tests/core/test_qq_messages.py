"""QQ 消息、事件及 OpenAPI 失败路径。只使用模拟响应和临时 SQLite 库。"""

import json
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from core.base.config import cfg
from core.bot.event import EventHandlerMixin
from core.message import _http, _sender_log, media
from core.message.event import LIFECYCLE_TYPES, Event
from core.message.sender import MessageSender
from core.network.access import TokenManager
from core.network.api_errors import qq_response_ok
from core.network.http_compat import AsyncHttpClient, HttpResponse
from core.storage.log import LogService


def response(status=200, **body):
    return HttpResponse(status, json.dumps(body).encode(), {})


@pytest.fixture
def sender(monkeypatch):
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default=None: default)
    monkeypatch.setattr(cfg, 'get', lambda section, key, default=None: default)
    monkeypatch.setattr(_http, 'report_api_error', Mock())
    monkeypatch.setattr(_sender_log, '_get_hooks', lambda: SimpleNamespace(has=lambda name: False))
    manager = SimpleNamespace(appid='bot', get_token=AsyncMock(return_value='first'), refresh_token=AsyncMock())
    sender = MessageSender(manager)
    sender._client = SimpleNamespace(is_closed=False, request=AsyncMock(return_value=response(id='sent')))
    return sender


@pytest.fixture
async def logs(tmp_path):
    service = LogService(tmp_path, 'bot')
    try:
        yield service
    finally:
        await service.shutdown()


def event(sender, name='C2C_MESSAGE_CREATE', **body):
    if not body:
        body = {'id': 'message', 'author': {'user_openid': 'user'}, 'content': 'hello'}
    result = Event.from_websocket('bot', {'t': name, 'id': 'outer', 'd': body})
    result._sender = sender
    return result


def payloads(sender):
    return [call.kwargs['json'] for call in sender._client.request.await_args_list]


@pytest.fixture
def dm_handler(monkeypatch):
    from core.plugin import decorators

    monkeypatch.setattr(decorators, '_pending_handlers', [])
    monkeypatch.setattr(decorators, '_pending_on_load', [])
    # 插件加载测试可能已将 plugins 包绑定到临时目录。
    with patch.dict(sys.modules):
        sys.modules.pop('plugins', None)
        runpy.run_module('plugins.system.app.admin')
    return next(h for h in decorators._pending_handlers if h['func'].__name__ == 'send_dm')


@pytest.mark.parametrize(('raw', 'expected'), [
    ('dm你好', '你好'),
    ('dm<@other> 你好', '<@other> 你好'),
    ('dm按钮[(确认,ok)]', '❌ 消息内容不能为空\n💡 使用格式：dm+消息内容'),
])
async def test_dm_does_not_mention_sender(sender, dm_handler, raw, expected):
    source = event(sender, id='message', author={'user_openid': 'user'}, content=raw)
    await dm_handler['func'](source, dm_handler['compiled'].match(source.content))
    body, = payloads(sender)
    assert body['markdown']['content'] == expected


@pytest.mark.parametrize('formula', [
    r'$$\textcolor{#FF0000}{纯红色}$$',
    r'$\rotatebox{30}{\text{甲}}\neq\tau$',
    r'\(\times\) 与 \[\rightleftarrows\]',
    r'\begin{aligned}\text{甲}\\' '\n' r'\text{乙}\end{aligned} \ref{例}',
])
async def test_dm_preserves_latex_and_decodes_surrounding_text(sender, dm_handler, formula):
    raw = r'dm前文\n' + formula + r'\t后文\r\\末尾\\n续行按钮[(确认,ok)]'
    source = event(sender, id='message', author={'user_openid': 'user'}, content=raw)
    await dm_handler['func'](source, dm_handler['compiled'].match(source.content))
    body, = payloads(sender)
    assert body['markdown']['content'] == f'前文\n{formula}\t后文\r\\末尾\\\n续行'
    assert body['keyboard']['content']['rows'][0]['buttons'][0]['action']['data'] == 'ok'


@pytest.mark.parametrize('field', ['prompt_buttons', 'prompt_keyboard'])
async def test_removed_prompt_fields_never_reach_qq(sender, field):
    for send, args in (
        (event(sender).reply, ('正文',)),
        (sender.send_to_user, ('user', '正文')),
        (sender.send_to_group, ('group', '正文')),
        (sender.send_to_channel, ('channel', '正文')),
    ):
        with pytest.raises(TypeError, match=field):
            await send(*args, **{field: ['旧选项']})
    sender._client.request.assert_not_awaited()


async def test_inline_keyboard_and_private_suggestions(sender):
    await event(sender).reply('请选择', buttons=[[{'text': '确认', 'style': 4}]], suggest_prompt=['继续'])
    body, = payloads(sender)
    assert body['keyboard']['content']['rows'][0]['buttons'][0]['render_data']['style'] == 4
    assert body['suggest_prompt'] == [{'text': '继续'}]
    assert not {'prompt_buttons', 'prompt_keyboard'}.intersection(body)


@pytest.mark.parametrize('kind', [0, 2])
async def test_private_suggestions(sender, kind):
    suggestions = ['继续', {'text': '一' * 20}, '结束']
    await event(sender).reply('正文', msg_type=kind, suggest_prompt=suggestions)
    await sender.send_to_user('user', '正文', msg_type=kind, suggest_prompt=suggestions)
    reply, push = payloads(sender)
    assert reply['msg_id'] == 'message' and 'event_id' not in reply
    assert 'msg_id' not in push
    for body in (reply, push):
        assert body['msg_type'] == kind
        assert body['suggest_prompt'] == [{'text': '继续'}, {'text': '一' * 20}, {'text': '结束'}]


@pytest.mark.parametrize('bad', [[], ['a'] * 4, ['一' * 21], [' '], [{}], [None], [{'text': 1}]])
async def test_invalid_suggestions_fail_before_first_fragment(sender, bad):
    with pytest.raises(ValueError, match='suggest_prompt'):
        await event(sender).reply_stream(['正文'], suggest_prompt=bad)
    with pytest.raises(ValueError, match='suggest_prompt'):
        await sender.send_to_user('user', '正文', suggest_prompt=bad)
    sender._client.request.assert_not_awaited()


async def test_suggestions_are_private_text_or_markdown_only(sender):
    with pytest.raises(ValueError):
        await sender.send_to_group('g', '正文', suggest_prompt=['继续'])
    with pytest.raises(ValueError):
        await sender.send_to_channel('c', '正文', suggest_prompt=['继续'])
    with pytest.raises(ValueError):
        await event(sender).reply(media={'file_info': 'file'}, suggest_prompt=['继续'])
    sender._client.request.assert_not_awaited()


@pytest.mark.parametrize(('mode', 'contents'), [('append', ['甲', '乙丙', '']), ('replace', ['甲', '甲乙丙', '甲乙丙'])])
async def test_stream_flushes_pending_body_before_suggestions(sender, mode, contents):
    sender._client.request.side_effect = [response(id='s1'), response(id='s2'), response(id='final')]
    result = await event(sender).reply_stream(iter('甲乙丙'), input_mode=mode, msg_seq=4, suggest_prompt=['继续'], min_interval=60)
    assert result['id'] == 'final'
    bodies = payloads(sender)
    assert [p['content_raw'] for p in bodies] == contents
    assert [p['input_state'] for p in bodies] == [1, 1, 20]
    assert [p['index'] for p in bodies] == [0, 1, 2]
    assert [p.get('stream_msg_id') for p in bodies] == [None, 's1', 's2']
    assert [p['msg_seq'] for p in bodies] == [4, 5, 6]
    assert all(p['msg_id'] == 'message' for p in bodies)
    assert [p.get('suggest_prompt') for p in bodies] == [None, None, [{'text': '继续'}]]


async def test_stream_generated_and_no_suggestions(sender):
    generate = AsyncMock(return_value=['详细解释'])
    await sender.send_stream_to_user('user', '内容', suggest_prompt=generate, input_mode='append')
    generate.assert_awaited_once_with('内容')
    assert [p['input_state'] for p in payloads(sender)] == [1, 11, 20]
    assert [p.get('suggest_prompt') for p in payloads(sender)] == [None, None, [{'text': '详细解释'}]]
    sender._client.request.reset_mock()
    await event(sender).reply_stream(['内容'], msg_seq=5)
    assert [(p['input_state'], p['msg_seq']) for p in payloads(sender)] == [(1, 5), (10, 5)]
    assert all('suggest_prompt' not in p for p in payloads(sender))


async def test_scope_change_is_a_passive_group_reply(sender, logs):
    sender.bind_instance(log_service=logs)
    bot = SimpleNamespace(sender=sender, log_service=logs, appid='bot')
    handler = EventHandlerMixin()
    handler._init_event_state()
    handler._log_lifecycle = Mock()
    data = {'group_openid': 'group', 'id': 'inner', 'op_member_openid': 'admin',
            'previous_recv_msg_setting': 'only_mention', 'recv_msg_setting': 'all'}
    change = Event.from_webhook({'X-Bot-Appid': 'bot'}, {'t': 'GROUP_BOT_RECV_SCOPE_CHANGE', 'id': 'outer', 'd': data})
    await handler._handle_group_state_change(bot, change)
    assert (await sender.get_group_record('group'))['is_full_access']
    await sender.reply(change, '已开启')
    assert sender._client.request.await_args.args[1] == '/v2/groups/group/messages'
    assert payloads(sender)[0]['event_id'] == 'outer'
    assert 'msg_id' not in payloads(sender)[0]
    for name in ('GROUP_MSG_RECEIVE', 'GROUP_MSG_REJECT'):
        assert name not in LIFECYCLE_TYPES and name not in handler._LIFECYCLE_HANDLERS
        assert not event(sender, name, **data).reply_endpoint


@pytest.mark.parametrize('status', [200, 503])
async def test_bounded_retry_reuses_payload(sender, monkeypatch, status):
    sleep = AsyncMock()
    monkeypatch.setattr(_http.asyncio, 'sleep', sleep)
    sender._client.request.return_value = response(status, err_code='59999999', message='busy')
    ok, result, original = await sender.send_to_group('g', '内容', msg_id='msg')
    assert not ok and result['err_code'] == '59999999'
    assert payloads(sender) == [original] * 3
    assert sleep.await_count == 2
    assert 1 <= sleep.await_args_list[0].args[0] <= 1.25
    assert 2 <= sleep.await_args_list[1].args[0] <= 2.5


async def test_token_refresh_once_and_shared_retry_budget(sender, monkeypatch):
    monkeypatch.setattr(_http.asyncio, 'sleep', AsyncMock())
    sender._token_mgr.refresh_token.side_effect = lambda: setattr(sender._token_mgr.get_token, 'return_value', 'new')
    sender._client.request.side_effect = [
        response(401, err_code=40011027, code=0), response(err_code=50000000), response(err_code=40011027),
    ]
    ok, data = await sender.get_json('/v2/menu')
    assert not ok and data['err_code'] == 40011027
    sender._token_mgr.refresh_token.assert_awaited_once()
    assert [call.kwargs['headers']['Authorization'] for call in sender._client.request.await_args_list] == ['QQBot first', 'QQBot new', 'QQBot new']


@pytest.mark.parametrize('code', [11244, 40011003, 40034004, 40034145, 40034146, 49999999, 60000000])
async def test_other_codes_do_not_retry_even_with_retry_message(sender, code):
    sender._client.request.return_value = response(err_code=code, message='请重试', code=50000000)
    ok, result = await sender.get_json('/v2/menu')
    assert not ok and result['err_code'] == code
    sender._client.request.assert_awaited_once()
    sender._token_mgr.refresh_token.assert_not_awaited()


async def test_no_blind_resend_of_proactive_message(sender):
    sender._client.request.return_value = response(503, err_code=50035001)
    ok, _, _ = await sender.send_to_user('user', '正文')
    assert not ok
    sender._client.request.assert_awaited_once()


@pytest.mark.parametrize(('status', 'data', 'ok'), [
    (200, {'code': 40011028}, True),
    (200, {'err_code': '40011028'}, False),
    (200, {'err_code': 0, 'success': False}, False),
    (200, {'fail_openids': ['u']}, True),
    (200, {'fail_openids': ['u'], 'success': False}, False),
    (202, {'err_code': 40034005}, False),
    (204, {}, True),
    (302, {}, False),
    (403, {'err_code': 0}, False),
])
def test_qq_response_status(status, data, ok):
    assert qq_response_ok(status, data) is ok


@pytest.mark.parametrize('legacy_code', [40011027, 40011028, 40034101, 40054004, 40054013, 50000000, 11244])
async def test_code_alone_never_triggers_business_actions(sender, logs, legacy_code):
    sender.bind_instance(log_service=logs)
    sender._token_mgr.api_version = 'old'
    await logs.db_execute("INSERT INTO members (user_id) VALUES ('u')")
    await logs.db_execute("INSERT INTO users (user_id) VALUES ('u')")
    await logs.db_execute("INSERT INTO groups_users (group_id) VALUES ('g')")
    sender._client.request.return_value = response(400, code=legacy_code)
    assert not (await sender.send_to_user('u', '单聊'))[0]
    assert not (await sender.send_to_group('g', '群聊'))[0]
    assert sender._client.request.await_count == 2
    sender._token_mgr.refresh_token.assert_not_awaited()
    assert await logs.db_fetch_value('SELECT user_id FROM members') == 'u'
    assert await logs.db_fetch_value('SELECT user_id FROM users') == 'u'
    assert (await sender.get_group_record('g'))['in_group']
    sender._client.request.return_value = response(id='ok', code=legacy_code)
    assert (await sender.send_to_user('u', '单聊'))[0]
    assert (await sender.send_to_group('g', '群聊'))[0]


async def test_group_cleanup_only_follows_err_code(sender, logs):
    sender.bind_instance(log_service=logs)
    await logs.db_execute("INSERT INTO groups_users (group_id) VALUES ('g')")
    await logs.group_member_set('g', 'user', '')
    sender._client.request.side_effect = [
        response(400, code=40011028, err_code=40034101),
        response(400, code=40034101, err_code='40011028'),
    ]
    assert await sender.get_group_info('g') is None
    assert not (await sender.get_group_record('g'))['in_group']
    assert await logs.group_member_count('g') == 1
    assert await sender.get_group_info('g') is None
    assert await sender.get_group_record('g') is None
    assert await logs.group_member_count('g') == 0


async def test_raw_requests_share_one_cleanup_with_wrappers(sender, logs):
    sender.bind_instance(log_service=logs)
    await logs.db_execute("INSERT INTO users (user_id) VALUES ('u+1')")
    await logs.db_execute("INSERT INTO members (user_id) VALUES ('u+1')")
    logs.friend_row_delete = AsyncMock(wraps=logs.friend_row_delete)
    sender._client.request.return_value = response(err_code='40011028')
    assert not (await sender.get_json('/v2/users/u%2B1/info?extra=1'))[0]
    assert await logs.db_fetch_value('SELECT COUNT(*) FROM users') == 0
    sender._client.request.return_value = response(id='next')
    assert (await sender.send_to_user('u+1', '再次发送'))[0]
    assert sender._client.request.await_count == 2
    logs.friend_row_delete.assert_awaited_once_with('u+1', delete_user=True)

    sender._client.request.return_value = response(err_code='40011028')
    await logs.group_member_set('g', 'm+1', '')
    await logs.group_member_set('g', 'keep', '')
    await sender.get_group_record('g')
    logs.group_member_remove = AsyncMock(wraps=logs.group_member_remove)
    assert not (await sender.get_json('/v2/groups/g/members/m%2B1'))[0]
    logs.group_member_remove.assert_awaited_once_with('g', 'm+1')
    assert len((await sender.get_group_record('g'))['users']) == 1
    logs.group_row_delete = AsyncMock(wraps=logs.group_row_delete)
    assert await sender.get_group_info('g') is None
    logs.group_row_delete.assert_awaited_once_with('g')


@pytest.mark.parametrize(('method', 'path', 'options', 'target'), [
    ('DELETE', '/v2/groups/g/messages/m', {}, 'group'),
    ('DELETE', '/v2/users/u/messages/m', {}, 'user'),
    ('PATCH', '/v2/users/u/new-endpoint', {}, 'user'),
    ('POST', '/v2/groups/g/approval_join_request/m', {}, 'member'),
    ('POST', '/v2/groups/g/restrict_chat_setting', {'json': {'members': [{'member_openid': 'm'}]}}, 'member'),
    ('POST', '/v2/groups/g/member_blacklist', {'json': {'member_openids': ['m']}}, 'member'),
    ('GET', '/v2/groups/g/unrecognized', {}, 'group'),
    ('GET', '/v2/users/u', {}, 'user'),
    ('GET', '/v2/other?user_id=u', {}, 'user'),
    ('GET', '/v2/other', {'params': {'group_openid': 'g'}}, 'group'),
    ('PATCH', '/v2/other', {'content': b'{"user_openid": "u"}'}, 'user'),
    ('POST', '/v2/other', {'data': 'group_id=g'}, 'group'),
    ('PUT', '/v2/panels/p/target', {'json': {'user_openids': ['u']}}, 'user'),
    ('GET', 'https://api.bot.qq.com/v2/groups/g/other', {}, 'group'),
    ('POST', '/v2/groups/g/batch_remove_members', {'json': {'member_openids': ['m', 'other']}}, None),
    ('POST', '/v2/groups/g/batch_remove_members', {'json': {'member_openids': []}}, None),
    ('POST', '/v2/groups/g/restrict_chat_setting', {'json': {'members': [{'op': 'del'}]}}, None),
    ('POST', '/v2/groups/g/restrict_chat_setting', {'json': {'members': [{'member_openid': 'm'}, {}]}}, None),
    ('GET', '/v2/groups/g/info?group_id=other', {}, None),
    ('GET', '/v2/panels/g', {}, None),
    ('GET', '/v2/other?user_openid=u&user_openid=other', {}, None),
    ('GET', 'https://other.invalid/v2/groups/g/info', {}, None),
])
async def test_missing_resource_applies_to_any_request_with_one_target(sender, logs, method, path, options, target):
    sender.bind_instance(log_service=logs)
    await logs.db_execute("INSERT INTO members (user_id) VALUES ('u')")
    await logs.group_member_set('g', 'm', '')
    sender._client.request.return_value = response(404, err_code=40011028)
    ok, data = await sender._request(method, path, **options)
    assert not ok and data['err_code'] == 40011028
    assert await logs.db_fetch_value('SELECT COUNT(*) FROM members') == int(target != 'user')
    assert bool(await sender.get_group_record('g')) == (target != 'group')
    assert await logs.group_member_count('g') == int(target not in ('group', 'member'))


@pytest.mark.parametrize('code', [40054004, 40054013, 40011036])
async def test_user_errors_on_unrelated_api_paths(sender, logs, code):
    sender.bind_instance(log_service=logs)
    await logs.db_execute("INSERT INTO members (user_id) VALUES ('u')")
    await logs.db_execute("INSERT INTO users (user_id) VALUES ('u')")
    await logs.remember_c2c_openid('union', 'u')
    sender._client.request.return_value = response(403, err_code=code)
    assert not (await sender.put('/v2/new/endpoint', json={'user_openid': 'u'}))[0]
    assert await logs.db_fetch_value('SELECT COUNT(*) FROM members') == int(code == 40011036)
    assert await logs.db_fetch_value('SELECT user_id FROM users') == 'u'
    assert await logs.resolve_c2c_openid('union') == ('u' if code == 40011036 else None)


async def test_bot_client_resource_and_sender_dispatch_once_per_request(logs, monkeypatch):
    manager = TokenManager('bot', 'test', api_base='https://proxy.invalid/bot')
    sender = MessageSender(manager)
    sender.bind_instance(log_service=logs)
    monkeypatch.setattr(TokenManager, 'get_token', AsyncMock(return_value='test'))
    direct_errors = Mock()
    monkeypatch.setattr('core.network.access.report_api_error', direct_errors)
    monkeypatch.setattr('core.network.api_errors.report_api_error', Mock())
    monkeypatch.setattr(_http, 'report_api_error', Mock())
    request = AsyncMock(return_value=response(403, err_code=40034101))
    monkeypatch.setattr(AsyncHttpClient, '_request_response', request)
    logs.db_execute = AsyncMock(wraps=logs.db_execute)
    try:
        client = await manager.get_client()
        await client.request('PATCH', 'https://proxy.invalid/bot/v2/groups/a/anything')
        await client.get('/v2/query', params={'group_id': 'b'})
        await manager.get_api_resource('/v2/groups/c/detail', required='name')
        await sender.get_group_info('d')
        await sender.refresh_group_info('e')
        await client.get('https://other.invalid/v2/groups/f/anything')
        assert request.await_count == 7
        assert direct_errors.call_count == 2
        assert logs.db_execute.await_count == 5
        for gid in 'abcde':
            assert not (await sender.get_group_record(gid))['in_group']
        assert await sender.get_group_record('f') is None
    finally:
        await manager.close()


@pytest.mark.parametrize('codes', [(40034101, 40011028), (40011028, 40034101), (40011028, 40011028)])
async def test_parallel_refresh_applies_only_strongest_action_once(sender, logs, codes):
    sender.bind_instance(log_service=logs)
    await logs.group_member_set('g', 'm', '')
    logs.group_row_delete = AsyncMock(wraps=logs.group_row_delete)
    logs.db_execute = AsyncMock(wraps=logs.db_execute)
    sender._client.request.side_effect = [response(err_code=n) for n in codes]
    result = await sender.refresh_group_info('g')
    assert result['removed'] and not result['left_group']
    logs.group_row_delete.assert_awaited_once_with('g')
    logs.db_execute.assert_not_awaited()
    assert not await sender.get_group_record('g')
    assert all('_defer_cleanup' not in call.kwargs for call in sender._client.request.await_args_list)


async def test_group_membership_error_on_moderation_marks_left(sender, logs):
    sender.bind_instance(log_service=logs)
    await logs.group_member_set('g', 'm', '')
    sender._client.request.return_value = response(403, err_code=40034101)
    assert not (await sender.batch_remove_group_members('g', ['m']))[0]
    assert not (await sender.get_group_record('g'))['in_group']
    assert await logs.group_member_count('g') == 1


async def test_failed_cleanup_preserves_original_response(sender, logs, monkeypatch):
    sender.bind_instance(log_service=logs)
    logs.friend_row_delete = AsyncMock(side_effect=RuntimeError('database error'))
    monkeypatch.setattr(_http.log, 'exception', Mock())
    failure = {'err_code': 40054004, 'trace_id': 'test'}
    sender._client.request.return_value = response(403, **failure)
    assert await sender.get_user_info('u', return_error=True) == (None, failure)
    logs.friend_row_delete.assert_awaited_once()
    _http.log.exception.assert_called_once()


async def test_private_rejection_invalidates_mapping_without_blocking(sender, logs):
    sender.bind_instance(log_service=logs)
    await logs.db_execute("INSERT INTO users (user_id) VALUES ('user')")
    await logs.remember_c2c_openid('union', 'user')
    await logs.db_execute("INSERT INTO members (user_id) VALUES ('user'), ('union'), ('other')")
    sender._client.request.side_effect = [response(err_code=40054013), response(id='next'), response(id='reply'), response(id='ok')]
    assert not (await sender.send_to_user('user', '主动'))[0]
    assert await logs.db_fetch_all('SELECT user_id FROM members') == [{'user_id': 'other'}]
    assert await logs.db_fetch_value('SELECT user_id FROM users') == 'user'
    assert await logs.resolve_c2c_openid('union') is None
    logs._c2c_openids.discard('union')
    assert await logs.resolve_c2c_openid('union') is None
    assert (await sender.send_to_user('user', '再次主动发送'))[1]['id'] == 'next'
    assert (await event(sender).reply('被动'))['id'] == 'reply'
    handler = EventHandlerMixin()
    handler._log_lifecycle = Mock()
    reject = event(sender, 'C2C_MSG_REJECT', openid='user')
    await handler._handle_private_msg_setting(SimpleNamespace(sender=sender, log_service=logs), reject)
    assert not await logs.can_push_to_friend('user')
    assert await logs.db_fetch_value("SELECT allow_proactive_msg FROM members WHERE user_id='user'") == 0
    assert (await sender.send_to_user('user', '开关关闭后的请求'))[0]
    assert sender._client.request.await_count == 4


@pytest.mark.parametrize('first', ['C2C_MSG_RECEIVE', 'C2C_MSG_REJECT'])
async def test_private_push_events_keep_one_friend_and_mapping(sender, logs, first):
    handler = EventHandlerMixin()
    handler._log_lifecycle = Mock()
    bot = SimpleNamespace(sender=sender, log_service=logs)
    await logs.remember_c2c_openid('union', 'user')
    await logs.db_execute("INSERT INTO members (user_id) VALUES ('union'), ('other')")
    assert not await logs.can_push_to_friend('missing')
    for name in (first, 'C2C_MSG_REJECT', 'C2C_MSG_RECEIVE'):
        change = event(sender, name, openid='user')
        change.user_id = 'union'
        await handler._LIFECYCLE_HANDLERS[name](handler, bot, change)
        enabled = name == 'C2C_MSG_RECEIVE'
        assert await logs.can_push_to_friend('user') is enabled
        assert await logs.can_push_to_friend('union') is enabled
        assert await logs.resolve_c2c_openid('union') == 'user'
        assert await logs.db_fetch_all('SELECT user_id, allow_proactive_msg FROM members ORDER BY user_id') == [
            {'user_id': 'other', 'allow_proactive_msg': 1},
            {'user_id': 'user', 'allow_proactive_msg': int(enabled)},
        ]


async def test_private_push_storage_error_still_logs_event(sender, logs, monkeypatch):
    handler = EventHandlerMixin()
    handler._log_lifecycle = Mock()
    bot = SimpleNamespace(log_service=logs)
    report = Mock()
    monkeypatch.setattr('core.bot.event.report_error', report)
    logs.set_private_push = AsyncMock(side_effect=RuntimeError('database error'))
    change = event(sender, 'C2C_MSG_REJECT', openid='user')
    await handler._handle_private_msg_setting(bot, change)
    logs.set_private_push.assert_awaited_once_with('user', False)
    report.assert_called_once()
    handler._log_lifecycle.assert_called_once_with(bot, 'c2c_msg_reject', {'user_id': 'user'}, raw_event=change.raw)


@pytest.mark.parametrize('from_history', [False, True])
async def test_late_mapping_cannot_reenable_push_via_legacy_alias(logs, monkeypatch, from_history):
    await logs.db_execute("INSERT INTO members (user_id) VALUES ('union'), ('other')")
    await logs.set_private_push('user', False)
    if from_history:
        monkeypatch.setattr(logs, '_find_logged_c2c_openid', Mock(return_value='user'))
    else:
        await logs.remember_c2c_openid('union', 'user')
    assert await logs.resolve_c2c_openid('union') == 'user'
    assert not await logs.can_push_to_friend('union')
    assert await logs.db_fetch_all('SELECT user_id FROM members WHERE allow_proactive_msg=1') == [{'user_id': 'other'}]
    assert await logs.db_fetch_value("SELECT allow_proactive_msg FROM members WHERE user_id='user'") == 0


async def test_friend_cleanup_does_not_restore_stale_address(sender, logs, monkeypatch):
    sender.bind_instance(log_service=logs)
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default=None: True if key == 'identity.use_union_id_for_group' else default)
    await logs.db_execute('INSERT INTO members (user_id) VALUES (?)', ('user',))
    await logs.db_execute("INSERT INTO users (user_id) VALUES ('user')")
    await logs.remember_c2c_openid('union', 'user')
    sender._client.request.return_value = response(err_code=40054004)
    assert not (await sender.send_to_user('union', '消息'))[0]
    assert sender._client.request.await_args.args[1] == '/v2/users/user/messages'
    assert await logs.db_fetch_value('SELECT COUNT(*) FROM members') == 0
    assert await logs.db_fetch_value('SELECT user_id FROM users') == 'user'
    logs._c2c_openids.discard('union')
    monkeypatch.setattr(logs, '_find_logged_c2c_openid', Mock(return_value='user'))
    sender._client.request.return_value = response(id='next')
    assert (await sender.send_to_user('union', '原始输入'))[0]
    assert sender._client.request.await_args.args[1] == '/v2/users/union/messages'
    logs._find_logged_c2c_openid.assert_not_called()
    assert sender._client.request.await_count == 2
    await logs.remember_c2c_openid('union', 'new')
    assert await logs.resolve_c2c_openid('union') == 'new'


@pytest.mark.parametrize('lookup', [False, True])
async def test_missing_user_removes_profile_and_friend_only_for_target(sender, logs, lookup):
    sender.bind_instance(log_service=logs)
    logs._batch_size = 1
    await logs.remember_c2c_openid('union', 'user')
    for uid in ('other', 'union', 'user'):
        assert logs.db_queue('INSERT INTO users (user_id) VALUES (?)', (uid,))
        await logs.db_execute('INSERT INTO members (user_id) VALUES (?)', (uid,))
    sender._client.request.return_value = response(err_code='40011028')
    if lookup:
        assert await sender.get_user_info('user') is None
    else:
        assert not (await sender.send_to_user('user', '消息'))[0]
    await logs._flush_all()
    assert await logs.db_fetch_all('SELECT user_id FROM users') == [{'user_id': 'other'}]
    assert await logs.db_fetch_all('SELECT user_id FROM members') == [{'user_id': 'other'}]
    assert await logs.resolve_c2c_openid('union') is None
    sender._client.request.return_value = response(id='next')
    assert (await sender.send_to_user('user', '再次发送'))[0]
    assert sender._client.request.await_count == 2


async def test_invalid_query_does_not_change_relationships(sender, logs):
    sender.bind_instance(log_service=logs)
    await logs.remember_c2c_openid('union', 'user')
    await logs.db_execute("INSERT INTO users (user_id) VALUES ('user')")
    await logs.db_execute("INSERT INTO members (user_id) VALUES ('user')")
    await logs.group_member_set('g', 'user', '')
    sender._client.request.side_effect = [response(err_code=40011036)] * 3 + [response(id='ok')]
    assert await sender.get_user_info('user') is None
    assert await sender.get_group_member('g', 'user') is None
    assert not (await sender.send_to_user('user', '消息'))[0]
    assert (await sender.send_to_user('user', '新消息'))[0]
    assert await logs.db_fetch_value('SELECT user_id FROM users') == 'user'
    assert await logs.db_fetch_value('SELECT user_id FROM members') == 'user'
    assert await logs.resolve_c2c_openid('union') == 'user'
    assert await logs.group_member_count('g') == 1


async def test_group_cleanup_and_push_state_never_block_next_request(sender, logs):
    sender.bind_instance(log_service=logs)
    await logs.db_execute("INSERT INTO groups_users (group_id, allow_proactive_msg) VALUES ('g', 1)")
    await logs.group_member_set('g', 'user', '')
    sender._client.request.side_effect = [response(err_code=40034105), response(id='next'), response(err_code=40034101), response(id='reply')]
    assert not (await sender.send_to_group('g', '主动'))[0]
    assert not (await sender.get_group_record('g'))['allow_proactive_msg']
    assert (await sender.send_to_group('g', '再次主动发送'))[1]['id'] == 'next'
    assert not (await sender.send_to_group('g', '被动', msg_id='m'))[0]
    record = await sender.get_group_record('g')
    assert not record['in_group'] and not record['allow_proactive_msg']
    assert await logs.group_member_count('g') == 1
    assert (await sender.send_to_group('g', '再次回复', msg_id='m'))[1]['id'] == 'reply'
    assert sender._client.request.await_count == 4


async def test_no_nested_upload_retries(sender, monkeypatch):
    monkeypatch.setattr(media, 'CHUNK_THRESHOLD', 1)
    sender._client.request.return_value = response(err_code=40093004)
    source = event(sender)
    assert await media.upload_media_bytes(sender, b'image', 1, '/v2/users/user/files', event=source) is None
    assert source.error['err_code'] == 40093004
    sender._client.request.assert_awaited_once()


async def test_token_endpoint_does_not_retry_invalid_configuration(monkeypatch):
    monkeypatch.setattr('core.network.api_errors.report_api_error', Mock())
    manager = TokenManager('bot', 'test')
    manager._client = SimpleNamespace(is_closed=False, post=AsyncMock(return_value=response(400, err_code=40011020)))
    with pytest.raises(RuntimeError, match='40011020'):
        await manager.get_token()
    manager._client.post.assert_awaited_once()


async def test_invalid_credentials_stop_background_refresh(monkeypatch):
    monkeypatch.setattr('core.network.api_errors.report_api_error', Mock())
    sleep = AsyncMock(side_effect=[None, AssertionError('不应继续自动刷新')])
    monkeypatch.setattr('core.network.access.asyncio.sleep', sleep)
    manager = TokenManager('bot', 'test')
    manager._client = SimpleNamespace(is_closed=False, post=AsyncMock(return_value=response(err_code=40011020)))
    await manager._auto_refresh_loop()
    manager._client.post.assert_awaited_once()


async def test_profile_refreshes_expired_token_and_retries_server_error(monkeypatch):
    monkeypatch.setattr('core.network.api_errors.report_api_error', Mock())
    monkeypatch.setattr('core.network.api_errors.qq_retry_delay', lambda attempt: 0)
    manager = TokenManager('bot', 'test')
    manager._client = SimpleNamespace(
        is_closed=False,
        post=AsyncMock(side_effect=[response(access_token='first'), response(access_token='second')]),
        get=AsyncMock(side_effect=[response(err_code=40011027), response(503, err_code=50000000), response(username='Bot')]),
    )
    assert await manager.get_bot_profile() == {'username': 'Bot'}
    assert [c.kwargs['headers']['Authorization'] for c in manager._client.get.await_args_list] == ['QQBot first', 'QQBot second', 'QQBot second']


async def test_invalid_member_does_not_remove_group(sender, logs):
    sender.bind_instance(log_service=logs)
    await logs.db_execute("INSERT INTO groups_users (group_id) VALUES ('g')")
    for uid in ('absent', 'present'):
        await logs.group_member_set('g', uid, '')
    sender._client.request.return_value = response(err_code=40011028)
    assert await sender.get_group_member('g', 'absent') is None
    assert [row['user_id'] for row in await logs.group_member_rows('g')] == ['present']
    assert await sender.get_group_record('g')
    assert await sender.get_group_bot_state('g', return_error=True) == (None, {'err_code': 40011028})
    assert not await sender.get_group_record('g')
    assert await logs.group_member_count('g') == 0


async def test_group_refresh_marks_left_after_successful_half(sender, logs):
    sender.bind_instance(log_service=logs)
    await logs.db_execute("INSERT INTO groups_users (group_id, group_name) VALUES ('g', '保留群名')")
    await logs.group_member_set('g', 'user', '')
    sender._client.request.side_effect = [response(err_code=40034101), response(member_role='admin', allow_proactive_msg=True), response(id='ok')]
    result = await sender.refresh_group_info('g')
    assert result['left_group'] and not result['removed']
    assert result['errors']['group_info']['response']['err_code'] == 40034101
    record = await sender.get_group_record('g')
    assert record['group_name'] == '保留群名'
    assert not record['in_group'] and not record['is_admin'] and not record['allow_proactive_msg']
    assert await logs.group_member_count('g') == 1
    assert (await sender.send_to_group('g', '主动'))[0]
    assert sender._client.request.await_count == 3


@pytest.mark.parametrize(('kind', 'code'), [
    ('user', 40034145), ('group', 40034146), ('user', 40054004), ('user', 40054013),
    ('group', 40034105), ('group', 40034101), ('group', 40011026), ('group', 40054003),
    ('group', 40011028), ('user', 40011028),
])
async def test_previous_error_does_not_block_new_sends(sender, kind, code):
    sender._client.request.side_effect = [response(err_code=code), response(id='next'), response(id='reply'), response(id='other')]
    send = sender.send_to_user if kind == 'user' else sender.send_to_group
    assert not (await send('a', '主动'))[0]
    assert (await send('a', '新请求'))[1]['id'] == 'next'
    assert (await send('a', '回复', msg_id='message'))[0]
    assert (await send('b', '主动'))[0]
    assert sender._client.request.await_count == 4


async def test_failed_part_confirmation_stops_before_merge(sender, monkeypatch):
    monkeypatch.setattr(media, 'CHUNK_THRESHOLD', 1)
    sender._client.request.side_effect = [
        response(upload_id='task', block_size=10, parts=[{'index': 1, 'presigned_url': 'https://example.test/upload'}]),
        response(err_code=40093004),
    ]
    sender._client.put = AsyncMock(return_value=response())
    source = event(sender)
    assert await media.upload_media_bytes(sender, b'image', 1, '/v2/users/user/files', event=source) is None
    assert source.error['err_code'] == 40093004
    assert [call.args[1].split('/')[-1] for call in sender._client.request.await_args_list] == ['upload_prepare', 'upload_part_finish']


async def test_stream_generation_failure_closes_without_suggestions(sender):
    generate = AsyncMock(side_effect=ValueError('生成失败'))
    with pytest.raises(ValueError, match='生成失败'):
        await event(sender).reply_stream('正文', suggest_prompt=generate)
    assert [p['input_state'] for p in payloads(sender)] == [1, 11, 20]
    assert all('suggest_prompt' not in p for p in payloads(sender))


async def test_known_private_address_does_not_scan_message_history(logs, monkeypatch):
    await logs.remember_c2c_openid('union', 'native')
    history = Mock(return_value=None)
    monkeypatch.setattr(logs, '_find_logged_c2c_openid', history)
    assert await logs.resolve_c2c_openid('native') == 'native'
    history.assert_not_called()
    assert await logs.resolve_c2c_openid('unknown') == 'unknown'
    history.assert_called_once_with('unknown')


async def test_server_failure_cannot_duplicate_panel_creation(sender, monkeypatch):
    monkeypatch.setattr('core.network.api_errors.qq_retry_delay', lambda attempt: 0)
    sender._client.request.return_value = response(503, err_code=50000000)
    ok, failure = await sender.create_panel('group', {'items': []})
    assert not ok and failure['err_code'] == 50000000
    sender._client.request.assert_awaited_once()


async def test_transient_token_gateway_response_does_not_stop_renewal(monkeypatch):
    monkeypatch.setattr('core.network.api_errors.report_api_error', Mock())
    monkeypatch.setattr('core.network.access.qq_retry_delay', lambda attempt: 0)
    manager = TokenManager('bot', 'test')
    post = AsyncMock(side_effect=[HttpResponse(502, b'gateway', {}), response(503), response(access_token='renewed')])
    manager._client = SimpleNamespace(is_closed=False, post=post)
    assert await manager.get_token() == 'renewed'
    assert post.await_count == 3


@pytest.mark.parametrize('failure', [
    response(429, message='busy'), HttpResponse(403, b'denied', {}), response(err_code=False), response(err_code=40054004),
])
async def test_url_upload_falls_back_once_without_filtering_errors(sender, failure, monkeypatch):
    download = AsyncMock(return_value=b'image')
    monkeypatch.setattr(MessageSender, 'download_media', download)
    sender._client.request.side_effect = [failure, response(file_info='uploaded'), response(id='sent')]
    url = 'https://example.invalid/a'
    assert (await sender.reply_image(event(sender), url))['id'] == 'sent'
    download.assert_awaited_once_with(url, silent=False)
    direct, local, sent = payloads(sender)
    assert direct['url'] == url and 'file_data' in local
    assert not direct['srv_send_msg'] and not local['srv_send_msg']
    assert sent['media'] == {'file_info': 'uploaded'}


@pytest.mark.parametrize('code', [11293, 40054002, 40054003, 40054004, 40034145, 40011036, 50000001, 0])
async def test_c2c_failure_hook_always_runs_and_template_depends_on_code(sender, code, monkeypatch):
    hooks = SimpleNamespace(has=lambda name: name == 'send_failed', pipeline=AsyncMock(return_value={}))
    monkeypatch.setattr(_sender_log, '_get_hooks', lambda: hooks)
    monkeypatch.setattr(_sender_log.tpl, 'get_raw', lambda *args: '提示')
    monkeypatch.setattr(_sender_log.tpl, 'render_error', lambda **kwargs: ('提示', None))
    failure = {'err_code': code, 'message': '失败'}
    post = AsyncMock(return_value=(False, failure))
    monkeypatch.setattr(MessageSender, 'post_json', post)
    result = await sender._send_with_error_handling('/v2/users/user/messages', {'content': '回复'}, event(sender))
    assert result == (False, failure)
    hooks.pipeline.assert_awaited_once()
    name, args = hooks.pipeline.await_args.args
    assert name == 'send_failed' and args['data'] == failure and args['code'] == code
    if code in (40054004, 40034145):  # 单聊无好友关系或日限额耗尽
        post.assert_awaited_once()
    else:
        assert post.await_count == 2
        assert post.await_args.args[1]['markdown']['content'] == '提示'


async def test_download_error_body_is_not_uploaded(sender, monkeypatch):
    monkeypatch.setattr('core.message._media_send.report_http_error', Mock())
    sender._client.request.return_value = response(err_code=40093007)
    sender._client.get = AsyncMock(return_value=HttpResponse(404, b'not an image', {}))
    assert await sender.reply_image(event(sender), 'https://example.invalid/a') is None
    sender._client.get.assert_awaited_once()
    sender._client.request.assert_awaited_once()


@pytest.mark.parametrize('mode', ['append', 'replace'])
async def test_stream_replacement_can_discard_all_buffered_deltas(sender, mode):
    chunks = ['A', 'B', 'C', {'type': 'replace', 'text': 'A'}, 'D', 'E']
    await sender.send_stream_to_user('u', chunks, input_mode=mode, min_interval=999, suggest_prompt='next')
    expected = ['A', 'DE', ''] if mode == 'append' else ['A', 'ADE', 'ADE']
    assert [p['content_raw'] for p in payloads(sender)] == expected


@pytest.mark.parametrize('size', [123, 10_002_432, 10_002_433])
def test_buffered_upload_hashes_match_the_file_protocol(tmp_path, size):
    data = b'x' * size
    path = tmp_path / 'media'
    path.write_bytes(data)
    assert media.compute_bytes_hashes(data) == media.compute_file_hashes(path, size)
    assert media.prepare_upload_chunk(data, 1, 100) == media.prepare_upload_chunk(path, 1, 100)


async def test_buffered_upload_sends_only_the_requested_chunks(sender, monkeypatch):
    monkeypatch.setattr(media, 'CHUNK_THRESHOLD', 1)
    monkeypatch.setattr(media.tempfile, 'TemporaryDirectory', Mock(side_effect=AssertionError('内存上传不应写临时文件')))
    sender._client.put = AsyncMock(return_value=response())
    parts = [{'index': i, 'presigned_url': f'https://example.test/{i}'} for i in (1, 2)]
    sender._client.request.side_effect = [
        response(upload_id='task', block_size=3, parts=parts), response(), response(), response(file_info='ok'),
    ]
    assert await media.upload_media_bytes(sender, b'abcde', 1, '/v2/users/user/files') == 'ok'
    assert [call.kwargs['content'] for call in sender._client.put.await_args_list] == [b'abc', b'de']
    assert [p['block_size'] for p in payloads(sender)[1:3]] == [3, 2]


@pytest.mark.parametrize('transport', ['webhook', 'websocket'])
async def test_member_add_replies_to_group_with_outer_event_id(sender, transport):
    payload = {
        't': 'GROUP_MEMBER_ADD', 'id': 'outer',
        'd': {'group_openid': 'g', 'member_openid': 'member', 'id': 'inner'},
    }
    source = Event.from_webhook({'X-Bot-Appid': 'bot'}, payload) if transport == 'webhook' else Event.from_websocket('bot', payload)
    source._sender = sender
    assert source.needs_event_id and not source.needs_msg_id
    result = await source.reply('欢迎', buttons=[[{'text': '确认'}]], skip_suffix=True)
    assert result == {'id': 'sent'}
    assert sender._client.request.await_args.args[1] == '/v2/groups/g/messages'
    body, = payloads(sender)
    assert body['event_id'] == 'outer' and 'msg_id' not in body
    assert body['markdown']['content'] == '欢迎' and body['keyboard']


async def test_member_add_image_uses_same_group_and_event(sender):
    source = event(sender, 'GROUP_MEMBER_ADD', group_openid='g', member_openid='member')
    sender._client.request.side_effect = [response(file_info='image'), response(id='sent')]
    assert await source.reply_image('https://example.invalid/welcome.png') == {'id': 'sent'}
    upload, send = sender._client.request.await_args_list
    assert upload.args[1] == '/v2/groups/g/files'
    assert send.args[1] == '/v2/groups/g/messages'
    body = send.kwargs['json']
    assert body['media'] == {'file_info': 'image'}
    assert body['event_id'] == 'outer' and 'msg_id' not in body


@pytest.mark.parametrize(('kind', 'group_id', 'event_id'), [
    ('GROUP_MEMBER_ADD', 'g', ''), ('GROUP_MEMBER_ADD', '', 'outer'), ('GROUP_MEMBER_REMOVE', 'g', 'outer'),
])
async def test_non_replyable_event_does_not_send_or_upload(sender, kind, group_id, event_id):
    source = Event.from_websocket('bot', {
        't': kind, 'id': event_id,
        'd': {'group_openid': group_id, 'member_openid': 'member', 'id': 'inner'},
    })
    source._sender = sender
    assert not source.reply_endpoint
    assert await source.reply('欢迎') is None
    assert await source.reply_image(b'image') is None
    assert await source.reply_file('https://example.invalid/document') is None
    sender._client.request.assert_not_awaited()


async def test_invalid_group_payload_does_not_overwrite_profile(sender, logs):
    sender.bind_instance(log_service=logs)
    await logs.db_execute("INSERT INTO groups_users(group_id, group_name) VALUES ('g', '历史群名')")
    sender._client.request.return_value = HttpResponse(200, b'[]', {})
    assert await sender.get_group_info('g') is None
    assert await logs.db_fetch_value("SELECT group_name FROM groups_users WHERE group_id='g'") == '历史群名'
