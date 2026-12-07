import asyncio
import json
import re
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.base.sign import generate_signature, verify_event_signature
from core.bot.registry import BotRegistry
from core.message.event import C2C_MESSAGE_CREATE, INTERACTION_CREATE, Event
from core.message.sender import MessageSender
from core.network.websocket import WSClient
from core.plugin import _dispatch
from core.server.webhook import WebhookHandler

PAYLOAD = {'op': 0, 't': INTERACTION_CREATE, 'd': {'user_openid': 'operator', 'data': {'resolved': {'button_data': 'start'}}}}


def manager(monkeypatch, callbacks, *, explicit=False, owner=True, blocked=False, maintenance=False):
    settings = {'message.interaction_explicit_only': explicit, 'maintenance.enabled': maintenance}
    monkeypatch.setattr(_dispatch.cfg, 'get_bot_setting', lambda app, key, default=None: settings.get(key, default))
    pm = _dispatch._DispatchMixin()
    pm._appid = 'app'
    pm._is_owner = lambda event: owner
    pm._check_blacklist = lambda event: ('user', '') if blocked else None
    pm._get_log_service = lambda event: None
    pm._all_handlers = [
        {
            'name': str(i), 'compiled': re.compile('start'), 'priority': 1, 'group_only': False,
            'direct_only': False, 'channel_only': False, '_allowed_bots': None, 'event_types': subscription,
            'owner_only': True, 'func': callback, 'is_coro': True,
        }
        for i, (callback, subscription) in enumerate(callbacks)
    ]
    pm._build_dispatch_index()
    return pm


async def test_sync_timeout_releases_dispatch_and_retains_thread_resources(monkeypatch):
    release = threading.Event()
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    contents = []

    def slow(event, match):
        loop.call_soon_threadsafe(entered.set)
        release.wait(3)
        contents.append(event.raw)

    next_handler = AsyncMock()
    pm = manager(monkeypatch, [(slow, [INTERACTION_CREATE]), (next_handler, [INTERACTION_CREATE])])
    pm._all_handlers[0]['is_coro'] = False
    monkeypatch.setattr(_dispatch, '_HANDLER_TIMEOUT', 0.15)
    event = Event.from_websocket('app', PAYLOAD)
    dispatching = asyncio.create_task(pm.dispatch(event, None))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert await asyncio.wait_for(dispatching, 1)
        assert event.raw == PAYLOAD
        next_handler.assert_not_awaited()
        await pm.wait_for_sync_handlers('other', timeout=0)
        with pytest.raises(RuntimeError, match='app'):
            await pm.wait_for_sync_handlers('app', timeout=0)
    finally:
        release.set()
        await pm.wait_for_sync_handlers('app', timeout=2)
    assert contents == [PAYLOAD]
    assert event.raw is None


@pytest.mark.parametrize('already_running', [False, True])
async def test_external_dispatch_finishes_before_bot_resources_close(monkeypatch, already_running):
    loop = asyncio.get_running_loop()
    entered, draining = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    handled = []
    payload = {'t': C2C_MESSAGE_CREATE, 'd': {'id': 'first', 'content': 'start', 'author': {'id': 'u'}}}

    def callback(event, match):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)
        handled.append(event.message_id)

    pm = manager(monkeypatch, [(callback, [C2C_MESSAGE_CREATE])])
    pm._all_handlers[0]['is_coro'] = False
    pm._all_interceptors = []
    sender = MessageSender(SimpleNamespace(appid='app'))
    bot = SimpleNamespace(appid='app', sender=sender, ws_client=None, stop=AsyncMock())

    async def drain(instance):
        draining.set()
        await pm.wait_for_sync_handlers(instance.appid, timeout=2)

    registry = BotRegistry('unused', plugin_manager=pm, finish_tracking=drain)
    registry._bots['app'] = bot
    assert await pm.dispatch(Event.from_websocket('app', payload), sender)
    if already_running:
        await asyncio.wait_for(entered.wait(), 1)

    async def inspect_retirement():
        await draining.wait()
        try:
            assert not await pm.dispatch(Event.from_websocket('app', payload), sender)
            await asyncio.wait_for(entered.wait(), 1)
            bot.stop.assert_not_awaited()
        finally:
            release.set()

    inspecting = asyncio.create_task(inspect_retirement())
    try:
        # 同一任务可在 dispatch 返回后立即停用，此时后台处理链还没开始。
        await registry._stop_one('app')
        await inspecting
    finally:
        release.set()
        await asyncio.gather(inspecting, return_exceptions=True)
    assert handled == ['first']
    bot.stop.assert_awaited_once()
    replacement = MessageSender(SimpleNamespace(appid='app'))
    pm.activate_dispatch('app', replacement)
    assert not await pm.dispatch(Event.from_websocket('app', payload), sender)
    assert await pm.dispatch(Event.from_websocket('app', payload), replacement)
    await pm.wait_for_sync_handlers('app', timeout=2)
    assert handled == ['first', 'first']


