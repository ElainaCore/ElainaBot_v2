"""QQ 戳一戳的解析、全量群分发与示例插件。"""

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import web.tools._message.shared as shared
from core.base.config import cfg
from core.bot.event import EventHandlerMixin
from core.message.event import C2C_MESSAGE_CREATE, GROUP_AT_MESSAGE_CREATE, GROUP_MESSAGE_CREATE, MESSAGE_TYPES, Event
from core.plugin import decorators
from core.plugin.context import PluginInfo
from core.plugin.manager import PluginManager
from core.storage.log import LogService
from web.api import _tag_direction

SCENES = (C2C_MESSAGE_CREATE, GROUP_AT_MESSAGE_CREATE, GROUP_MESSAGE_CREATE)


def payload(scene=GROUP_MESSAGE_CREATE):
    direct = scene == C2C_MESSAGE_CREATE
    key = 'user_openid' if direct else 'member_openid'
    user = {'id': 'user', key: 'user', 'username': '小华', 'union_openid': 'union-user'}
    target = {'id': 'bot', key: 'bot', 'username': '机器人'}
    body = {'id': 'msg', 'message_type': 104, 'content': '小华戳了戳你', 'author': user}
    if not direct:
        body['group_openid'] = 'group'
        user['member_nickname'] = '小花'
        target.update(bot=True, is_you=True)
    body['nudge'] = {'from': user.copy(), 'to': target, 'action': '戳一戳'}
    return {'op': 0, 't': scene, 'd': body}


@pytest.mark.parametrize('scene', SCENES)
@pytest.mark.parametrize('transport', ['webhook', 'websocket'])
def test_nudge_event(scene, transport):
    data = payload(scene)
    raw = json.dumps(data)
    event = Event.from_webhook({'X-Bot-Appid': 'app'}, raw) if transport == 'webhook' else Event.from_websocket('app', raw)
    assert event.event_kind == 'nudge' and event.is_nudge and event.is_nudge_self
    assert event.event_type == scene and event.message_type == 104
    assert event.nudge == data['d']['nudge']
    assert event.nudge_from == data['d']['author'] and event.nudge_to['id'] == 'bot'
    assert event.nudge_action == '戳一戳'
    assert event.content == event.raw_content == '小华戳了戳你'
    assert not event.is_at_self and not event.mentions and not event.is_bot
    assert event.raw_user_id == 'user' and event.message_id == 'msg' and event.needs_msg_id
    assert event.reply_endpoint == ('/v2/users/user/messages' if scene == C2C_MESSAGE_CREATE else '/v2/groups/group/messages')


@pytest.mark.parametrize('nudge', [None, [], {}, {'from': 5, 'to': 'bot', 'action': []}])
def test_malformed_nudge(nudge):
    data = payload()
    data['d']['nudge'] = nudge
    event = Event.from_websocket('app', data)
    assert event.is_nudge and not event.is_nudge_self
    assert event.nudge_from == event.nudge_to == {}
    assert event.nudge_action == ''


@pytest.mark.parametrize('scene', ['MESSAGE_CREATE', 'AT_MESSAGE_CREATE', 'DIRECT_MESSAGE_CREATE'])
def test_channel_message_is_not_a_qq_nudge(scene):
    event = Event.from_websocket('app', payload(scene))
    assert event.event_kind == 'message' and not event.is_nudge and not event.is_nudge_self and not event.nudge


@pytest.fixture
def settings(monkeypatch):
    values = {'non_at_message.enabled': False, 'non_at_message.group_whitelist': []}
    monkeypatch.setattr(cfg, 'get_bot_config', lambda appid: {'owner_ids': []})
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default=None: values.get(key, default))
    monkeypatch.setattr(cfg, 'get', lambda section, key, default=None: default)
    return values


@pytest.fixture
def manager(tmp_path, monkeypatch, settings):
    pm = PluginManager(tmp_path / 'plugins')
    plugin = PluginInfo('demo', tmp_path)
    pm._plugins['demo'] = plugin
    monkeypatch.setattr(decorators, '_pending_handlers', plugin.handlers)
    monkeypatch.setattr(decorators, '_pending_interceptors', plugin.interceptors)
    return pm


