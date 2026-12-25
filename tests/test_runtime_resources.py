"""长时间运行、热重载和停机时，框架不应保留已结束的工作。"""

import asyncio
import gc
import logging
import runpy
import sys
import time
import weakref
from contextlib import nullcontext
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web

from core import application
from core.base import console, logger
from core.base.config import cfg
from core.bot import event as bot_event
from core.message._http import _error_details
from core.message.event import GUILD_UPDATE, Event
from core.message.sender import MessageSender
from core.module.manager import ModuleManager
from core.plugin import web_pages
from core.plugin.manager import PluginManager
from core.services.health_watch import HealthWatchService


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, '__dict__', {'_ready': False})
    cfg.init(tmp_path)
    monkeypatch.setattr(web_pages, '_registry', {})
    monkeypatch.setattr(web_pages, '_routes', {})
    instance = application.Application()
    monkeypatch.setattr(application, '_app', instance)
    instance._plugin_manager = PluginManager(tmp_path / 'plugins')
    return instance


_PLUGIN = """
from core.base.config import cfg
from core.module.hook import get_hook_manager
from core.plugin.web_pages import register_page, register_route
from core.plugin.decorators import handler

@handler('probe')
async def callback(*args):
    pass

def changed(data):
    pass

cfg.on_change('probe', changed)
hooks = get_hook_manager()
hooks.register('probe', callback, owner='same')
hooks.connection_status.subscribe(callback)
hooks.group_lifecycle.subscribe(callback)
register_page('probe', 'probe', html='<p>ok</p>')
register_route('GET', '/api/ext/probe', callback)
"""


@pytest.mark.parametrize('filename', ['main.py', 'sample.py'])
async def test_reload_and_shutdown_release_callbacks(tmp_path, app, filename):
    directory = tmp_path / 'plugins' / 'lifetime_probe'
    directory.mkdir(parents=True)
    (directory / filename).write_text(_PLUGIN, encoding='utf-8')
    hooks = app.hook_manager
    framework = Mock()
    hooks.register('probe', framework, owner='same')
    cfg.on_change('probe', framework)
    old = []
    for _ in range(5):
        assert await app.plugin_manager.reload(directory.name)
        old.append(weakref.ref(app.plugin_manager.plugins[directory.name].module.callback))
        assert len(hooks._get_sorted('probe')) == len(cfg._callbacks['probe']) == 2
        assert len(hooks.group_lifecycle._subscriptions) == len(hooks.connection_status._subscriptions) == 1
        assert '_scope' not in web_pages.get_pages()[0]
    await app.shutdown()
    gc.collect()
    assert all(ref() is None for ref in old)
    assert not hooks.group_lifecycle._subscriptions and not hooks.connection_status._subscriptions
    assert not web_pages.get_pages() and not web_pages.get_routes()
    assert not app.plugin_manager.handler_count
    assert hooks._get_sorted('probe')[0][2] is framework
    assert cfg._callbacks['probe'] == [(framework, None)]


@pytest.mark.parametrize('filename', ['main.py', 'watch.py'])
async def test_plugin_context_hooks_follow_binding_reload_and_unload(tmp_path, app, filename):
    directory = tmp_path / 'plugins' / 'watcher'
    directory.mkdir(parents=True)
    (directory / filename).write_text("""
from core.plugin.context import ctx
seen = []

@ctx.hook('before_event', priority=10)
def prepare(event):
    seen.append(('before', event.appid))
    if event.content != 'block':
        return event

@ctx.hook('after_event')
async def done(event):
    seen.append(('after', event.appid))
""", encoding='utf-8')
    manager = app.plugin_manager
    manager.set_plugin_bots({'watcher': ['first'], 'watcher/watch': ['second']})
    allowed = 'first' if filename == 'main.py' else 'second'
    bot = SimpleNamespace(log_service=Mock(), name='demo')
    app.get_bot = lambda _: bot
    try:
        assert await manager.reload('watcher', strict=True)
        info = manager.plugins['watcher']
        assert not info.handlers and not info.error
        assert info.module.prepare is not None and info.module.done is not None
        for appid in ('first', 'second'):
            await app._on_event(Event.from_websocket(appid, {'t': GUILD_UPDATE}))
        assert info.module.seen == [('before', allowed), ('after', allowed)]

        manager.set_plugin_bots({'watcher': ['third']})
        blocked = Event.from_websocket('third', {'t': GUILD_UPDATE})
        blocked.content = 'block'
        await app._on_event(blocked)
        assert bot.log_service.add_sync.call_count == 2
        assert info.module.seen[-2:] == [('before', 'third'), ('after', 'third')]
        manager.disable_plugin('watcher')
        await app._on_event(blocked)
        assert len(info.module.seen) == 4
        manager.enable_plugin('watcher')
        await app._on_event(blocked)
        assert len(info.module.seen) == 6
        assert await manager.reload('watcher', strict=True)
        await app._on_event(blocked)
        assert len(info.module.seen) == 6
        assert manager.plugins['watcher'].module.seen == [('before', 'third'), ('after', 'third')]
    finally:
        await manager.unload('watcher')
    assert not app.hook_manager.has('before_event') and not app.hook_manager.has('after_event')


