"""隔离停机回调、独立刷盘重试与周期访问的回归。"""

import asyncio
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.application import Application
from core.base.cache import ExpiringCache
from core.base.cache_budget import rebalance_caches
from core.bot import event
from core.bot.instance import BotInstance
from core.bot.registry import BotRegistry
from core.module.manager import ModuleManager
from core.plugin.bot_scope import current_plugin_scope
from core.plugin.context import PluginInfo
from core.plugin.manager import PluginManager
from core.storage._base import PendingLogWritesError

_FREE = (8 * 1024**3, 6 * 1024**3)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr('core.application.shutdown_pool', Mock())
    instance = Application()
    pm = instance._plugin_manager = PluginManager(tmp_path / 'plugins')
    for name in ('first', 'last'):
        pm._plugins[name] = PluginInfo(name, '')
    instance._module_manager = SimpleNamespace(shutdown=AsyncMock())
    instance._shared_log = SimpleNamespace(shutdown=AsyncMock())
    return instance


@pytest.mark.parametrize('self_cancel', [False, True])
async def test_shutdown_isolates_plugin_cancel_and_runs_later_callbacks(app, self_cancel):
    async def cancel():
        if self_cancel:
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
        else:
            child = asyncio.create_task(asyncio.sleep(10))
            child.cancel()
            await child

    later, first = AsyncMock(), AsyncMock()
    app.plugin_manager.plugins['last'].on_unload_funcs = [(cancel, True), (later, True)]
    app.plugin_manager.plugins['first'].on_unload_funcs = [(first, True, 'main.py')]
    await app.shutdown()
    assert not app.plugin_manager.plugins
    later.assert_awaited_once()
    first.assert_awaited_once()
    app._module_manager.shutdown.assert_awaited_once()
    app._shared_log.shutdown.assert_awaited_once()


async def test_framework_cancellation_propagates(app):
    started, finished = asyncio.Event(), asyncio.Event()

    async def blocking():
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            finished.set()

    app.plugin_manager.plugins['last'].on_unload_funcs = [(blocking, True)]
    task = asyncio.create_task(app.shutdown())
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(finished.wait(), 1)
    assert 'first' in app.plugin_manager.plugins
    await app.shutdown()


async def test_sync_hook_has_timeout_and_keeps_scope(app, monkeypatch):
    monkeypatch.setattr('core.plugin._loader._SHUTDOWN_HOOK_TIMEOUT', 0.05)
    release, done = threading.Event(), threading.Event()
    seen = []

    def blocking():
        seen.append((current_plugin_scope(), threading.current_thread().daemon))
        release.wait(5)
        done.set()

    later = AsyncMock()
    app.plugin_manager.plugins['last'].on_unload_funcs = [(blocking, False, 'main.py'), (later, True)]
    try:
        await asyncio.wait_for(app.shutdown(), 2)
        later.assert_awaited_once()
        assert seen == [((app.plugin_manager, 'last', 'main.py'), True)] and not done.is_set()
        app._shared_log.shutdown.assert_awaited_once()
    finally:
        release.set()
        await asyncio.to_thread(done.wait, 1)


async def test_module_cancellation_does_not_skip_other_modules_or_shared_log(app, tmp_path):
    manager = app._module_manager = ModuleManager(tmp_path / 'modules', app.hook_manager)
    for name in ('a_cancel', 'b_probe'):
        folder = tmp_path / 'modules' / name
        folder.mkdir(parents=True)
        (folder / 'main.py').write_text('def setup(ctx): pass', encoding='utf-8')
    manager.discover()
    for name in ('a_cancel', 'b_probe'):
        assert await manager.enable(name, _skip_deps=True, _persist=False)
    manager.get_module('a_cancel').teardown = AsyncMock(side_effect=asyncio.CancelledError())
    stop = manager.get_module('b_probe').teardown = AsyncMock()
    await app.shutdown()
    stop.assert_awaited_once()
    app._shared_log.shutdown.assert_awaited_once()