@pytest.mark.parametrize('scene', SCENES)
async def test_nudge_isolated_from_message_plugins(manager, settings, scene):
    calls = []
    # 旧配置中即使保留了关闭值，也不能阻止三个来源的戳一戳触发插件。
    settings['message.nudge_enabled'] = False
    settings.update({'message.send_default_response': True, 'message.default_response_on_nudge': True})

    @decorators.interceptor()
    async def monitor(event):
        calls.append('monitor')

    @decorators.handler(r'.*', event_types=MESSAGE_TYPES, priority=100, block=True)
    async def catch_all(event, match):
        calls.append('message')

    @decorators.handler(r'.*', fallback=lambda event: calls.append('chat-predicate') or True)
    async def chat(event, match):
        calls.append('chat')

    @decorators.on_nudge(direct_only=True)
    def direct(event):
        calls.append('direct')

    @decorators.on_nudge(group_only=True)
    async def group(event):
        calls.append('group')

    @decorators.on_nudge(event_types=[scene])
    async def respond(event):
        calls.append(event.event_kind)
        await event.reply('已收到')

    manager._rebuild_handler_list()
    sender = SimpleNamespace(reply=AsyncMock())
    event = Event.from_websocket('app', payload(scene))
    log = SimpleNamespace(record_command=Mock(), add_sync=Mock(return_value=True))
    tracker = EventHandlerMixin()
    tracker._push_web_log = Mock()
    tracker._record_message_event(SimpleNamespace(log_service=log, name='bot'), event, 'app')
    assert await manager.dispatch(event, sender, wait_handlers=True)
    assert calls == ['direct' if scene == C2C_MESSAGE_CREATE else 'group', 'nudge']
    sender.reply.assert_awaited_once_with(event, '已收到')
    assert event.raw is None and not event._reply_plugin_name
    log.record_command.assert_not_called()
    assert [h['name'] for h in manager.get_command_list()] == ['catch_all', 'chat']
    info = manager.get_web_plugin_info()['demo']
    assert [h['name'] for h in info['nudge_handlers']] == ['direct', 'group', 'respond']

    # 相同文案的普通消息仍由原来的拦截器和指令处理。
    text = payload(scene)
    text['d']['message_type'] = 0
    text['d']['mentions'] = [{'bot': True, 'is_you': True}]
    calls.clear()
    assert await manager.dispatch(Event.from_websocket('app', text), sender, wait_handlers=True)
    assert calls == ['monitor', 'message']


@pytest.mark.parametrize('scene', SCENES)
async def test_message_content_and_interactions_use_their_own_paths(manager, scene):
    seen = []

    @decorators.interceptor()
    async def intercept(event):
        seen.append('intercept')

    @decorators.handler(r'.*', event_types=MESSAGE_TYPES)
    async def message(event, match):
        seen.append(event.event_kind)

    @decorators.handler(r'.*', event_types=['INTERACTION_CREATE', 'GROUP_MEMBER_ADD'])
    async def observe(event, match):
        seen.append(event.event_kind)

    @decorators.on_nudge(self_only=False)
    async def poke(event):
        seen.append('nudge')

    manager._rebuild_handler_list()
    for kind in (0, 3, 101, 102, 103):
        data = payload(scene)
        data['d'].update(message_type=kind, msg_elements=[{'message_type': 104}], mentions=[{'bot': True, 'is_you': True}])
        event = Event.from_websocket('app', data)
        assert await manager.dispatch(event, None, wait_handlers=True)
    assert seen == ['intercept', 'message'] * 5
    seen.clear()
    for et in ('INTERACTION_CREATE', 'GROUP_MEMBER_ADD'):
        event = Event.from_websocket('app', payload(et))
        assert await manager.dispatch(event, None, wait_handlers=True)
    assert seen == ['interaction', 'notification']


