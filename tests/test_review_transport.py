import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.bot.registry import BotRegistry
from core.network import websocket
from core.network._ws_overflow import WSOverflow
from core.server import webhook


def frame(sequence, kind='C2C_MESSAGE_CREATE'):
    return {'op': 0, 's': sequence, 't': kind, 'id': str(sequence),
            'd': {'id': str(sequence), 'group_openid': 'g', 'user_openid': 'u', 'data': {}}}


async def test_ws_slow_disk_preserves_last_frame_and_resume_cursor(monkeypatch):
    monkeypatch.setattr(websocket, '_MAX_INFLIGHT_EVENTS', 1)
    release = asyncio.Event()
    disk = threading.Event()
    waiting = asyncio.Event()
    prepared, delivered = [], []
    write, put = WSOverflow._write, WSOverflow.put

    def slow_write(spool, contents):
        assert disk.wait(5)
        return write(spool, contents)

    def observe_full(spool, event, prepare):
        accepted = put(spool, event, prepare)
        if not accepted:
            waiting.set()
        return accepted

    async def deliver(event):
        await release.wait()
        delivered.append(int(event.event_id))

    class Frames:
        async def __aiter__(self):
            for number in range(1, 38):
                kind = 'GROUP_MEMBER_REMOVE' if number == 37 else 'C2C_MESSAGE_CREATE'
                yield json.dumps(frame(number, kind))

        close = AsyncMock()

    monkeypatch.setattr(WSOverflow, '_write', slow_write)
    monkeypatch.setattr(WSOverflow, 'put', observe_full)
    client = websocket.WSClient('a', SimpleNamespace(get_token=AsyncMock(return_value='test')), deliver,
                                ack_interaction=AsyncMock(), on_event_received=lambda ev, **_: prepared.append(int(ev.event_id)))
    client._ws = Frames()
    client._send_op = AsyncMock()
    reader = asyncio.create_task(client._handle_connection())
    try:
        await asyncio.wait_for(waiting.wait(), 5)
        await client._send_resume()
        assert client._send_op.await_args.args[1]['seq'] == 36
        assert prepared == list(range(1, 37))
        disk.set()
        release.set()
        await asyncio.wait_for(reader, 5)
        await client.drain_and_close()
        assert prepared == delivered == list(range(1, 38))
    finally:
        disk.set()
        release.set()
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await client.close()


async def test_saturated_button_plugins_allow_normal_frames_and_timely_ack(monkeypatch):
    monkeypatch.setattr(websocket, '_MAX_INFLIGHT_EVENTS', 1)
    monkeypatch.setattr('core.message.event._DEFAULT_ACK_TIMEOUT', .05)
    proceed, normal_seen, second_ack = asyncio.Event(), asyncio.Event(), asyncio.Event()
    buttons, replies = [], []

    async def deliver(event):
        if event.event_type != 'INTERACTION_CREATE':
            normal_seen.set()
            return
        buttons.append(event.event_id)
        if event.event_id == '1':
            event.set_callback_code(4)
            await proceed.wait()

    async def ack(event, code):
        replies.append((event.event_id, code))
        if event.event_id == '2':
            second_ack.set()

    client = websocket.WSClient('a', None, deliver, ack_interaction=ack)
    try:
        await client._on_dispatch(frame(1, 'INTERACTION_CREATE'))
        await asyncio.wait_for(client._on_dispatch(frame(2, 'INTERACTION_CREATE')), 1)
        await client._on_dispatch(frame(3))
        await asyncio.wait_for(asyncio.gather(normal_seen.wait(), second_ack.wait()), 1)
        assert replies == [('1', 4), ('2', 0)]
        assert buttons == ['1']
        proceed.set()
        await client.drain_and_close()
        assert buttons == ['1', '2']
    finally:
        proceed.set()
        await client.close()


def registered(client=None):
    registry = BotRegistry('unused')
    settings = {'appid': 'a', 'secret': 'test', 'api_version': 'v2'}
    bot = SimpleNamespace(appid='a', name='A', bot_cfg=settings, secret='test', token_manager=SimpleNamespace(api_version='v2'),
                          ws_client=client, log_service=SimpleNamespace(configure_subscriptions=AsyncMock()))
    registry._bots['a'] = bot
    return registry, bot, settings