async def test_drain_before_plugin_and_slow_flush_does_not_hold_modules(app, tmp_path):
    entered, drained = asyncio.Event(), asyncio.Event()
    flushing, saved, shared = asyncio.Event(), asyncio.Event(), asyncio.Event()
    order = []

    async def drain(bot):
        entered.set()
        await drained.wait()
        order.append('drain')

    async def stop():
        flushing.set()
        await saved.wait()

    async def unload():
        order.append('plugin')

    app.plugin_manager.plugins['first'].on_unload_funcs = [(unload, True)]
    app._module_manager.shutdown.side_effect = lambda: order.append('module')
    app._shared_log.shutdown.side_effect = shared.set
    reg = app._bot_registry = BotRegistry(str(tmp_path), finish_tracking=drain, plugin_manager=app.plugin_manager)
    reg._bots['a'] = SimpleNamespace(appid='a', ws_client=None, sender=None, stop=stop)
    task = asyncio.create_task(app.shutdown(retry_storage=True))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert not order and not flushing.is_set()
        drained.set()
        await asyncio.wait_for(flushing.wait(), 1)
        await asyncio.wait_for(shared.wait(), 1)
        assert order == ['drain', 'plugin', 'module']
        assert not task.done() and 'a' in reg._stopping
    finally:
        drained.set()
        saved.set()
        await asyncio.wait_for(task, 2)
    assert not reg._stopping


@pytest.mark.parametrize('retry', [False, True])
async def test_real_sqlite_batch_retained_until_recovery(app, tmp_path, monkeypatch, retry):
    monkeypatch.setattr('core.bot.instance.cfg.get', Mock(return_value={}))
    reg = app._bot_registry = BotRegistry(str(tmp_path), finish_tracking=app._finish_bot_work,
                                          plugin_manager=app.plugin_manager)
    bot = BotInstance({'appid': 'test', 'secret': 'test'}, str(tmp_path))
    reg._bots['test'] = bot
    logs = bot.log_service
    sql = 'INSERT INTO members (user_id) VALUES (?)'
    assert logs.db_queue(sql, ('pending',))
    saved = logs._transaction
    failed = asyncio.Event()
    loop = asyncio.get_running_loop()

    def offline(*args, **kwargs):
        loop.call_soon_threadsafe(failed.set)
        raise OSError('offline')

    monkeypatch.setattr(logs, '_transaction', offline)
    cleanup = AsyncMock()
    app.plugin_manager.plugins['last'].on_unload_funcs = [(cleanup, True)]
    task = asyncio.create_task(app.shutdown(retry_storage=retry))
    try:
        await asyncio.wait_for(failed.wait(), 2)
        if retry:
            async with asyncio.timeout(1):
                while logs._shutdown_job is not None:
                    await asyncio.sleep(0.005)
            assert not task.done()
        else:
            with pytest.raises(ExceptionGroup) as group:
                await task
            assert isinstance(group.value.exceptions[0], PendingLogWritesError)
        assert reg._stopping['test'] is bot and logs._data_pending == [(sql, ('pending',))]
        cleanup.assert_awaited_once()
        app._module_manager.shutdown.assert_awaited_once()
        app._shared_log.shutdown.assert_awaited_once()
    finally:
        monkeypatch.setattr(logs, '_transaction', saved)
    if retry:
        await asyncio.wait_for(task, 4)
    else:
        await reg.shutdown()
    assert not reg._stopping and not logs._data_pending
    cleanup.assert_awaited_once()
    app._module_manager.shutdown.assert_awaited_once()
    app._shared_log.shutdown.assert_awaited_once()
    with sqlite3.connect(tmp_path / 'test' / 'data.db') as db:
        assert db.execute('SELECT user_id FROM members').fetchall() == [('pending',)]


@pytest.mark.parametrize('interval', [1, 5, 10, 20])
async def test_periodic_users_register_only_once_per_hour(monkeypatch, interval):
    handler = event.EventHandlerMixin()
    handler._init_event_state()
    writes = 0

    def enqueue(*args):
        nonlocal writes
        writes += 1
        return True

    item = SimpleNamespace(bot=SimpleNamespace(log_service=SimpleNamespace(db_queue=enqueue)),
                           appid='app', username='', gid='', is_direct=False, reply_event=None)
    cache = handler._known_users
    monkeypatch.setattr(event, 'time', SimpleNamespace(time=lambda: now))
    for minute in range(60):
        now = 100000 + minute * 60
        for i in range(1000 * interval if minute % interval == 0 else 0):
            item.uid = str((minute * 1000 + i) % 20000)
            await handler._track_user(item)
        await handler._expire_idle_event_caches()
        await rebalance_caches(_FREE, 120, now=minute * 60, budgets=[cache.budget])
    assert writes == len(cache) == 20000
    now += 60
    item.uid = '0'
    await handler._track_user(item)
    assert writes == 20001