async def test_unhandled_nudge_never_falls_through_to_chat(manager, settings):
    calls = []

    @decorators.interceptor()
    async def intercept(event):
        calls.append('interceptor')
        return True

    @decorators.handler(r'.*', fallback=True, ignore_at_check=True)
    async def chat(event, match):
        calls.append('chat')

    manager._rebuild_handler_list()
    sender = SimpleNamespace(reply=AsyncMock())
    settings['message.send_default_response'] = True
    for enabled in (False, True):
        settings['message.default_response_on_nudge'] = enabled
        assert not await manager.dispatch(Event.from_websocket('app', payload()), sender, wait_handlers=True)
        if not enabled:
            sender.reply.assert_not_awaited()
    assert not calls
    sender.reply.assert_awaited_once()
    assert sender.reply.await_args.kwargs['template_name'] == 'default'


async def test_nudge_legacy_regex_and_exclusive_fallback(manager):
    calls = []

    @decorators.handler(r'^(.*)$', fallback=True)
    async def ai(event, match):
        calls.append('ai')

    @decorators.on_nudge(priority=100, fallback=lambda event: True)
    async def nudge_fallback(event):
        calls.append('fallback')

    @decorators.handler(r'^/小华', nudge_self_only=True, priority=50)
    async def slash(event, match):
        calls.append('slash')

    @decorators.handler(r'^(.*)戳了戳你$', nudge_self_only=True, event_types=[C2C_MESSAGE_CREATE], priority=5, block=True)
    async def legacy(event, match):
        calls.append(match.group(1))

    @decorators.on_nudge(direct_only=True)
    async def blocked(event):
        calls.append('blocked')

    manager._rebuild_handler_list()
    sender = SimpleNamespace(reply=AsyncMock())
    for scene in SCENES:
        event = Event.from_websocket('app', payload(scene))
        event._record_command = Mock()
        assert await manager.dispatch(event, sender, wait_handlers=True)
        event._record_command.assert_not_called()
    assert calls == ['小华', 'fallback', 'fallback']
    sender.reply.assert_not_awaited()


async def test_nudge_respects_bindings_permissions_and_rebuild(manager, monkeypatch):
    calls = []

    @decorators.on_nudge(owner_only=True, block=True)
    async def privileged(event):
        calls.append(event.appid)

    manager._rebuild_handler_list()
    sender = SimpleNamespace(reply=AsyncMock())

    async def dispatch():
        return await manager.dispatch(Event.from_websocket('app', payload()), sender, wait_handlers=True)

    assert await dispatch()
    assert sender.reply.await_args.kwargs['template_name'] == 'owner_only'
    assert not calls
    monkeypatch.setattr(cfg, 'get_bot_config', lambda appid: {'owner_ids': ['user']})
    manager.set_plugin_bots({'demo': ['other']})
    assert not await dispatch()
    manager.set_plugin_bots({'demo': ['app']})
    assert await dispatch()
    manager.disable_plugin('demo')
    assert not await dispatch()
    manager.enable_plugin('demo')
    assert await dispatch()
    assert calls == ['app', 'app']


async def test_full_group_filters_and_logs(manager, settings):
    calls = []

    @decorators.handler(r'', group_only=True)
    async def normal(event, match):
        calls.append('normal')

    @decorators.handler(r'', nudge_self_only=True, group_only=True)
    async def nudged(event, match):
        calls.append('nudged')

    @decorators.on_nudge(group_only=True, self_only=False)
    async def all_targets(event):
        calls.append('all')

    @decorators.on_nudge(group_only=True, self_only=False, ignore_at_check=True)
    async def observer(event):
        calls.append('observer')

    manager._rebuild_handler_list()
    sender = SimpleNamespace(reply=AsyncMock())

    async def check(data, at_bot, expected):
        calls.clear()
        event = Event.from_websocket('app', data)
        assert EventHandlerMixin()._message_log_data(event, event.content)['at_bot'] is at_bot
        await manager.dispatch(event, sender, wait_handlers=True)
        assert calls == expected

    data = payload()
    data['d']['content'] = ''
    await check(data, True, ['nudged', 'all', 'observer'])
    for target in ({'is_you': False}, {'bot': True}, {'bot': True, 'is_you': 'true'}):
        data['d']['nudge']['to'] = target
        await check(data, False, ['observer'])
    data['d']['nudge']['to'] = {'is_you': False, 'member_openid': 'other'}
    settings['non_at_message.enabled'] = True
    await check(data, False, ['all', 'observer'])
    settings['non_at_message.enabled'] = False
    settings['non_at_message.group_whitelist'] = ['group']
    await check(data, False, ['all', 'observer'])
    settings['non_at_message.group_whitelist'] = []
    data = payload()
    data['d']['message_type'] = 0
    await check(data, False, [])
    data['d']['mentions'] = [{'is_you': True, 'bot': True}]
    await check(data, True, ['normal'])
    sender.reply.assert_not_awaited()


