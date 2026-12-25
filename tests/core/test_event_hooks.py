"""全局事件钩子与插件分发、交互应答的顺序。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.base.config import cfg
from core.bot.event import EventHandlerMixin
from core.message.event import C2C_MESSAGE_CREATE, FRIEND_DEL, GROUP_MSG_REJECT, GUILD_UPDATE, INTERACTION_CREATE, Event
from core.module.hook import HookManager
from core.module.manager import ModuleContext
from core.plugin import decorators
from core.plugin.bot_scope import plugin_bot_scope
from core.plugin.context import PluginInfo
from core.plugin.manager import PluginManager


@pytest.fixture
def events(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default=None: default)
    monkeypatch.setattr(cfg, 'get', lambda section, key, default=None: default)
    bot = SimpleNamespace(appid='app', name='demo', sender=AsyncMock(), log_service=Mock(record_command=None))
    events = EventHandlerMixin()
    events._hook_manager = HookManager()
    events._plugin_manager = PluginManager(tmp_path / 'plugins')
    events.get_bot = {bot.appid: bot}.get
    events._enqueue_track = Mock(return_value=None)
    events._push_web_log = Mock()
    return events


async def test_after_event_waits_for_handler_chain_and_observes_replacement(events, tmp_path, monkeypatch):
    ctx = ModuleContext('demo', tmp_path, events._hook_manager)
    pm = events._plugin_manager
    plugin = pm._plugins['demo'] = PluginInfo('demo', tmp_path)
    monkeypatch.setattr(decorators, '_pending_handlers', plugin.handlers)
    original = Event.from_websocket('app', {'t': C2C_MESSAGE_CREATE, 'd': {'content': 'alias'}})
    replacement = Event.from_websocket('app', {'t': C2C_MESSAGE_CREATE, 'd': {'content': 'test'}})
    calls = []

    @ctx.hook('before_event')
    async def prepare(event):
        calls.append(('before', event))
        return replacement

    @decorators.handler('test')
    async def handle(event, match):
        await asyncio.sleep(0)
        calls.append(('handler', event))

    @ctx.hook('after_event')
    async def observe(event):
        await asyncio.sleep(0)
        calls.append(('after', event))

    @ctx.hook('after_event', priority=10)
    def failing_observer(event):
        calls.append(('first', event))
        raise RuntimeError('observer failed')

    pm._rebuild_handler_list()
    await events._on_event(original)
    assert calls == [('before', original), ('handler', replacement), ('first', replacement), ('after', replacement)]
    assert replacement.raw is None


@pytest.mark.parametrize('kind', [C2C_MESSAGE_CREATE, FRIEND_DEL, GUILD_UPDATE])
async def test_after_event_without_matching_plugin(events, kind):
    event = Event.from_websocket('app', {'t': kind})
    after = AsyncMock()
    events._hook_manager.register('after_event', after)
    await events._on_event(event)
    after.assert_awaited_once_with(event)
    events._push_web_log.assert_called_once()


async def test_intercepted_interaction_ack_precedes_after_event(events):
    event = Event.from_webhook({'X-Bot-Appid': 'app'}, {'t': INTERACTION_CREATE})
    event.start_ack_countdown()
    seen = []

    async def after(received):
        seen.append((received, event._ack_future.done()))

    events._hook_manager.register('before_event', AsyncMock(return_value=None))
    events._hook_manager.register('after_event', after)
    await events._on_event(event)
    assert seen == [(event, True)]
    assert await event.wait_ack_code() == 0
    events._push_web_log.assert_not_called()


@pytest.mark.parametrize('error', [RuntimeError, asyncio.CancelledError])
async def test_after_event_preserves_failure(events, error):
    event = Event.from_websocket('app', {'t': C2C_MESSAGE_CREATE})
    events._record_message_event = Mock(side_effect=error)
    after = AsyncMock()
    events._hook_manager.register('after_event', after)
    with pytest.raises(error):
        await events._on_event(event)
    after.assert_awaited_once_with(event)


async def test_invalid_appid_cannot_redirect_after_event(events):
    event = Event.from_websocket('app', {'t': C2C_MESSAGE_CREATE})
    pm = events._plugin_manager
    pm._plugin_bots = {'other_plugin': ['other']}
    other = AsyncMock()
    seen = []

    async def change_bot(event):
        event.appid = 'other'
        return event

    hooks = events._hook_manager
    hooks.register('before_event', change_bot)
    hooks.register('after_event', lambda event: seen.append(event.appid))
    with plugin_bot_scope(pm, 'other_plugin'):
        hooks.register('after_event', other)
    with pytest.raises(ValueError, match='preserve appid'):
        await events._on_event(event)
    assert seen == ['app']
    other.assert_not_awaited()


async def test_events_filtered_before_pipeline_skip_both_hooks(events):
    observer = AsyncMock()
    for name in ('before_event', 'after_event'):
        events._hook_manager.register(name, observer)
    await events._on_event(Event.from_websocket('missing', {'t': C2C_MESSAGE_CREATE}))
    await events._on_event(Event.from_websocket('app', {'t': GROUP_MSG_REJECT}))
    observer.assert_not_awaited()