async def test_plugin_module_shared_hooks_and_independent_cleanup(tmp_path, app):
    for root in ('plugins', 'modules'):
        (tmp_path / root / 'same').mkdir(parents=True)
    (tmp_path / 'modules/same/main.py').write_text("""
def setup(ctx):
    ctx.register_hook('probe', lambda value: value + 'M')
""", encoding='utf-8')
    (tmp_path / 'plugins/same/main.py').write_text("""
from core.plugin.context import ctx
@ctx.hook('probe', priority=20)
async def change(value):
    return value + 'P'
seen = []
ctx.register_hook('record', seen.append)
""", encoding='utf-8')
    modules = ModuleManager(tmp_path / 'modules', app.hook_manager)
    modules.discover()
    assert await modules.enable('same')
    try:
        assert await app.plugin_manager.reload('same', strict=True)
        plugin = app.plugin_manager.plugins['same']
        assert await plugin.ctx.pipeline('probe', '') == 'PM'
        await plugin.ctx.emit('record', 'ok')
        assert plugin.module.seen == ['ok']
        assert await modules.disable('same')
        assert await plugin.ctx.pipeline('probe', '') == 'P'
    finally:
        await modules.shutdown()
        await app.plugin_manager.unload('same')
    assert not app.hook_manager.has('probe') and not app.hook_manager.has('record')


async def test_plugin_hook_respects_disabled_submodule_and_import_failure(tmp_path, app):
    directory = tmp_path / 'plugins' / 'hook_package'
    directory.mkdir(parents=True)
    entry = directory / 'main.py'
    entry.write_text('from . import observer\n', encoding='utf-8')
    (directory / 'observer.py').write_text("""
from core.plugin.context import ctx
@ctx.hook('probe')
def observe(items):
    items.append(1)
""", encoding='utf-8')
    manager = app.plugin_manager
    manager.disable_plugin('hook_package/observer')
    try:
        assert await manager.reload(directory.name, strict=True)
        items = []
        await app.hook_manager.emit('probe', items)
        assert items == []
        manager.enable_plugin('hook_package/observer')
        await app.hook_manager.emit('probe', items)
        assert items == [1]
        entry.write_text("from . import observer\nraise ValueError('broken')\n", encoding='utf-8')
        with pytest.raises(ValueError, match='broken'):
            await manager.reload(directory.name, strict=True)
        assert not app.hook_manager.has('probe')
    finally:
        await manager.unload(directory.name)


async def test_failed_file_does_not_leak_or_remove_siblings(tmp_path, app):
    directory = tmp_path / 'plugins' / 'partial_probe'
    directory.mkdir(parents=True)
    (directory / 'a.py').write_text(_PLUGIN, encoding='utf-8')
    (directory / 'b.py').write_text(_PLUGIN.replace('probe', 'other') + 'raise ValueError()', encoding='utf-8')
    assert await app.plugin_manager.reload(directory.name)
    assert 'plugins.partial_probe.b' not in sys.modules
    assert [page['key'] for page in web_pages.get_pages()] == ['probe']
    assert [entry['path'] for entry in web_pages.get_routes()] == ['/api/ext/probe']
    assert 'other' not in cfg._callbacks and not app.hook_manager.has('other')
    await app.plugin_manager.unload(directory.name)
    assert not cfg._callbacks and not app.hook_manager.has('probe')