async def test_continuous_misses_recover_without_unbounded_scan_growth():
    cache = ExpiringCache(100, adaptive=True)
    cache.budget.capacity = 20
    for minute in range(12):
        for i in range(200):
            key = minute * 200 + i
            assert cache.get(key) is None
            cache.put(key, key, 120)
        await rebalance_caches(_FREE, 120, now=minute * 60, budgets=[cache.budget])
        if minute == 0:
            assert cache.capacity == 20
    assert cache.capacity == 100 and cache.budget.hits == 0


async def test_eviction_samples_survive_intervals_but_are_bounded():
    cache = ExpiringCache(100, adaptive=True)
    budget = cache.budget
    budget.evicted('key')
    for minute in range(20):
        await rebalance_caches(_FREE, 120, now=minute * 60, budgets=[budget])
    budget.miss('key')
    assert budget._reused
    for minute in range(20, 71):
        for i in range(100):
            budget.evicted((minute, i))
        await rebalance_caches(_FREE, 120, now=minute * 60, budgets=[budget])
    assert len(budget._history) <= 480
    budget.miss('key')
    assert not budget._reused


async def test_sync_module_shutdown_does_not_block_loop_or_shared_log(app, tmp_path, monkeypatch):
    manager = app._module_manager = ModuleManager(tmp_path / 'modules', app.hook_manager)
    name = 'sync_probe'
    folder = tmp_path / 'modules' / name
    folder.mkdir(parents=True)
    (folder / 'main.py').write_text('def setup(ctx): pass', encoding='utf-8')
    manager.discover()
    assert await manager.enable(name, _skip_deps=True, _persist=False)
    release, started = threading.Event(), threading.Event()

    def blocking():
        started.set()
        release.wait(3)

    manager.get_module(name).teardown = blocking
    monkeypatch.setattr('core.module.manager._SHUTDOWN_TIMEOUT', 0.05)
    try:
        async with asyncio.timeout(1):
            await app.shutdown()
        assert started.is_set() and not manager.is_enabled(name)
        app._shared_log.shutdown.assert_awaited_once()
    finally:
        release.set()


async def test_lingering_module_cleanup_releases_lock_before_next_module(app, tmp_path, monkeypatch):
    monkeypatch.setattr('core.module.manager._SHUTDOWN_TIMEOUT', 0.05)
    manager = app._module_manager = ModuleManager(tmp_path / 'modules', app.hook_manager)
    for name in ('a_slow', 'b_normal'):
        directory = tmp_path / 'modules' / name
        directory.mkdir(parents=True)
        (directory / 'main.py').write_text('def setup(ctx): pass', encoding='utf-8')
    manager.discover()
    for name in ('a_slow', 'b_normal'):
        assert await manager.enable(name, _skip_deps=True)
    cancelled, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def slow():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
            await release.wait()
            finished.set()

    manager.get_module('a_slow').teardown = slow
    next_hook = manager.get_module('b_normal').teardown = AsyncMock()
    try:
        await asyncio.wait_for(app.shutdown(), 1)
        assert cancelled.is_set() and not finished.is_set()
        next_hook.assert_awaited_once()
        for name in ('a_slow', 'b_normal'):
            assert not manager._modules[name].lock.locked()
            assert not manager.is_enabled(name) and manager.is_module_enabled_persist(name)
            assert manager.get_context(name) is manager.get_module(name) is None
        app._shared_log.shutdown.assert_awaited_once()
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), 1)
    await manager.shutdown()
    next_hook.assert_awaited_once()


