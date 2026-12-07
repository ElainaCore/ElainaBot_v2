import asyncio
import sqlite3
from unittest.mock import AsyncMock, Mock

import pytest

from core.application import Application
from core.bot.instance import BotInstance
from core.bot.registry import BotRegistry
from core.storage._base import PendingLogWritesError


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
    assert bot.log_service.db_queue('INSERT INTO members VALUES (?)', ('pending',))
    with monkeypatch.context() as fault:
        fault.setattr(bot.log_service, '_transaction', Mock(side_effect=OSError('storage offline')))
        with pytest.raises(RuntimeError, match=r'data\.db .*1 条'):
            await registry.shutdown()
    assert registry.get(bot.appid) is None
    await registry.shutdown()
    with sqlite3.connect(tmp_path / 'test' / 'data.db') as db:
        assert db.execute('SELECT * FROM members').fetchall() == [('pending',)]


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
