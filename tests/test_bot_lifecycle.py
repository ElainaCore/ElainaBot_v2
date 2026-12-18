import asyncio
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.application import Application
from core.bot.instance import BotInstance
from core.bot.registry import BotRegistry
from core.message.event import Event
from core.plugin.manager import PluginManager
from core.storage._base import PendingLogWritesError


@pytest.mark.parametrize('failure_persists', [False, True])
async def test_failed_transport_drain_still_flushes_other_resources(tmp_path, failure_persists):
    app = Application()
    app._bot_registry = BotRegistry(str(tmp_path))
    app._bot_registry.stop_receiving = AsyncMock(side_effect=RuntimeError('transport drain timeout'))
    final_error = RuntimeError('transport still active') if failure_persists else None

    async def finish_transports():
        assert not app._track_stopped
        if final_error:
            raise final_error

    app._bot_registry.shutdown = AsyncMock(side_effect=finish_transports)
    app._statistics_service = Mock(stop=AsyncMock())
    app._shared_log = Mock(shutdown=AsyncMock())
    if failure_persists:
        with pytest.raises(ExceptionGroup) as failed:
            await app.shutdown()
        assert failed.value.exceptions == (final_error,)
    else:
        await app.shutdown()
        assert app._track_stopped
    app._bot_registry.shutdown.assert_awaited_once()
    app._statistics_service.stop.assert_awaited_once()
    app._shared_log.shutdown.assert_awaited_once()


async def test_process_shutdown_waits_for_cancelled_plugin_thread(tmp_path, monkeypatch):
    app = Application()
    manager = PluginManager(str(tmp_path / 'plugins'))
    app._plugin_manager = manager
    registry = BotRegistry(str(tmp_path), finish_tracking=app._finish_bot_work, plugin_manager=manager)
    app._bot_registry = registry
    bot = SimpleNamespace(appid='app', sender=None, ws_client=None, stop=AsyncMock())
    registry._bots[bot.appid] = bot
    payload = {'t': 'C2C_MESSAGE_CREATE', 'd': {'content': 'test'}}
    event = Event.from_websocket(bot.appid, payload)
    loop = asyncio.get_running_loop()
    entered, draining = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    observed = []

    def plugin(event):
        loop.call_soon_threadsafe(entered.set)
        release.wait(5)
        observed.append(event.raw)

    wait_for_workers = manager.wait_for_sync_handlers

    async def wait_for_shutdown(appid, timeout):
        draining.set()
        assert timeout is None
        await wait_for_workers(appid, timeout)

    monkeypatch.setattr(manager, 'wait_for_sync_handlers', wait_for_shutdown)
    dispatch = asyncio.create_task(manager._run_sync_handler(plugin, event))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        dispatch.cancel()
        with pytest.raises(asyncio.CancelledError):
            await dispatch
        closing = asyncio.create_task(app.shutdown(retry_storage=True))
        await asyncio.wait_for(draining.wait(), 2)
        bot.stop.assert_not_awaited()
        assert event.raw == payload
    finally:
        release.set()
    await asyncio.wait_for(closing, 3)
    assert observed == [payload]
    assert event.raw is None
    bot.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_sync_reads_latest_config_after_start(tmp_path, monkeypatch):
    registry = BotRegistry(str(tmp_path))
    bot_config = {'appid': 'test', 'secret': 'test'}
    monkeypatch.setattr('core.bot.instance.cfg.get', Mock(return_value={}))
    read = Mock(return_value=[bot_config, bot_config])
    monkeypatch.setattr('core.bot.registry.cfg.get_bot_configs', read)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def wait_for_release(*args, **kwargs):
        entered.set()
        await release.wait()

    start = AsyncMock(side_effect=wait_for_release)
    monkeypatch.setattr(BotInstance, 'start', start)
    starting = asyncio.create_task(registry.start_all())
    await asyncio.wait_for(entered.wait(), timeout=2)
    syncing = asyncio.create_task(registry._sync())
    await asyncio.sleep(0)
    assert read.call_count == 1
    read.return_value = [dict(bot_config, enabled=False)]
    release.set()
    await asyncio.gather(starting, syncing)
    start.assert_awaited_once()
    assert not registry.bots

    read.return_value = [bot_config]
    entered.clear()
    release.clear()
    syncing = asyncio.create_task(registry._sync())
    await asyncio.wait_for(entered.wait(), timeout=2)
    stopping = asyncio.create_task(registry.shutdown())
    await asyncio.sleep(0)
    assert not stopping.done()
    release.set()
    await asyncio.gather(syncing, stopping)
    await registry._sync()
    assert start.await_count == 2
    assert not registry.bots