async def test_webhook_releases_on_third_drain_unloads_plugins_once(app, tmp_path, monkeypatch):
    monkeypatch.setattr('core.server.webhook._DRAIN_TIMEOUT', 0.015)
    reg = app._bot_registry = BotRegistry(str(tmp_path), finish_tracking=app._finish_bot_work,
                                          plugin_manager=app.plugin_manager)
    order = []
    reg._bots['a'] = SimpleNamespace(appid='a', sender=None, ws_client=None,
                                     stop=AsyncMock(side_effect=lambda: order.append('bot')))
    calls = []
    started = asyncio.Event()

    async def handler():
        started.set()
        while len(calls) < 3:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                calls.append('cancel')
        order.append('drained')

    task = asyncio.create_task(handler())
    reg.webhook._pending['a', False] = {task}
    task.add_done_callback(lambda t: reg.webhook._finished(('a', False), None, t))
    await started.wait()
    for name, info in app.plugin_manager.plugins.items():
        info.on_unload_funcs = [(AsyncMock(side_effect=lambda n=name: order.append(n)), True)]
    app._module_manager.shutdown.side_effect = lambda: order.append('module')
    try:
        await asyncio.wait_for(app.shutdown(), 2)
    finally:
        while not task.done():
            task.cancel()
            await asyncio.sleep(0)
    assert len(calls) == 3 and order[:3] == ['drained', 'last', 'first']
    assert sorted(order[3:]) == ['bot', 'module']
    assert not app.plugin_manager.plugins and not reg._stopping
    app._shared_log.shutdown.assert_awaited_once()


@pytest.mark.parametrize('retry,spill', [(True, False), (False, False), (False, True)])
async def test_tracking_failure_releases_peers_and_keeps_unsaved_data(app, tmp_path, monkeypatch, retry, spill):
    monkeypatch.setattr('core.bot.instance.cfg.get', Mock(return_value={}))
    reg = app._bot_registry = BotRegistry(str(tmp_path), finish_tracking=app._finish_bot_work,
                                          plugin_manager=app.plugin_manager)
    closed = asyncio.Event()
    healthy = reg._bots['ok'] = SimpleNamespace(appid='ok', sender=None, ws_client=None, stop=AsyncMock(side_effect=closed.set))
    bot = reg._bots['test'] = BotInstance({'appid': 'test', 'secret': 'test'}, str(tmp_path))
    logs = bot.log_service
    saved = logs._transaction
    failed = asyncio.Event()
    loop = asyncio.get_running_loop()
    attempts = []

    def offline(*args, **kwargs):
        attempts.append(1)
        if len(attempts) >= (1 if spill else 2):
            loop.call_soon_threadsafe(failed.set)
        raise OSError('offline')

    monkeypatch.setattr(logs, '_transaction', offline)
    logs._data_write_queue.maxsize = 1
    assert logs.db_queue('INSERT INTO members(user_id) VALUES (?)', ('queued',))
    assert logs._data_write_queue.full()
    cleanup = AsyncMock()
    app.plugin_manager.plugins['last'].on_unload_funcs = [(cleanup, True)]
    if spill:
        monkeypatch.setattr(event, '_TRACK_QUEUE_MAX', 0)
    msg = SimpleNamespace(user_id='pending', username='name', group_id='', is_group=False, member_role='',
                          event_type=event.GROUP_MESSAGE_CREATE, is_direct=False)
    receipt = app._enqueue_track(bot, msg, bot.appid)
    if spill:
        ingress = asyncio.create_task(receipt)
        reg.webhook._pending['test', False] = {ingress}
        ingress.add_done_callback(lambda t: reg.webhook._finished(('test', False), None, t))
    await asyncio.wait_for(failed.wait(), 2)
    task = asyncio.create_task(app.shutdown(retry_storage=retry))
    try:
        await asyncio.wait_for(closed.wait(), 1)
        if retry:
            async with asyncio.timeout(1):
                # 一次正常尝试和一次停机尝试都经历直接写、暂存写两个失败。
                while len(attempts) < 4 or not app._shared_log.shutdown.await_count:
                    await asyncio.sleep(0.005)
            assert not task.done()
        else:
            with pytest.raises(ExceptionGroup) as errors:
                await asyncio.wait_for(asyncio.shield(task), 1)
            assert isinstance(errors.value.exceptions[0], PendingLogWritesError)
        assert reg._stopping == {'test': bot}
        assert not app._track_workers and not app._track_jobs and not app._track_waiting
        cleanup.assert_awaited_once()
        app._module_manager.shutdown.assert_awaited_once()
        app._shared_log.shutdown.assert_awaited_once()
    finally:
        monkeypatch.setattr(logs, '_transaction', saved)
        if not task.done():
            await asyncio.wait_for(task, 5)
    if not retry:
        await reg.shutdown()
    assert not reg._stopping and not app._track_disk_workers
    healthy.stop.assert_awaited_once()
    cleanup.assert_awaited_once()
    with sqlite3.connect(tmp_path / 'test' / 'data.db') as db:
        assert db.execute('SELECT user_id FROM members').fetchall() == [('queued',)]
        users = db.execute('SELECT user_id, name FROM users').fetchall()
        backlog = db.execute('SELECT uid, username FROM track_overflow').fetchall()
        assert users + backlog == [('pending', 'name')]
        if not spill:
            assert users
    if spill:
        # 重新打开同一数据目录，在新实例上完成回灌，不依赖停机期间重新创建消费者。
        restarted = BotInstance({'appid': 'test', 'secret': 'test'}, str(tmp_path))
        tracker = event.EventHandlerMixin()
        tracker._init_event_state()
        try:
            await tracker._recover_bot_tracking(restarted)
            await asyncio.wait_for(tracker._track_disk_workers['test'], 2)
            assert not await restarted.log_service.read_track_overflow(count=True)
            assert await restarted.log_service.db_fetch_value('SELECT name FROM users WHERE user_id=?', ('pending',)) == 'name'
        finally:
            await tracker._finish_bot_tracking(restarted)
            await restarted.stop()