@pytest.mark.parametrize(('policy', 'template'), [
    ({'message.send_default_response': True, 'message.default_response_on_nudge': True}, 'default'),
    ({'maintenance.enabled': True}, 'maintenance'),
    ({'blacklist.user_list': {'user': 'blocked'}}, 'blacklist'),
])
async def test_full_group_nudge_obeys_quiet_mode_and_system_policies(tmp_path, settings, policy, template):
    settings.update(policy)
    manager = PluginManager(tmp_path / 'plugins')
    sender = SimpleNamespace(reply=AsyncMock())
    for quiet in (True, False):
        settings['non_at_message.quiet_at_self'] = quiet
        event = Event.from_websocket('app', payload())
        await manager.dispatch(event, sender, wait_handlers=True)
        if quiet:
            sender.reply.assert_not_awaited()
        else:
            sender.reply.assert_awaited_once()
            assert sender.reply.await_args.kwargs['template_name'] == template


@pytest.mark.parametrize('scene', SCENES)
async def test_nudge_default_response_opt_in(tmp_path, config_manager, monkeypatch, scene):
    appid = '123456'
    monkeypatch.setattr(cfg, 'get_bot_setting', config_manager.get_bot_setting)
    manager = PluginManager(tmp_path / 'plugins')
    sender = SimpleNamespace(reply=AsyncMock())

    async def check(expected):
        sender.reply.reset_mock()
        event = Event.from_websocket(appid, payload(scene))
        assert not await manager.dispatch(event, sender, wait_handlers=True)
        if expected:
            sender.reply.assert_awaited_once()
            assert sender.reply.await_args.kwargs['template_name'] == 'default'
        else:
            sender.reply.assert_not_awaited()

    assert config_manager.set_bot_setting(appid, 'message.send_default_response', True)
    assert config_manager.get_bot_setting(appid, 'message.default_response_on_nudge') is False
    await check(False)
    assert config_manager.set_bot_setting(appid, 'message.default_response_on_nudge', True)
    await check(True)
    assert config_manager.set_bot_setting(appid, 'message.send_default_response', False)
    await check(False)
    assert config_manager.set_bot_setting(appid, 'message.send_default_response', True)
    assert config_manager.set_bot_setting(appid, 'message.default_response_excluded_regex', ['戳了戳'])
    await check(False)


async def test_nudge_example_is_inactive_by_default(tmp_path, settings):
    settings['message.send_default_response'] = True
    plugins = tmp_path / 'plugins'
    (plugins / 'alone').mkdir(parents=True)
    shutil.copy(Path(__file__).resolve().parents[2] / 'plugins/alone/示例插件.py', plugins / 'alone')
    manager = PluginManager(plugins)
    sender = SimpleNamespace(reply=AsyncMock())
    try:
        assert await manager.reload('alone', strict=True)
        info = manager.get_web_plugin_info()['alone']
        assert not info['nudge_handlers']
        assert all(c['name'] != '戳一戳示例' for c in info['commands'])
        for scene in SCENES:
            event = Event.from_websocket('app', payload(scene))
            assert not await manager.dispatch(event, sender, wait_handlers=True)
            sender.reply.assert_not_awaited()
        # 相同文案的普通单聊消息仍走原来的默认回复。
        data = payload(C2C_MESSAGE_CREATE)
        data['d'].update(message_type=0)
        event = Event.from_websocket('app', data)
        assert not await manager.dispatch(event, sender, wait_handlers=True)
        assert sender.reply.await_args.kwargs['template_name'] == 'default'
    finally:
        await manager.unload_all()


