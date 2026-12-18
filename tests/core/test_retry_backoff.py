"""使用模拟时钟和网关验证后台任务连续失败、恢复与取消。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.network import access, websocket
from core.services.group_info_refresh import GroupInfoRefreshService
from core.storage import _base


async def test_token_refresh_backs_off_once_per_failure_and_resets(monkeypatch):
    manager = access.TokenManager('bot', 'secret')
    delays = []

    async def sleep(delay):
        delays.append(delay)
        if len(delays) >= 9:
            manager._closed = True

    get_token = AsyncMock(side_effect=[OSError()] * 6 + ['success', OSError()])
    monkeypatch.setattr(access.TokenManager, 'get_token', get_token)
    monkeypatch.setattr(access.asyncio, 'sleep', sleep)
    await manager._auto_refresh_loop()
    assert delays == [30, 30, 60, 120, 240, 300, 300, 30, 30]
    assert get_token.await_count == 8


def make_client(monkeypatch, **options):
    client = websocket.WSClient('bot', None, None, ack_interaction=None, custom_url='ws://example.test', **options)
    monkeypatch.setattr(websocket.websockets, 'connect', MagicMock())
    return client


@pytest.mark.parametrize('login', ['READY', 'RESUMED'])
async def test_gateway_always_waits_one_second_between_attempts(monkeypatch, login):
    client = make_client(monkeypatch)
    delays = []

    async def sleep(delay):
        if delay:
            delays.append(delay)
            if len(delays) == 8:
                client._closed = True

    async def handle():
        if len(delays) == 0:
            raise OSError('network')
        if len(delays) == 1:
            return 'invalid_session'
        if len(delays) == 2:
            return 'server_reconnect'
        if len(delays) == 6:
            if login == 'READY':
                client._auth_mode = 'identify'
            else:
                client._auth_mode = 'resume'
                client._resume_pending = client._resume_provable = True
                client._resume_from_sequence = 1
            await client._on_dispatch({'t': login, 's': 2, 'd': {'session_id': 'session'}})
            return 'server_reconnect'
        return 'socket_eof'

    monkeypatch.setattr(websocket.asyncio, 'sleep', sleep)
    monkeypatch.setattr(client, '_handle_connection', handle)
    await client._run_connection()
    assert delays == [1] * 8


async def test_legacy_gateway_limits_are_ignored_until_stopped(monkeypatch):
    client = make_client(monkeypatch, max_reconnects=3, reconnect_interval=7)
    client._get_gateway_url = AsyncMock(side_effect=OSError('offline'))
    delays = []

    async def sleep(delay):
        if delay:
            delays.append(delay)
        if len(delays) == 10:
            await client.close()

    monkeypatch.setattr(websocket.asyncio, 'sleep', sleep)
    await client._run_connection()
    assert client._get_gateway_url.await_count == 10
    assert delays == [1] * 10


async def test_group_progress_retry_resets_on_wake_and_allows_cancellation(tmp_path):
    service = GroupInfoRefreshService(None, tmp_path / 'progress.json')
    service._enabled = True
    service._refresh_all_groups = AsyncMock(side_effect=OSError('disk'))
    service._wait_for_wake = AsyncMock(side_effect=[False, False, True, asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        await service._run()
    assert [call.args[0] for call in service._wait_for_wake.await_args_list] == [20, 40, 80, 20]
    assert not service._running


async def test_log_retries_are_independent_per_queue(monkeypatch):
    now = 0
    times = {'message': [], 'error': []}

    async def advance(_, timeout):
        nonlocal now
        now += timeout
        raise TimeoutError

    async def flush(ready):
        for name in ready:
            times[name].append(now)
        return {name: name == 'message' or now == 4 for name in ready}

    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(_base, 'asyncio', SimpleNamespace(get_running_loop=lambda: clock, wait_for=advance))
    queue = _base._BatchQueue(maxsize=50)
    stop = SimpleNamespace(is_set=lambda: now >= 7, wait=lambda: None)
    service = SimpleNamespace(_stop=stop, _interval=1, _batch_size=0, _wal=False, _flush_queues=dict.fromkeys(times, queue), _flush_round=flush)
    await _base._BaseLogService._periodic_flush(service)
    assert times['message'] == [1, 2, 3, 4, 5, 6, 7]
    assert times['error'] == [1, 2, 4, 5, 6]


def test_flush_batches_late_arrivals_and_drains_backlog():
    queue = _base._BatchQueue(maxsize=10)
    for value in range(4):
        queue.put_nowait(value)
    assert queue.take(3) == [0, 1, 2]
    assert queue.should_drain(3)
    assert queue.take(3) == [3]
    queue.put_nowait(4)  # 取批后，写盘期间新到达的消息
    assert not queue.should_drain(3)
    for value in range(5, 9):
        queue.put_nowait(value)
    assert queue.should_drain(3)
    assert queue.should_drain(100)