async def test_deferred_tracking_retries_only_unconfirmed_rows_without_plugins(app, tmp_path, monkeypatch):
    monkeypatch.setattr(event, '_TRACK_WORKERS', 1)
    app.plugin_manager._plugins.clear()
    reg = app._bot_registry = BotRegistry(str(tmp_path), finish_tracking=app._finish_bot_work)
    offline = asyncio.Event()
    accepted = []
    attempts = []
    limit = 0

    async def write(sql, params):
        attempts.append(params[0])
        if len(accepted) >= limit:
            offline.set()
            raise OSError('offline')
        accepted.append(params[0])

    logs = SimpleNamespace(db_queue=lambda *_: False, db_execute=write, db_execute_ops=AsyncMock(side_effect=OSError('busy')))
    bot = reg._bots['a'] = SimpleNamespace(appid='a', sender=None, ws_client=None, stop=AsyncMock(), log_service=logs)
    keys = [str(i) for i in range(50)]
    for uid in keys:
        msg = SimpleNamespace(user_id=uid, username='name', group_id='', is_group=False, member_role='',
                              event_type=event.GROUP_MESSAGE_CREATE, is_direct=False)
        app._enqueue_track(bot, msg, 'a')
    await asyncio.wait_for(offline.wait(), 1)
    with pytest.raises(ExceptionGroup) as failure:
        await asyncio.wait_for(app.shutdown(), 1)
    assert isinstance(failure.value.exceptions[0], PendingLogWritesError)
    assert attempts == ['0', '0'] and not app._track_workers
    assert not app._track_deferred and not app._track_jobs and not app._track_idle
    bot.stop.assert_not_awaited()
    limit = 25
    with pytest.raises(PendingLogWritesError):
        await reg.shutdown()
    assert accepted == keys[:25]
    bot.stop.assert_not_awaited()
    limit = 50
    await reg.shutdown()
    assert accepted == keys and not reg._tracking_flushes and not app._known_users
    bot.stop.assert_awaited_once()


async def test_tracking_burst_protection_ends_when_idle_and_yields_to_memory_pressure():
    for pressure in (False, True):
        cache = event._TrackingCache(100, 224, ttl=3600)
        for i in range(80):
            event._remember_expiry(cache, i, 3600, now=0)
        for minute in range(30):
            await rebalance_caches(_FREE, 120, now=minute * 60, budgets=[cache.budget])
        assert len(cache) == 80 and cache.budget.capacity == 100
        if pressure:
            # 新一轮访问不妨碍内存高危时立即缩容。
            for i in range(80):
                cache.touch(i)
            await rebalance_caches((_FREE[0], 128 * 1024**2), 120, now=30 * 60, budgets=[cache.budget])
        else:
            for minute in range(30, 33):
                await rebalance_caches(_FREE, 120, now=minute * 60, budgets=[cache.budget])
        assert len(cache) == cache.budget.capacity == 50