async def test_buttons_waiting_for_code_do_not_consume_http_sender_budget(monkeypatch):
    monkeypatch.setattr(websocket, '_MAX_INFLIGHT_EVENTS', 1)
    monkeypatch.setattr('core.message.event._DEFAULT_ACK_TIMEOUT', 30)
    release, received = asyncio.Event(), asyncio.Event()
    ack = AsyncMock()

    async def handler(event):
        if event.event_type == 'INTERACTION_CREATE':
            await release.wait()
        else:
            received.set()

    client = websocket.WSClient('a', None, handler, ack_interaction=ack)
    try:
        async with asyncio.timeout(2):
            for number in range(1, 6):
                await client._on_dispatch(frame(number, 'INTERACTION_CREATE'))
            await client._on_dispatch(frame(6))
            await received.wait()
        ack.assert_not_awaited()
        release.set()
        await client.drain_and_close()
        assert ack.await_count == 5
    finally:
        release.set()
        await client.close()


async def test_reenable_after_timed_out_webhook_stop(monkeypatch):
    monkeypatch.setattr(webhook, '_DRAIN_TIMEOUT', .02)
    started, release = asyncio.Event(), asyncio.Event()
    registry, _, settings = registered()

    async def callback():
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()

    task = asyncio.create_task(callback())
    key = ('a', False)
    registry.webhook._pending[key] = {task}
    task.add_done_callback(lambda t: registry.webhook._finished(key, None, t))
    try:
        await started.wait()
        with pytest.raises(RuntimeError):
            await registry._stop_one('a')
        release.set()
        await task
        await registry._update_one('a', settings)
        registry.webhook._on_event = AsyncMock()
        monkeypatch.setattr(webhook, 'verify_event_signature', lambda *_: True)
        request = SimpleNamespace(headers={'X-Bot-Appid': 'a'}, query={}, read=AsyncMock(return_value=json.dumps(frame(1)).encode()))
        assert (await registry.webhook.handle(request)).status == 200
        await registry.webhook.drain()
        registry.webhook._on_event.assert_awaited_once()
    finally:
        release.set()
        await task


@pytest.mark.parametrize('enabled', [True, False])
async def test_ws_hot_reconfiguration_finishes_accepted_messages(monkeypatch, enabled):
    started, proceed = asyncio.Event(), asyncio.Event()
    completed = []

    async def callback(event):
        started.set()
        await proceed.wait()
        completed.append(event.event_id)

    client = websocket.WSClient('a', None, callback, ack_interaction=AsyncMock())
    registry, bot, settings = registered(client)
    replacement = SimpleNamespace(connect=AsyncMock())
    monkeypatch.setattr(registry, '_create_ws_client', lambda *_: replacement)
    await client._on_dispatch(frame(1))
    await started.wait()
    updated = asyncio.create_task(registry._update_one('a', dict(settings, websocket={'enabled': enabled, 'custom_url': 'wss://example.invalid/ws'})))
    try:
        await asyncio.sleep(0)
        assert not updated.done()
        proceed.set()
        await updated
        assert completed == ['1']
        assert bot.ws_client is (replacement if enabled else None)
    finally:
        proceed.set()
        await client.close()


async def test_shutdown_attempts_all_transports_on_failure():
    registry, bot, _ = registered(SimpleNamespace(drain_and_close=AsyncMock(side_effect=RuntimeError('WS failure'))))
    other = SimpleNamespace(ws_client=SimpleNamespace(drain_and_close=AsyncMock()))
    registry._bots['b'] = other
    registry.webhook.drain = AsyncMock(side_effect=RuntimeError('Webhook failure'))
    with pytest.raises(RuntimeError) as caught:
        await registry.stop_receiving()
    assert 'WS failure' in str(caught.value) and 'Webhook failure' in str(caught.value)
    bot.ws_client.drain_and_close.assert_awaited_once()
    assert other.ws_client is None


@pytest.mark.parametrize('failed_stage', ['websocket', 'tracking'])
async def test_reenable_after_partial_drain_replaces_stopped_ws(monkeypatch, failed_stage):
    client = websocket.WSClient('a', None, AsyncMock(), ack_interaction=AsyncMock())
    registry, bot, settings = registered(client)
    settings['websocket'] = {'enabled': True}
    original = client.drain_and_close

    async def failed_ws_drain():
        await original()
        raise RuntimeError('callback is still using the old transport')

    if failed_stage == 'websocket':
        monkeypatch.setattr(client, 'drain_and_close', failed_ws_drain)
    else:
        registry._finish_tracking = AsyncMock(side_effect=RuntimeError('tracking still running'))
    with pytest.raises(RuntimeError):
        await registry._stop_one('a')
    assert 'a' in registry.webhook._retiring

    monkeypatch.setattr(client, 'drain_and_close', original)
    replacement = SimpleNamespace(connect=AsyncMock())
    monkeypatch.setattr(registry, '_create_ws_client', lambda *_: replacement)
    await registry._update_one('a', settings)
    assert bot.ws_client is replacement
    assert 'a' not in registry.webhook._retiring