async def test_external_interceptor_can_schedule_handler_during_drain(monkeypatch):
    intercepted, release_interceptor = asyncio.Event(), asyncio.Event()
    executing, release_handler = asyncio.Event(), asyncio.Event()

    async def intercept(event):
        intercepted.set()
        await release_interceptor.wait()

    async def callback(event, match):
        executing.set()
        await release_handler.wait()

    pm = manager(monkeypatch, [(callback, [C2C_MESSAGE_CREATE])])
    pm._all_interceptors = [dict(is_coro=True, func=intercept)]
    event = Event.from_websocket('app', {'t': C2C_MESSAGE_CREATE, 'd': {'content': 'start', 'author': {'id': 'u'}}})
    dispatching = asyncio.create_task(pm.dispatch(event, None))
    await asyncio.wait_for(intercepted.wait(), 1)
    pm.retire_dispatch('app', None)
    draining = asyncio.create_task(pm.wait_for_sync_handlers('app', timeout=2))
    try:
        await asyncio.sleep(0)
        release_interceptor.set()
        assert await dispatching
        await asyncio.wait_for(executing.wait(), 1)
        assert not draining.done()
    finally:
        release_interceptor.set()
        release_handler.set()
        await draining


@pytest.mark.parametrize('explicit', [True, False])
@pytest.mark.parametrize(('owner', 'blocked', 'maintenance', 'expected'), [
    (True, False, False, True), (False, False, False, False),
    (True, True, False, False), (False, False, True, False),
])
async def test_callback_permissions(monkeypatch, explicit, owner, blocked, maintenance, expected):
    specific, wildcard = AsyncMock(), AsyncMock()
    pm = manager(monkeypatch, [(specific, [INTERACTION_CREATE]), (wildcard, None)], explicit=explicit,
                 owner=owner, blocked=blocked, maintenance=maintenance)
    event = Event.from_websocket('app', PAYLOAD)
    event.start_ack_countdown()
    await pm.dispatch(event, None)
    assert await asyncio.wait_for(event.wait_ack_code(), 0.1) == 0
    assert bool(specific.await_count) == expected
    assert bool(wildcard.await_count) == (expected and not explicit)


@pytest.mark.parametrize('transport', ['webhook', 'websocket'])
async def test_async_ack_and_raw_across_handlers(monkeypatch, transport):
    observed = []

    async def first(event, match):
        await asyncio.sleep(0)
        observed.append(event.raw)

    async def second(event, match):
        observed.append(event.raw)
        event.set_callback_code(1)

    pm = manager(monkeypatch, [(first, None), (second, [INTERACTION_CREATE])])

    async def dispatch(event):
        await pm.dispatch(event, None)
        assert event.raw is None

    if transport == 'webhook':
        body = json.dumps(PAYLOAD)
        timestamp = str(int(time.time()))
        signature = generate_signature('test', timestamp, body)['signature']
        request = SimpleNamespace(
            read=AsyncMock(return_value=body.encode()), query={},
            headers={'X-Bot-Appid': 'app', 'X-Signature-Timestamp': timestamp, 'X-Signature-Ed25519': signature},
        )
        ingress = WebhookHandler({'app': SimpleNamespace(secret='test')}, dispatch)
        result = await ingress.handle(request)
        assert result.status == 200 and json.loads(result.text)['code'] == 1
    else:
        ack = asyncio.get_running_loop().create_future()

        async def reply(event, code):
            ack.set_result(code)

        client = WSClient('app', None, dispatch, ack_interaction=reply)
        await client._on_dispatch(PAYLOAD)
        assert await asyncio.wait_for(ack, 1) == 1
    assert observed == [PAYLOAD, PAYLOAD]