@pytest.mark.parametrize('scene', SCENES)
async def test_nudge_keeps_live_and_stored_summary_without_default_reply(tmp_path, settings, monkeypatch, scene):
    settings['message.send_default_response'] = True
    settings['message.default_response_on_nudge'] = False
    monkeypatch.setattr(cfg, 'get', lambda section, key, default=None: False if key == 'logging.record_raw_message' else default)
    manager = PluginManager(tmp_path / 'plugins')
    sender = SimpleNamespace(reply=AsyncMock())
    interceptor = AsyncMock(return_value=False)
    manager._all_interceptors = [dict(func=interceptor, is_coro=True)]
    event = Event.from_websocket('app', payload(scene))
    service = LogService(tmp_path, 'app')
    tracker = EventHandlerMixin()
    tracker._push_web_log = Mock()
    try:
        if scene == GROUP_MESSAGE_CREATE:
            # 已存在的当天库会自动补齐摘要列。
            path = Path(service._resolve_db_path('message'))
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('CREATE TABLE log (id INTEGER PRIMARY KEY, timestamp, message_id, reference_id, user_id, group_id, content, raw_message, plugin_name, direction)')
        tracker._record_message_event(SimpleNamespace(log_service=service, name='bot'), event, 'app')
        live = tracker._push_web_log.call_args.args[1]
        assert live['raw_message'] == ''
        assert live['nudge'] == dict(from_name='小华' if scene == C2C_MESSAGE_CREATE else '小花', to_name='机器人', action='戳一戳', is_you=True)
        await service._flush_type('message')
        row, = service.query('message', 'SELECT * FROM log')
        assert not row['raw_message'] and not row['context']
        _tag_direction(row)
        assert row['nudge'] == live['nudge']
        await manager.dispatch(event, sender, wait_handlers=True)
        sender.reply.assert_not_awaited()
        interceptor.assert_not_awaited()
        text = payload(scene)
        text['d']['message_type'] = 0
        if scene == GROUP_MESSAGE_CREATE:
            text['d']['mentions'] = [{'bot': True, 'is_you': True}]
        await manager.dispatch(Event.from_websocket('app', text), sender, wait_handlers=True)
        interceptor.assert_awaited_once()
        sender.reply.assert_awaited_once()
        interceptor.reset_mock()
        sender.reply.reset_mock()
        settings['message.default_response_on_nudge'] = True
        await manager.dispatch(event, sender, wait_handlers=True)
        interceptor.assert_not_awaited()
        sender.reply.assert_awaited_once()
    finally:
        await service.shutdown()


@pytest.mark.parametrize('legacy', [False, True])
async def test_nudge_history_and_legacy_logs(api_client, auth_cookies, tmp_path, monkeypatch, legacy):
    today = date.today().isoformat()
    store = SimpleNamespace(_resolve_db_path=lambda kind, day: tmp_path / f'{kind}-{day}.db')
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'app': SimpleNamespace(log_service=store)}))
    data = payload()
    data['d']['nudge']['to'] = {'member_nickname': '小白', 'is_you': False}
    raw = json.dumps(data)
    summary = dict(from_name='小花', to_name='小白', action='戳一戳', is_you=False)
    with closing(sqlite3.connect(store._resolve_db_path('message', today))) as db, db:
        db.execute('CREATE TABLE log (id INTEGER PRIMARY KEY, timestamp, message_id, reference_id, user_id, group_id, content, raw_message, plugin_name, direction)')
        db.executemany(
            "INSERT INTO log VALUES (NULL, ?, '', '', '', 'group', '小华戳了戳你', ?, '', ?)",
            [(today, raw if legacy else '', 'receive'), (today, '', 'receive'), (today, raw, 'send'), (today, '[recalled]', 'receive')],
        )
        if not legacy:
            db.execute('ALTER TABLE log ADD COLUMN nudge TEXT')
            db.execute('UPDATE log SET nudge=? WHERE id IN (1, 4)', (json.dumps(summary),))
    for include_raw in (False, True):
        body = dict(chat_id='group', appid='app', include_raw=include_raw)
        result = await api_client.post('/api/message/history', json=body, cookies=auth_cookies)
        messages = (await result.json())['data']['messages']
        assert [m['nudge'] for m in messages] == [summary, None, None, None]
        assert messages[0]['raw_message'] == (raw if legacy and include_raw else '')
        assert messages[-1]['recalled']