@pytest.mark.asyncio
async def test_failed_flush_keeps_instance_and_retries_exact_batch(tmp_path, monkeypatch):
    monkeypatch.setattr('core.bot.instance.cfg.get', Mock(return_value={}))
    bot = BotInstance({'appid': 'test', 'secret': 'test'}, str(tmp_path))
    registry = BotRegistry(str(tmp_path))
    registry._bots[bot.appid] = bot
    assert bot.log_service.db_queue('INSERT INTO members (user_id) VALUES (?)', ('pending',))
    with monkeypatch.context() as fault:
        fault.setattr(bot.log_service, '_transaction', Mock(side_effect=OSError('storage offline')))
        with pytest.raises(RuntimeError, match=r'data\.db .*1 条'):
            await registry.shutdown()
    assert registry.get(bot.appid) is None
    await registry.shutdown()
    with sqlite3.connect(tmp_path / 'test' / 'data.db') as db:
        assert db.execute('SELECT user_id, allow_proactive_msg FROM members').fetchall() == [('pending', 1)]


@pytest.mark.asyncio
async def test_managed_shutdown_waits_for_retry(monkeypatch):
    flush = AsyncMock(side_effect=[PendingLogWritesError('storage offline'), None])
    app = Application()
    app._bot_registry = Mock(shutdown=flush)
    app._module_manager = Mock(shutdown=AsyncMock())
    app._shared_log = Mock(shutdown=AsyncMock())
    async def wait_before_retry(delay):
        assert delay == 2
        app._module_manager.shutdown.assert_awaited_once()
        app._shared_log.shutdown.assert_awaited_once()

    monkeypatch.setattr('core.application.shutdown_pool', Mock())
    monkeypatch.setattr('core.application.asyncio.sleep', wait_before_retry)
    await app.shutdown(retry_storage=True)
    assert flush.await_count == 2


async def test_sync_reports_requested_bot_result(tmp_path, monkeypatch):
    registry = BotRegistry(str(tmp_path))
    registry._stopping['offline'] = Mock(stop=AsyncMock(side_effect=PendingLogWritesError('offline')))
    configs = [{'appid': appid, 'secret': 'test'} for appid in ('working', 'unavailable')]
    monkeypatch.setattr('core.bot.registry.cfg.get_bot_configs', lambda: configs)

    async def start(config):
        if config['appid'] == 'working':
            return Mock(name='working')
        return None

    monkeypatch.setattr(registry, '_start_one', start)
    await registry._sync(report_appid='working')
    with pytest.raises(RuntimeError, match='unavailable.*启动失败'):
        await registry._sync(report_appid='unavailable')


async def test_websocket_hot_config_uses_live_connection_settings(tmp_path, monkeypatch):
    from core.network.websocket import WSClient

    registry = BotRegistry(str(tmp_path))
    settings = {'enabled': True}
    config = {'appid': 'test', 'secret': 'test', 'websocket': settings}
    monkeypatch.setattr('core.bot.instance.cfg.get', Mock(return_value={}))
    monkeypatch.setattr(WSClient, 'connect', AsyncMock())
    bot = BotInstance(config, str(tmp_path), connection_status=registry._connection_status)
    registry._bots[bot.appid] = bot
    await registry._update_one(bot.appid, config)
    previous = bot.ws_client
    settings.update(reconnect_interval=7, max_reconnects=3)
    await registry._update_one(bot.appid, config)
    assert bot.ws_client is previous
    for key, value, attr, expected in [
        ('custom_url', 'wss://example.invalid/ws', '_custom_url', 'wss://example.invalid/ws'),
        ('identify', {'name': 'client'}, '_client_name', 'client'),
        ('subscribe_channel_events', True, '_subscribe_channel_events', True),
    ]:
        previous = bot.ws_client
        settings[key] = value
        await registry._update_one(bot.appid, config)
        assert previous._closed and bot.ws_client is not previous
        assert getattr(bot.ws_client, attr) == expected
        current = bot.ws_client
        await registry._update_one(bot.appid, config)
        assert bot.ws_client is current
    settings['enabled'] = False
    await registry._update_one(bot.appid, config)
    assert current._closed and bot.ws_client is None
    await asyncio.sleep(0)