@pytest.mark.parametrize('restriction', ['maintenance', 'blacklist'])
async def test_explicit_notification_observers_during_command_restrictions(monkeypatch, restriction):
    et = 'GROUP_MEMBER_ADD'
    wildcard, owner_handler, observer = AsyncMock(), AsyncMock(), AsyncMock()
    pm = manager(monkeypatch, [(wildcard, None), (owner_handler, [et]), (observer, [et])],
                 owner=False, blocked=restriction == 'blacklist', maintenance=restriction == 'maintenance')
    pm._all_handlers[0]['owner_only'] = pm._all_handlers[2]['owner_only'] = False
    for item in pm._all_handlers:
        item['compiled'] = re.compile('.*')
    event = Event.from_websocket('app', {'t': et, 'd': {'group_openid': 'group', 'member_openid': 'member'}})
    await pm.dispatch(event, None)
    await asyncio.sleep(0)
    observer.assert_awaited_once()
    wildcard.assert_not_awaited()
    owner_handler.assert_not_awaited()


@pytest.mark.parametrize('early', [False, True])
async def test_ack_resolves_while_slow_handler_still_working(monkeypatch, early):
    started = asyncio.Event()
    release = asyncio.Event()

    async def handle(event, match):
        event.set_ack_timeout(0.05)
        if early:
            event.set_callback_code(1)
        started.set()
        await release.wait()

    pm = manager(monkeypatch, [(handle, [INTERACTION_CREATE])])
    event = Event.from_websocket('app', PAYLOAD)
    event.start_ack_countdown()
    dispatch_task = asyncio.create_task(pm.dispatch(event, None))
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert await asyncio.wait_for(event.wait_ack_code(), 1) == int(early)
        assert not dispatch_task.done()
        assert event.raw == PAYLOAD
    finally:
        release.set()
        await dispatch_task
    assert event.raw is None


def test_signature_timestamp_window():
    now = int(time.time())
    body = '{"test": true}'
    for offset, accepted in ((0, True), (-600, False), (600, False)):
        timestamp = str(now + offset)
        signature = generate_signature('test', timestamp, body)['signature']
        assert verify_event_signature('test', timestamp, body.encode(), signature) == accepted


async def test_thread_ack_queued_before_dispatch_finishes_wins():
    event = Event.from_websocket('app', PAYLOAD)
    event.start_ack_countdown()

    def handler():
        event.set_callback_code(7)
        event.set_callback_code(8)

    worker = threading.Thread(target=handler)
    worker.start()
    # 在事件循环处理线程的两个回调之前结束分发。
    worker.join(2)
    assert not worker.is_alive()
    event.finish_dispatch()
    assert await asyncio.wait_for(event.wait_ack_code(), 1) == 7


async def test_sync_handler_reschedules_timer_and_sets_ack_code(monkeypatch):
    loop = asyncio.get_running_loop()
    was_debug = loop.get_debug()
    loop.set_debug(True)
    try:
        def handle(event, match):
            event.set_ack_timeout(1)
            event.set_callback_code(7)

        pm = manager(monkeypatch, [(handle, [INTERACTION_CREATE])])
        pm._all_handlers[0]['is_coro'] = False
        event = Event.from_websocket('app', PAYLOAD)
        event.start_ack_countdown()
        dispatch = asyncio.create_task(pm.dispatch(event, None))
        assert await asyncio.wait_for(event.wait_ack_code(), 2) == 7
        await dispatch
        assert event._ack_timer is None
    finally:
        loop.set_debug(was_debug)