async def test_module_cancelled_teardown_drops_import_and_hook(tmp_path, app):
    directory = tmp_path / 'modules' / 'lifetime_module'
    directory.mkdir(parents=True)
    (directory / 'main.py').write_text("""
import asyncio
def setup(ctx):
    ctx.register_hook('probe', lambda: None)
async def teardown():
    raise asyncio.CancelledError
""", encoding='utf-8')
    manager = ModuleManager(directory.parent, app.hook_manager)
    manager.discover()
    assert await manager.enable(directory.name, _skip_deps=True, _persist=False)
    with pytest.raises(asyncio.CancelledError):
        await manager.disable(directory.name, _persist=False)
    assert not manager.is_enabled(directory.name)
    assert manager.get_module(directory.name) is None
    assert not app.hook_manager.has('probe')
    assert 'modules.lifetime_module' not in sys.modules


async def test_auto_recall_keeps_only_original_target_and_stops_on_close():
    class Target:
        recall_endpoint = '/v2/groups/first/messages/{message_id}'
        _reply_plugin_name = 'original'

    sent = []
    sender = MessageSender(SimpleNamespace(appid='1'))

    async def delete(path):
        sent.append((path, _error_details.get()['payload']['handler']))
        return True, {}

    sender.delete = delete
    event = Target()
    ref = weakref.ref(event)
    sender._maybe_auto_recall(event, {'id': '1'}, 0.001)
    event.recall_endpoint = ''
    event._reply_plugin_name = ''
    del event
    gc.collect()
    assert ref() is None
    await asyncio.gather(*sender._recall_tasks)
    assert sent == [('/v2/groups/first/messages/1', 'original')]
    sender._maybe_auto_recall(Target(), {'id': '2'}, 600)
    pending = tuple(sender._recall_tasks)
    await sender.close()
    assert pending and all(task.cancelled() for task in pending)
    assert len(sent) == 1


async def test_idle_expiry_drains_in_batches_and_preserves_live_ids(app):
    expired = time.time() - 1
    active = time.time() + 300
    dedup = app._dedup['bot'] = bot_event._EventDedup()
    app._dedup['idle'] = bot_event._EventDedup()
    app._dedup['idle']._seen['old'] = expired
    caches = [app._known_users, app._track_recent, app._full_access_cache, dedup._seen]
    for cache in caches:
        cache.update(dict.fromkeys(range(10_000), expired))
        cache['live'] = active
    service = HealthWatchService(app, interval=0.001)
    service.start()
    try:
        async with asyncio.timeout(2):
            while not service._ticks:
                await asyncio.sleep(0.001)
        assert all(cache == {'live': active} for cache in caches)
        assert 'idle' not in app._dedup
        assert dedup.is_dup('live')
    finally:
        service.stop()


@pytest.mark.skipif(sys.implementation.name != 'cpython', reason='CPython 字典分配策略')
async def test_idle_expiry_compacts_sparse_dict(app):
    dedup = app._dedup['bot'] = bot_event._EventDedup()
    dedup._seen.update(dict.fromkeys(range(100_000), time.time() - 1))
    assert not dedup.is_dup('valid')
    old_size = sys.getsizeof(dedup._seen)
    await app._expire_idle_event_caches()
    assert list(dedup._seen) == ['valid'] and dedup.is_dup('valid')
    assert sys.getsizeof(dedup._seen) < old_size // 10


def test_retry_notice_only_evicts_expired_sessions(monkeypatch):
    source = Path(__file__).resolve().parents[1] / 'plugins/system/app/_reply.py'
    allow = runpy.run_path(str(source))['_allow_retry_notice']

    event = SimpleNamespace(appid='a', chat_type='group', chat_id='g', user_id='u1')
    monkeypatch.setitem(allow.__globals__, 'monotonic', Mock(side_effect=[0, 2, 9, 10, 11, 12]))
    assert allow(event)
    event.user_id = 'u2'
    assert allow(event)
    event.user_id = 'u1'
    assert not allow(event)
    assert allow(event)
    event.user_id = 'u2'
    assert not allow(event)
    assert allow(event)
    assert len(allow.__globals__['_retry_notice_times']) == 2