async def test_failed_drain_does_not_unload_while_dispatch_still_running(app, tmp_path):
    reg = app._bot_registry = BotRegistry(str(tmp_path), finish_tracking=app._finish_bot_work,
                                          plugin_manager=app.plugin_manager)
    bot = reg._bots['a'] = SimpleNamespace(appid='a', sender=None, ws_client=None, stop=AsyncMock())
    other = reg._bots['b'] = SimpleNamespace(appid='b', sender=None, ws_client=None, stop=AsyncMock())
    saved = reg.webhook.drain

    async def drain(appid=None, **kwargs):
        if appid != 'b':
            raise RuntimeError('active')
        await saved(appid, **kwargs)

    reg.webhook.drain = drain
    unload = AsyncMock()
    app.plugin_manager.plugins['first'].on_unload_funcs = [(unload, True)]
    with pytest.raises(ExceptionGroup, match='关闭未完成'):
        await app.shutdown()
    assert not app._track_stopped and reg.get('a') is bot
    bot.stop.assert_not_awaited()
    other.stop.assert_awaited_once()
    unload.assert_not_awaited()
    reg.webhook.drain = saved
    await app.shutdown()
    bot.stop.assert_awaited_once()
    other.stop.assert_awaited_once()
    unload.assert_awaited_once()
    assert not app.plugin_manager.plugins


async def test_tracking_recovers_after_pressure_between_bursts():
    cache = event._TrackingCache(100, 224, ttl=3600)
    low = (_FREE[0], 128 * 1024**2)
    for minute in range(3):
        await rebalance_caches(low, 120, now=minute * 60, budgets=[cache.budget])
    assert cache.budget.capacity == 12
    misses = []
    for minute in range(5, 65):
        if minute % 5 == 0:
            for i in range(5):
                key = (minute + i) % 20
                if key in cache:
                    cache.touch(key)
                else:
                    misses.append(minute)
                    event._remember_expiry(cache, key, 3600, now=minute * 60)
        await rebalance_caches(_FREE, 120, now=minute * 60, budgets=[cache.budget])
    assert len(cache) == 20 and max(misses) <= 40
    assert len(cache.budget._activity) <= 30


async def test_failed_welcome_registration_is_retried_without_duplicate_reply(app, tmp_path, monkeypatch):
    monkeypatch.setattr('core.bot.event.cfg.get_bot_setting', lambda *args: True)
    reg = app._bot_registry = BotRegistry(str(tmp_path), finish_tracking=app._finish_bot_work)
    failed = asyncio.Event()

    async def register(uid, name):
        failed.set()
        raise OSError('database unavailable')

    logs = SimpleNamespace(register_user_for_welcome=register, db_execute_ops=AsyncMock(side_effect=OSError('offline')))
    sender = SimpleNamespace(reply=AsyncMock())
    bot = reg._bots['a'] = SimpleNamespace(appid='a', sender=sender, ws_client=None, stop=AsyncMock(), log_service=logs)
    msg = SimpleNamespace(user_id='new', username='name', group_id='', is_group=False, member_role='',
                          event_type='C2C_MESSAGE_CREATE', is_direct=False)
    app._enqueue_track(bot, msg, 'a')
    await asyncio.wait_for(failed.wait(), 1)
    with pytest.raises(ExceptionGroup) as failure:
        await asyncio.wait_for(app.shutdown(), 1)
    assert isinstance(failure.value.exceptions[0], PendingLogWritesError)
    sender.reply.assert_not_awaited()
    logs.register_user_for_welcome = AsyncMock(return_value=1)
    await reg.shutdown()
    await reg.shutdown()
    logs.register_user_for_welcome.assert_awaited_once_with('new', 'name')
    sender.reply.assert_awaited_once()


async def test_concurrent_shutdown_waits_for_plugin_and_closes_dependencies_once(app, tmp_path):
    reg = app._bot_registry = BotRegistry(str(tmp_path), finish_tracking=app._finish_bot_work, plugin_manager=app.plugin_manager)
    bot = reg._bots['a'] = SimpleNamespace(appid='a', sender=None, ws_client=None, stop=AsyncMock())
    entered, release = asyncio.Event(), asyncio.Event()

    async def unload():
        entered.set()
        await release.wait()

    app.plugin_manager.plugins['first'].on_unload_funcs = [(unload, True)]
    owner = asyncio.create_task(app.shutdown())
    await asyncio.wait_for(entered.wait(), 1)
    waiters = [asyncio.create_task(app.shutdown()) for _ in range(64)]
    try:
        await asyncio.sleep(0)
        waiters[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiters[0]
        await asyncio.sleep(0.02)
        assert not any(t.done() for t in [owner, *waiters[1:]])
        bot.stop.assert_not_awaited()
        app._module_manager.shutdown.assert_not_awaited()
        app._shared_log.shutdown.assert_not_awaited()
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(owner, *waiters[1:]), 2)
    await app.shutdown()
    bot.stop.assert_awaited_once()
    app._module_manager.shutdown.assert_awaited_once()
    app._shared_log.shutdown.assert_awaited_once()


