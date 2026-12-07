import asyncio
import json
import re
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.base.sign import generate_signature, verify_event_signature
from core.message.event import INTERACTION_CREATE, Event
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