async def test_legacy_sdk_unload_hook_does_not_interrupt_shutdown(app):
    from core.plugin.context import PluginInfo

    plugin = PluginInfo('sdk_probe', '')
    stop = AsyncMock()
    plugin.on_unload_funcs = [(stop, True)]
    app.plugin_manager._plugins[plugin.name] = plugin
    await app.shutdown()
    stop.assert_awaited_once()
    assert not app.plugin_manager.plugins


async def test_module_shutdown_continues_after_timeout(tmp_path, app, monkeypatch):
    monkeypatch.setattr('core.module.manager._SHUTDOWN_TIMEOUT', 0.02)
    manager = app._module_manager = ModuleManager(tmp_path / 'modules', app.hook_manager)
    for name in ('a_slow', 'b_probe'):
        directory = tmp_path / 'modules' / name
        directory.mkdir(parents=True)
        (directory / 'main.py').write_text('def setup(ctx): pass', encoding='utf-8')
    manager.discover()
    for name in ('a_slow', 'b_probe'):
        assert await manager.enable(name, _skip_deps=True, _persist=False)
    order = []

    async def slow():
        order.append('slow')
        await asyncio.Event().wait()

    manager.get_module('a_slow').teardown = slow
    manager.get_module('b_probe').teardown = lambda: order.append('probe')
    await asyncio.wait_for(app.shutdown(), timeout=2)
    assert order == ['slow', 'probe']
    assert not manager.is_enabled('a_slow') and not manager.is_enabled('b_probe')


async def test_shutdown_continues_after_stuck_plugin(tmp_path, app, monkeypatch):
    monkeypatch.setattr('core.plugin._loader._SHUTDOWN_HOOK_TIMEOUT', 0.02)
    for name in ('first_probe', 'stuck_probe'):
        directory = tmp_path / 'plugins' / name
        directory.mkdir(parents=True)
        code = _PLUGIN.replace('probe', name)
        if name == 'stuck_probe':
            code += """
import asyncio
from core.plugin.decorators import on_unload
@on_unload
async def wait_forever():
    await asyncio.Event().wait()

@on_unload
async def mark_cleanup():
    cfg._cleanup_finished = True
"""
        (directory / 'main.py').write_text(code, encoding='utf-8')
        assert await app.plugin_manager.reload(name)
    app._ensure_track_workers()
    app._known_users['user'] = time.time() + 3600
    await asyncio.wait_for(app.shutdown(), timeout=2)
    assert cfg._cleanup_finished
    assert not app._track_workers and not app._known_users
    assert not app.plugin_manager.plugins and not cfg._callbacks
    assert application.get_app() is None


async def test_shutdown_keeps_modules_alive_until_plugin_cleanup(tmp_path, app, monkeypatch):
    directory = tmp_path / 'plugins' / 'probe'
    directory.mkdir(parents=True)
    (directory / 'main.py').write_text(_PLUGIN, encoding='utf-8')
    assert await app.plugin_manager.reload('probe')
    order = []
    original_wait = asyncio.wait

    async def expire_grace(tasks, **kwargs):
        if kwargs.get('timeout') == 3:
            return set(), set(tasks)
        return await original_wait(tasks, **kwargs)

    async def plugin_cleanup():
        await asyncio.sleep(0)
        order.append('plugin')

    app.plugin_manager.plugins['probe'].on_unload_funcs.append((plugin_cleanup, True, 'main.py'))
    app._module_manager = SimpleNamespace(shutdown=AsyncMock(side_effect=lambda: order.append('module')))
    monkeypatch.setattr(asyncio, 'wait', expire_grace)
    await app.shutdown()
    assert order == ['plugin', 'module']


def test_tracking_capacity_and_weak_group_locks(app):
    for i in range(3000):
        bot_event._remember_expiry(app._known_users, i, 60, capacity=2500)
        assert len(app._known_users) <= 2500
    assert 2999 in app._known_users and 0 not in app._known_users
    lock = app._group_lock('g')
    assert lock is app._group_lock('g')
    del lock
    gc.collect()
    assert not app._group_locks


