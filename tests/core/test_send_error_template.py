"""验证 QQ 发送失败后的错误模板、日志和插件补救。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.base.config import cfg
from core.message import _http
from core.message.event import Event
from core.message.sender import MessageSender
from core.message.template import tpl
from core.module.hook import HookManager


def response(data):
    return SimpleNamespace(status_code=200, content=json.dumps(data).encode())


@pytest.fixture
def sender(monkeypatch):
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default: default)
    monkeypatch.setattr(tpl, '_resolve_template', Mock(return_value='发送失败 {error_code}'))
    monkeypatch.setattr(_http, 'report_api_error', Mock())
    hooks = HookManager()
    monkeypatch.setattr('core.message._sender_log._get_hooks', lambda: hooks)
    client = SimpleNamespace(is_closed=False, request=AsyncMock())
    bot = MessageSender(SimpleNamespace(appid='bot', get_token=AsyncMock(return_value='token')))
    bot._client = client
    return bot, client.request, hooks


async def test_muted_reply_keeps_error_and_hook_without_sending_template(sender):
    bot, request, hooks = sender
    error = {'message': '消息发送失败, 机器人被禁言', 'code': 40054002, 'err_code': 40054002, 'trace_id': 'trace'}
    request.return_value = response(error)
    observe = AsyncMock(side_effect=lambda failure: failure)
    hooks.register('send_failed', observe)
    event = Event.from_websocket('bot', {'t': 'GROUP_AT_MESSAGE_CREATE', 'd': {'group_openid': 'group', 'id': 'msg'}})

    assert await bot.reply(event, '菜单') == error
    request.assert_awaited_once()
    _http.report_api_error.assert_called_once()
    observe.assert_awaited_once()
    assert observe.await_args.args[0]['data'] == error
    assert observe.await_args.args[0]['code'] == 40054002
    tpl._resolve_template.assert_not_called()


@pytest.mark.parametrize(
    'code',
    [
        '40054002', 40054008, 40054003, 40034105, 40034146, 40034005,
        40034026, 40034128, 40054005, 40034120, 304103, 40073003,
    ],
)
async def test_group_send_skips_error_template(sender, code):
    bot, request, _ = sender
    error = {'err_code': code}
    request.return_value = response(error)
    ok, data, _ = await bot.send_to_group('group', '通知')
    assert not ok and data == error
    request.assert_awaited_once()
    tpl._resolve_template.assert_not_called()


@pytest.mark.parametrize('code', [40054004, 40034035, 40034102, 40034145, 40034105, 304103])
async def test_c2c_skips_error_template(sender, code):
    bot, request, _ = sender
    request.return_value = response({'err_code': code})
    await bot.send_to_user('user', '通知')
    request.assert_awaited_once()
    tpl._resolve_template.assert_not_called()


@pytest.mark.parametrize(
    ('kind', 'target', 'code'),
    [
        ('AT_MESSAGE_CREATE', {'channel_id': 'channel'}, 40034115),
        ('MESSAGE_CREATE', {'channel_id': 'channel'}, 40034128),
        ('DIRECT_MESSAGE_CREATE', {'guild_id': 'guild'}, 40034137),
        ('DIRECT_MESSAGE_CREATE', {'guild_id': 'guild'}, 304103),
        ('GROUP_AT_MESSAGE_CREATE', {'group_openid': 'group'}, 40054013),
        ('C2C_MESSAGE_CREATE', {'author': {'user_openid': 'user'}}, 40054002),
    ],
)
async def test_error_template_rules_are_scoped_to_send_endpoint(sender, kind, target, code):
    bot, request, _ = sender
    event = Event.from_websocket('bot', {'t': kind, 'd': {'id': 'msg', **target}})
    error = {'err_code': code}
    request.side_effect = [response(error), response({'id': 'sent'})]
    assert await bot.reply(event, '菜单') == error
    assert request.await_count == 2
    assert request.await_args.args[1] == event.reply_endpoint
    assert request.await_args.kwargs['json']['markdown']['content'] == f'发送失败 {code}'


async def test_expired_token_refreshes_once_without_sending_template(sender):
    bot, request, _ = sender
    bot._token_mgr.refresh_token = AsyncMock()
    request.return_value = response({'err_code': 40011027})
    await bot.send_to_user('user', '通知')
    bot._token_mgr.refresh_token.assert_awaited_once()
    assert request.await_count == 2
    tpl._resolve_template.assert_not_called()


@pytest.mark.parametrize(
    'code',
    [
        40011031, 40011033, 40012004, 40034140, 40054006, 40181001, 40184001, 610013,
        850018, 11244, 40012010, 40023002, 40034114, 40034131, 304031, 304049, 20028,
    ],
)
async def test_ambiguous_or_unrelated_codes_do_not_suppress_template(sender, code):
    bot, request, _ = sender
    request.side_effect = [response({'err_code': code}), response({'id': 'sent'})]
    await bot.send_to_user('user', '通知')
    assert request.await_count == 2
    assert request.await_args.kwargs['json']['markdown']['content'] == f'发送失败 {code}'


async def test_non_message_request_never_sends_template(sender):
    bot, request, _ = sender
    request.return_value = response({'err_code': 40181001})
    assert await bot.get_user_info('user', return_error=True) == (None, {'err_code': 40181001})
    request.assert_awaited_once()
    tpl._resolve_template.assert_not_called()


async def test_rejected_push_still_updates_friend_state(sender):
    bot, request, _ = sender
    logs = SimpleNamespace(friend_row_delete=AsyncMock())
    bot.bind_instance(log_service=logs)
    request.return_value = response({'err_code': 40054013})
    await bot.send_to_user('user', '通知')
    logs.friend_row_delete.assert_awaited_once_with('user', delete_user=False)
    request.assert_awaited_once()


@pytest.mark.parametrize(('retry_group', 'count'), [('group', 2), ('other', 3)])
async def test_muted_fallback_only_suppresses_template_for_same_target(sender, retry_group, count):
    bot, request, hooks = sender

    async def fallback(failure):
        await bot.send_to_group(retry_group, '备用消息')

    hooks.register('send_failed', fallback)
    request.side_effect = [response({'err_code': 40054007}), response({'err_code': 40054002}), response({'id': 'sent'})]
    await bot.send_to_group('group', '原消息')
    assert request.await_count == count
    if retry_group == 'other':
        assert request.await_args.args[1] == '/v2/groups/group/messages'
        assert request.await_args.kwargs['json']['markdown']['content'] == '发送失败 40054007'


@pytest.mark.parametrize('code', [40034011, 40054007, 49999999])
async def test_later_content_or_unknown_error_still_sends_one_template(sender, code):
    bot, request, _ = sender
    # 只按本次 err_code 判断，不沿用上次的禁言状态，也不读旧 code 字段。
    error = {'err_code': code, 'code': 40054002}
    request.side_effect = [response({'err_code': 40054002}), response(error), response({'id': 'sent'})]
    await bot.send_to_group('group', '首次发送')
    request.assert_awaited_once()
    ok, data, _ = await bot.send_to_group('group', '再次发送')
    assert not ok and data == error
    assert request.await_count == 3
    assert request.await_args.kwargs['json']['markdown']['content'] == f'发送失败 {code}'
