"""QQ 消息、事件及 OpenAPI 失败路径。只使用模拟响应和临时 SQLite 库。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.base.config import cfg
from core.bot.event import EventHandlerMixin
from core.message import _http, _sender_log, media
from core.message.event import LIFECYCLE_TYPES, Event
from core.message.sender import MessageSender
from core.network.access import TokenManager
from core.network.http_compat import HttpResponse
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
    assert not event(sender, 'GROUP_MEMBER_ADD', **data).needs_event_id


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


async def test_private_rejection_and_reopening(sender):
    sender._client.request.side_effect = [response(err_code=40054013), response(id='reply'), response(id='ok')]
    assert not (await sender.send_to_user('user', '主动'))[0]
    assert not (await sender.send_to_user('user', '被拒收'))[0]
    assert (await event(sender).reply('被动'))['id'] == 'reply'
    handler = EventHandlerMixin()
    handler._log_lifecycle = Mock()
    receive = event(sender, 'C2C_MSG_RECEIVE', openid='user')
    await handler._handle_private_msg_setting(SimpleNamespace(sender=sender), receive)
    assert (await sender.send_to_user('user', '恢复'))[0]
    assert sender._client.request.await_count == 3


async def test_friend_cleanup_does_not_restore_stale_address(sender, logs, monkeypatch):
    sender.bind_instance(log_service=logs)
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default=None: True if key == 'identity.use_union_id_for_group' else default)
    await logs.db_execute('INSERT INTO members (user_id) VALUES (?)', ('user',))
    await logs.remember_c2c_openid('union', 'user')
    sender._client.request.return_value = response(err_code=40054004)
    assert not (await sender.send_to_user('union', '消息'))[0]
    assert sender._client.request.await_args.args[1] == '/v2/users/user/messages'
    assert await logs.db_fetch_value('SELECT COUNT(*) FROM members') == 0
    logs._c2c_openids.discard('union')
    monkeypatch.setattr(logs, '_find_logged_c2c_openid', Mock(return_value='user'))
    assert not (await sender.send_to_user('union', '旧地址'))[0]
    logs._find_logged_c2c_openid.assert_not_called()
    sender._client.request.assert_awaited_once()
    await logs.remember_c2c_openid('union', 'new')
    assert await logs.resolve_c2c_openid('union') == 'new'


async def test_group_cleanup_and_push_limits(sender, logs):
    sender.bind_instance(log_service=logs)
    await logs.db_execute("INSERT INTO groups_users (group_id, allow_proactive_msg) VALUES ('g', 1)")
    await logs.group_member_set('g', 'user', '')
    sender._client.request.side_effect = [response(err_code=40034105), response(err_code=40034101)]
    assert not (await sender.send_to_group('g', '主动'))[0]
    assert not (await sender.get_group_record('g'))['allow_proactive_msg']
    assert not (await sender.send_to_group('g', '主动'))[0]
    assert not (await sender.send_to_group('g', '被动', msg_id='m'))[0]
    assert not await sender.get_group_record('g')
    assert await logs.group_member_count('g') == 0
    assert not (await sender.send_to_group('g', '失效', msg_id='m'))[0]
    assert sender._client.request.await_count == 2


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
    sender._client.request.side_effect = [response(err_code=40011036), response(err_code=40011028)]
    assert await sender.get_group_member('g', 'absent') is None
    assert [row['user_id'] for row in await logs.group_member_rows('g')] == ['present']
    assert await sender.get_group_record('g')
    assert await sender.get_group_bot_state('g', return_error=True) == (None, {'err_code': 40011028})
    assert not await sender.get_group_record('g')
    assert await logs.group_member_count('g') == 0


async def test_group_refresh_applies_removal_after_successful_half(sender, logs):
    sender.bind_instance(log_service=logs)
    sender._client.request.side_effect = [response(err_code=40034101), response(member_role='admin', allow_proactive_msg=True)]
    result = await sender.refresh_group_info('g')
    assert result['removed'] and result['errors']['group_info']['response']['err_code'] == 40034101
    assert not await sender.get_group_record('g')
    assert not (await sender.send_to_group('g', '主动'))[0]
    assert sender._client.request.await_count == 2


@pytest.mark.parametrize(('kind', 'code'), [('user', 40034145), ('group', 40034146)])
async def test_daily_limit_still_allows_replies_and_other_targets(sender, kind, code):
    sender._client.request.side_effect = [response(err_code=code), response(id='reply'), response(id='other')]
    send = sender.send_to_user if kind == 'user' else sender.send_to_group
    assert not (await send('a', '主动'))[0]
    assert not (await send('a', '主动'))[0]
    assert (await send('a', '回复', msg_id='message'))[0]
    assert (await send('b', '主动'))[0]
    assert sender._client.request.await_count == 3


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