def test_console_bounds_partial_lines_without_changing_stdout(monkeypatch):
    from collections import deque

    monkeypatch.setattr(console, '_lines', deque(maxlen=console.MAX_LINES))
    monkeypatch.setattr(console, '_callbacks', [])
    raw = StringIO()
    stream = console._Tee(raw, 'stdout')
    chunk = 'x' * 8192
    for _ in range(50):
        stream.write(chunk)
    assert len(stream._buf) <= console.MAX_LINE_CHARS + 1
    stream.write('\nnext\r\nend')
    assert raw.getvalue() == chunk * 50 + '\nnext\r\nend'
    line, following = console.get_lines()
    assert len(line['content']) == console.MAX_LINE_CHARS
    assert line['content'].endswith('（已截断）')
    assert following['content'] == 'next'
    stream.write('\n' + 'line\n' * 5000)
    assert len(console.get_lines()) == console.MAX_LINES


async def test_panel_cleanup_unregisters_logging(tmp_path, app, monkeypatch):
    from web import setup

    monkeypatch.setattr(setup._auth, 'init', Mock())
    monkeypatch.setattr(setup._panel_api, 'set_context', Mock())
    monkeypatch.setattr(console, 'install', Mock())
    monkeypatch.setattr(console, '_callbacks', [])
    panel_logger = logging.getLogger('ElainaBot')
    before_handlers = list(panel_logger.handlers)
    before_callbacks = list(logger._error_callbacks)
    for _ in range(2):
        panel = web.Application()
        setup.setup_web(panel, app, str(tmp_path))
        runner = web.AppRunner(panel)
        await runner.setup()
        try:
            assert len(panel_logger.handlers) == len(before_handlers) + 1
            assert isinstance(panel_logger.handlers[-1], setup._WebPanelLogHandler)
            assert len(logger._error_callbacks) == len(before_callbacks) + 1
        finally:
            await runner.cleanup()
        # Python 3.13.18 的 removeHandler 会替换列表，清理后需重新读取。
        assert panel_logger.handlers == before_handlers
        assert logger._error_callbacks == before_callbacks


@pytest.mark.parametrize('shutdown', [False, True])
async def test_sse_slow_write_or_shutdown_releases_stream(monkeypatch, shutdown):
    from web import ws

    broadcast = ws.WSBroadcast()
    monkeypatch.setattr(ws, '_broadcast', broadcast)
    monkeypatch.setattr(ws, '_WS_SEND_TIMEOUT', 10 if shutdown else 0.02)
    monkeypatch.setattr(ws.auth, 'validate_token', lambda _: True)
    monkeypatch.setattr(ws.auth, 'is_same_origin', lambda _: True)
    monkeypatch.setattr(ws.auth, 'watch_session', lambda *_: nullcontext(True))
    started = asyncio.Event()

    async def slow_write(_chunk):
        started.set()
        await asyncio.Event().wait()

    response = SimpleNamespace(headers={}, prepare=AsyncMock(), write=slow_write)
    monkeypatch.setattr(web, 'StreamResponse', lambda: response)
    async with asyncio.timeout(2):
        stream = asyncio.create_task(ws.handle_sse(object()))
        await started.wait()
        assert broadcast.has_clients()
        if shutdown:
            broadcast.shutdown()
        await stream
    assert not broadcast.has_clients() and not broadcast._sse_tasks


async def test_stats_cache_bounded_and_concurrent_misses_coalesce(monkeypatch):
    from core.base.cache import ExpiringCache
    from web.tools._stats import statistics

    cache = ExpiringCache(4)
    monkeypatch.setattr(statistics, '_cache', cache)
    gather = Mock(side_effect=lambda key: {'key': key})
    await asyncio.gather(*(statistics._query_cached(gather, 'same') for _ in range(20)))
    assert gather.call_count == 1
    for i in range(20):
        assert await statistics._query_cached(gather, i) == {'key': i}
    assert not statistics._inflight and len(cache._entries) == 4
    cache.clear()
    assert not cache._entries and cache._weight == 0