async def test_nonretry_caller_observes_managed_storage_failure(app):
    entered, release = asyncio.Event(), asyncio.Event()

    async def offline():
        entered.set()
        await release.wait()
        raise PendingLogWritesError('disk full')

    app._shared_log.shutdown.side_effect = offline
    owner = asyncio.create_task(app.shutdown(retry_storage=True))
    await asyncio.wait_for(entered.wait(), 1)
    follower = asyncio.create_task(app.shutdown())
    await asyncio.sleep(0)
    release.set()
    try:
        for waiter in (follower, app.shutdown()):
            with pytest.raises(ExceptionGroup) as group:
                await asyncio.wait_for(waiter, 1)
            assert isinstance(group.value.exceptions[0], PendingLogWritesError)
        assert not owner.done()
        app._shared_log.shutdown.assert_awaited_once()
    finally:
        app._shared_log.shutdown.side_effect = None
        await asyncio.wait_for(owner, 4)
    assert app._shared_log.shutdown.await_count == 2
    app._module_manager.shutdown.assert_awaited_once()


async def test_managed_caller_retries_after_one_shot_storage_failure(app):
    entered, release = asyncio.Event(), asyncio.Event()

    async def fail_once():
        entered.set()
        await release.wait()
        raise PendingLogWritesError('offline')

    app._shared_log.shutdown.side_effect = fail_once
    owner = asyncio.create_task(app.shutdown())
    await entered.wait()
    follower = asyncio.create_task(app.shutdown(retry_storage=True))
    await asyncio.sleep(0)
    app._shared_log.shutdown.side_effect = None
    release.set()
    with pytest.raises(ExceptionGroup):
        await owner
    await asyncio.wait_for(follower, 1)
    assert app._shared_log.shutdown.await_count == 2


async def test_module_stop_hook_only_used_for_process_shutdown(app, tmp_path):
    manager = app._module_manager = ModuleManager(tmp_path / 'modules', app.hook_manager)
    directory = tmp_path / 'modules' / 'roles'
    directory.mkdir(parents=True)
    (directory / 'main.py').write_text('def setup(ctx): pass', encoding='utf-8')
    manager.discover()
    for stopping in (False, True):
        assert await manager.enable('roles', _skip_deps=True, _persist=False)
        mod = manager.get_module('roles')
        mod.teardown = AsyncMock()
        mod.teardown_on_shutdown = AsyncMock()
        if stopping:
            await app.shutdown()
            mod.teardown.assert_not_awaited()
            mod.teardown_on_shutdown.assert_awaited_once()
        else:
            await manager.disable('roles', _persist=False)
            mod.teardown.assert_awaited_once()
            mod.teardown_on_shutdown.assert_not_awaited()


async def test_completed_shutdown_does_not_mask_next_lifecycle(app, monkeypatch):
    await app.shutdown()
    assert app._track_stopped and app._track_closing.is_set()
    monkeypatch.setattr('core.application._app', None)
    monkeypatch.setattr('core.bot.manager._bot_manager_ref', None)
    monkeypatch.setattr(asyncio.get_running_loop(), 'set_default_executor', Mock())
    monkeypatch.setattr('core.application.PluginContextExecutor', Mock())
    monkeypatch.setattr('core.application.cfg.init', Mock(side_effect=RuntimeError('stop before loading config')))
    with pytest.raises(RuntimeError, match='stop before loading config'):
        await app.start()
    assert not app._track_stopped and not app._track_closing.is_set()
    app._shared_log = SimpleNamespace(shutdown=AsyncMock())
    await app.shutdown()
    app._shared_log.shutdown.assert_awaited_once()
