"""可选的跨仓库回归。将 ci-assets/tests 覆盖到框架后显式运行 pytest tests/external_resources.py。

默认从框架同级目录寻找模块和插件源码。也可使用 ELAINA_MODULES_DIR、
ELAINA_LENGXI_DIR 和 ELAINA_PLUGINS_DIR 指定本地源码位置。全部使用临时数据。
"""

import asyncio
import gc
import importlib
import importlib.util
import os
import re
import shutil
import sys
import types
import weakref
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from core import application
from core.base.config import cfg
from core.module.manager import ModuleContext, ModuleManager
from core.plugin.manager import PluginManager
from core.plugin.web_pages import get_pages


def _repo(env, name):
    path = Path(os.getenv(env) or Path(__file__).resolve().parents[2] / name)
    if not path.is_dir():
        pytest.skip(f'缺少本地仓库 {name}')
    return path


def _package(monkeypatch, name, path):
    pkg = types.ModuleType(name)
    pkg.__path__ = [str(path)]
    monkeypatch.setitem(sys.modules, name, pkg)
    return pkg


@pytest.fixture
def modules_dir(tmp_path, monkeypatch):
    source = _repo('ELAINA_MODULES_DIR', 'Elainabot_v2-modules')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cfg, '__dict__', {'_ready': False})
    cfg.init(tmp_path)
    _package(monkeypatch, 'modules', source)
    try:
        yield source
    finally:
        for name in ('onebot_adapter', 'sdktool'):
            ModuleManager._forget_imports(name)


async def test_mapper_eviction_and_reopen(modules_dir, tmp_path, monkeypatch):
    from modules.onebot_adapter.actions.get_friend_list import GetFriendListAction
    from modules.onebot_adapter.actions.get_group_list import GetGroupListAction
    from modules.onebot_adapter.lib import id_mapper

    monkeypatch.setattr(id_mapper, '_CACHE_SIZE', 4)
    mapper = id_mapper.IDMapper(str(tmp_path / 'ids.db'))
    ctx = SimpleNamespace(id_mapper=mapper)
    await mapper.open()
    try:
        users = await asyncio.gather(*(mapper.to_qq(str(i)) for i in range(20)))
        group = await mapper.to_qq('0', 'group')
        assert len(mapper._cache_fwd) == len(mapper._cache_rev) == 4
        assert await mapper.to_openid(users[0]) == ('0', 'user')
        await mapper.close()
        await mapper.open()
        assert not mapper._cache_fwd
        friends = await GetFriendListAction(ctx).execute({})
        groups = await GetGroupListAction(ctx).execute({})
        assert {row['user_id'] for row in friends['data']} == set(users)
        assert [row['group_id'] for row in groups['data']] == [group]
        assert await mapper.to_openid_by_type(group, 'user') is None
    finally:
        await mapper.close()


async def test_onebot_reimport_frozen_routes(modules_dir, tmp_path, monkeypatch):
    name = 'onebot_adapter'
    source = modules_dir / name
    folder = tmp_path / 'extensions' / name
    for src in source.rglob('*.py'):
        dest = folder / src.relative_to(source)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    server = web.Application()
    app = application.Application()
    app._http_server = SimpleNamespace(_app=server)
    original = app._on_event
    app._bot_registry = SimpleNamespace(bots={}, _on_event=original, webhook=SimpleNamespace(_on_event=original))
    manager = ModuleManager(folder.parent, app.hook_manager)
    manager.discover()
    config = {'connections': [
        {'type': 'http_server', 'path': '/test-api'},
        {'type': 'ws_server', 'path': '/test-ws'},
        {'type': 'ws_server', 'path': '/', 'name': 'wild'},
    ]}
    monkeypatch.setattr(application, '_app', app)
    monkeypatch.setattr(ModuleContext, 'read_config', lambda self: config)
    monkeypatch.setattr(ModuleContext, 'ensure_config', lambda *args, **kwargs: config)
    client = TestClient(TestServer(server, host='127.0.0.1'))
    try:
        for i in range(4):
            assert await manager.enable(name, _skip_deps=True, _persist=False)
            adapter = weakref.ref(manager.get_module(name)._adapter)
            user = await adapter().id_mapper.to_qq('user')
            group = await adapter().id_mapper.to_qq('group', 'group')
            assert app.hook_manager.has('on_raw_event')
            assert 'onebot-network' in [p['key'] for p in get_pages()]
            if not i:
                await client.start_server()
            async with client.get('/test-api/get_friend_list') as response:
                assert (await response.json())['data'][0]['user_id'] == user
            for path in ('/test-ws', '/test-any'):
                async with client.ws_connect(path) as ws:
                    assert (await ws.receive_json(timeout=2))['meta_event_type'] == 'lifecycle'
                    await ws.send_json({'action': 'get_group_list', 'echo': str(i)})
                    result = await ws.receive_json(timeout=2)
                    assert result['echo'] == str(i) and result['data'][0]['group_id'] == group
            await manager.disable(name, _persist=False)
            assert not app.hook_manager.has('on_raw_event')
            assert app._bot_registry.webhook._on_event == app._bot_registry._on_event == app._on_event == original
            assert 'onebot-network' not in [p['key'] for p in get_pages()]
            async with client.get('/test-api/get_friend_list') as response:
                assert response.status == 404
            await asyncio.sleep(0)
            gc.collect()
            assert adapter() is None
    finally:
        await client.close()
        await manager.shutdown()


async def test_backpressure_and_close(modules_dir):
    from modules.onebot_adapter.lib.task_group import BoundedTasks

    tasks = BoundedTasks(3)
    gate = asyncio.Event()
    for _ in range(3):
        await tasks.submit(gate.wait)
    waiting = asyncio.create_task(tasks.submit(gate.wait))
    await asyncio.sleep(0)
    assert not waiting.done()
    await tasks.close()
    await asyncio.wait_for(waiting, 1)
    assert not tasks._running


async def test_sdk_failed_send_releases_events(modules_dir, tmp_path):
    from modules.sdktool.runtime import _JsonProcess

    process = _JsonProcess(tmp_path, [], {}, None)
    event = SimpleNamespace(raw={'id': 'x'})
    for _ in range(100):
        with pytest.raises(RuntimeError):
            await process.invoke('hello', event, re.match('hi', 'hi'))
        with pytest.raises(RuntimeError):
            await process.invoke_interceptor('interceptor', event)
        with pytest.raises(RuntimeError):
            await process.request('req', {})
    assert not process._active_events and not process._pending


@pytest.mark.skipif(not shutil.which('node'), reason='缺少本地 Node.js')
async def test_node_child_exits_on_plugin_shutdown(modules_dir, tmp_path):
    from modules.sdktool.runtime import SdkToolRuntime

    folder = tmp_path / 'plugins/hello_js'
    folder.mkdir(parents=True)
    for filename in ('main.js', 'elaina-plugin.json'):
        shutil.copyfile(modules_dir / 'sdktool/examples/hello_js' / filename, folder / filename)
    manager = PluginManager(folder.parent)
    runtime = SdkToolRuntime(SimpleNamespace(_root_dir=tmp_path / 'modules/sdktool'))
    try:
        await runtime.attach(manager)
        process = runtime.processes[folder.name]
        child = process.process
        reply = AsyncMock(return_value=True)
        event = SimpleNamespace(content='你好', raw={}, sender=SimpleNamespace(reply=reply))
        await asyncio.wait_for(process.invoke('hello', event, re.match('你好', '你好')), 4)
        reply.assert_awaited_once()
        await manager.unload_all()
        assert child.returncode is not None and not process._requests
    finally:
        await runtime.stop()


async def test_remote_image_size_and_cache():
    root = _repo('ELAINA_LENGXI_DIR', 'elaina-plugins-lengxi')
    spec = importlib.util.spec_from_file_location('renderer_test', root / 'Plugin-GloryOfKings/lib/render.py')
    render = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(render)
    page = {'image': 'https://example.invalid/test.png'}

    class Response:
        status = 200
        content_length = None
        headers = {'Content-Type': 'image/png'}
        chunks = 0

        async def __aenter__(self):
            self.content = self
            return self

        async def __aexit__(self, *args):
            pass

        async def iter_chunked(self, size):
            for _ in range(120):
                self.chunks += 1
                yield b'x' * size

    response = Response()
    session = SimpleNamespace(get=Mock(return_value=response))
    for _ in range(2):
        assert await render._inline_remote_images(page, session=session) == page
    assert response.chunks == 97
    session.get.assert_called_once()
    render.clear_image_cache()
    response.content_length = 10 * 1024 * 1024
    assert await render._inline_remote_images(page, session=session) == page
    assert response.chunks == 97


async def test_rate_limit_keeps_daily_count(monkeypatch, tmp_path):
    root = _repo('ELAINA_PLUGINS_DIR', 'elaina')
    _package(monkeypatch, 'points', root / '伊蕾娜plugins/关注积分/mod')
    shared = _package(monkeypatch, 'points.shared', tmp_path)
    shared._redis = shared.log = None
    try:
        mod = importlib.import_module('points.ratelimit')
        mod._MEM_CAP = 3
        for i in range(10):
            assert (await mod._mem_check(str(i)))[0]
        assert not (await mod._mem_check('0'))[0]
        for _ in range(mod.DAILY_LIMIT):
            assert (await mod._mem_check('test', 0))[0]
        assert not (await mod._mem_check('test', 0))[0]
    finally:
        sys.modules.pop('points.ratelimit', None)


async def test_dynamic_mapper_indices_and_recovery(modules_dir, tmp_path, monkeypatch):
    from modules.onebot_adapter.lib import id_mapper

    from core.base.cache_budget import rebalance_caches

    monkeypatch.setattr(id_mapper, '_CACHE_SIZE', 16)
    mapper = id_mapper.IDMapper(str(tmp_path / 'budget.db'))
    await mapper.open()
    try:
        ids = [await mapper.to_qq(str(i)) for i in range(20)]
        assert await mapper.to_qq('0') == ids[0]
        await rebalance_caches((2 ** 32, 2 ** 31), 80, now=0, budgets=[mapper.budget])
        assert mapper.budget.capacity == 24
        for i, qq in enumerate(ids):
            assert await mapper.to_openid(qq) == (str(i), 'user')
        await rebalance_caches((2 ** 32, 2 ** 28), 80, now=60, budgets=[mapper.budget])
        assert len(mapper._cache_fwd) == len(mapper._cache_rev) == 12
        for key, qq in mapper._cache_fwd.items():
            assert mapper._cache_rev[qq] == key
        assert set(await mapper.list_ids('user')) == set(ids)
        assert await mapper.to_qq('0') == ids[0]
    finally:
        await mapper.close()


async def test_dynamic_economy_preserves_invalidation(monkeypatch, tmp_path):
    root = _repo('ELAINA_PLUGINS_DIR', 'elaina')
    _package(monkeypatch, 'economy_probe', root / 'modules/economy')
    db = _package(monkeypatch, 'economy_probe.db', tmp_path)
    mysql = SimpleNamespace(fetch_one=AsyncMock(return_value=None))
    db.get_mysql = lambda: mysql
    db.get_log_service = db.get_redis = lambda: None
    try:
        points = importlib.import_module('economy_probe.points')
        sponsors = SimpleNamespace(version=1, is_special_user=AsyncMock(return_value=False))
        service = points.PointsService(sponsors, None)
        service.init_database = AsyncMock(return_value=True)
        assert await service.get_user_points('uid') is None
        assert await service.get_user_points('uid') is None
        mysql.fetch_one.assert_awaited_once()
        service.invalidate_points_cache('uid')
        mysql.fetch_one.return_value = {'points': 0}
        values = await asyncio.gather(*(service.get_user_points('uid') for _ in range(10)))
        assert values == [{'points': 0}] * 10
        assert mysql.fetch_one.await_count == 2
        assert not await service.is_sponsor('uid')
        sponsors.version = 2
        sponsors.is_special_user.return_value = True
        assert await service.is_sponsor('uid')
        assert sponsors.is_special_user.await_count == 2

        started, release = asyncio.Event(), asyncio.Event()

        async def old_read(*args):
            started.set()
            await release.wait()
            return {'points': 42}

        mysql.fetch_one.side_effect = old_read
        service.invalidate_points_cache('uid')
        task = asyncio.create_task(service.get_user_points('uid'))
        await started.wait()
        service.invalidate_points_cache('uid')
        release.set()
        await task
        assert service._points_cache.get('uid') is None
        await service.shutdown_reads()
    finally:
        sys.modules.pop('economy_probe.points', None)


async def test_game_room_lookup_survives_cache_loss(monkeypatch, tmp_path):
    root = _repo('ELAINA_PLUGINS_DIR', 'elaina')
    _package(monkeypatch, 'room_probe', root / '伊蕾娜plugins/小游戏娱乐插件/mod')
    db = _package(monkeypatch, 'room_probe.db', tmp_path)
    store = SimpleNamespace(fetch_one=AsyncMock(return_value={'room_id': 'r1'}))
    db.get_redis = lambda: None
    db.get_sqlite = lambda: store
    try:
        rooms = importlib.import_module('room_probe.game_room')
        manager = rooms.GameRoomManager()
        manager.setup = AsyncMock()
        manager.get_room = AsyncMock(return_value={'status': 'playing', 'game_type': 'chess', 'player_id': 'u'})
        await manager.set_user_room('u', 'r1', 'chess')
        assert await manager.get_user_room('u', 'chess') == 'r1'
        store.fetch_one.assert_not_awaited()
        manager._user_rooms_cache.clear()
        assert await manager.get_user_room('u', 'chess') == 'r1'
        store.fetch_one.assert_awaited_once()
        assert await manager.get_user_room('u', 'chess') == 'r1'
        store.fetch_one.assert_awaited_once()
    finally:
        sys.modules.pop('room_probe.game_room', None)
        sys.modules.pop('room_probe.concurrency', None)


async def test_music_empty_result_and_medal_cache(monkeypatch):
    root = _repo('ELAINA_LENGXI_DIR', 'elaina-plugins-lengxi')
    _package(monkeypatch, 'music_probe', root / 'qqmusic/app')
    _package(monkeypatch, 'medal_probe', root / 'Plugin-GloryOfKings/lib')
    try:
        client = importlib.import_module('music_probe.client')
        music = client.QQMusicService(SimpleNamespace(log=Mock()))
        music._search_uncached = AsyncMock(return_value=[])
        await asyncio.gather(*(music.search('keyword') for _ in range(10)))
        music._search_uncached.assert_awaited_once()
        music.search_cache.expire(float('inf'))
        assert await music.search('keyword') == []
        assert music._search_uncached.await_count == 2
        hero = importlib.import_module('medal_probe.my_hero')
        api = SimpleNamespace(get_hero_record_details=AsyncMock(return_value={'data': {'medalList': []}}))
        heroes = [{'heroId': 1}]
        assert hero.pending_medal_count('role', heroes) == 1
        assert await hero.fetch_hero_medals(api, 'role', heroes, {}) == {'1': []}
        assert hero.pending_medal_count('role', heroes) == 0
        assert await hero.fetch_hero_medals(api, 'role', heroes, {}) == {'1': []}
        api.get_hero_record_details.assert_awaited_once()
    finally:
        for name in ('music_probe.client', 'medal_probe.my_hero', 'medal_probe.hero_list'):
            sys.modules.pop(name, None)


def test_render_cache_preserves_file_version_and_game_values(monkeypatch, tmp_path):
    from PIL import Image

    root = _repo('ELAINA_PLUGINS_DIR', 'elaina')
    _package(monkeypatch, 'pig_probe', root / '伊蕾娜plugins/老婆娱乐插件/mod')
    _package(monkeypatch, 'curve_probe', root / '汐雨plugins/魔法大陆/app')
    try:
        render = importlib.import_module('pig_probe.pig_render')
        path = tmp_path / 'avatar.png'
        Image.new('RGBA', (50, 50), 'red').save(path)
        first = render._thumbnail(path, 1, path.stat().st_size)
        assert first is render._thumbnail(path, 1, path.stat().st_size)
        Image.new('RGBA', (50, 50), 'blue').save(path)
        second = render._thumbnail(path, 2, path.stat().st_size)
        assert first.getpixel((82, 82)) != second.getpixel((82, 82))
        numbers = importlib.import_module('curve_probe.numbers')
        curve = numbers.Curve(1000, 101, 100)
        for rank in (0, 1, 50, 1000, 9000):
            assert curve.value(rank + 1) == 1000 * 101 ** rank // 100 ** rank
        assert numbers._large_powers._weight > 0
    finally:
        sys.modules.pop('pig_probe.pig_render', None)
        sys.modules.pop('curve_probe.numbers', None)


async def test_avatar_pressure_keeps_copies_and_refetches_only_missing_rooms(monkeypatch, tmp_path):
    from PIL import Image

    from core.base.cache_budget import rebalance_caches

    root = _repo('ELAINA_PLUGINS_DIR', 'elaina')
    _package(monkeypatch, 'avatar_probe', root / '伊蕾娜plugins/小游戏娱乐插件/mod')
    _package(monkeypatch, 'avatar_probe.runtime', tmp_path)
    try:
        render = importlib.import_module('avatar_probe.render_utils')
        fetch = Mock(side_effect=lambda uid: Image.new('RGBA', (100, 100), 'red'))
        monkeypatch.setattr(render, 'download_avatar', fetch)
        for i in range(40):
            render.cache_avatars(i, ['a', 'b'])
        render.cache_avatars(0, ['a', 'b'])
        assert fetch.call_count == 80
        copy = render.get_cached_avatar(0, 'a')
        cache = render._avatar_cache
        await rebalance_caches((2**32, 2**28), 70, now=0, budgets=[cache.budget])
        assert cache._weight <= 2 * 1024**2
        assert render.get_cached_avatar(1, 'a') is None
        assert render.get_cached_avatar(0, 'b') is not None
        render.clear_cache(0)
        assert copy.getpixel((0, 0)) == (255, 0, 0, 255)
        assert render.get_cached_avatar(0, 'a') is None
        render.cache_avatars(1, ['a', 'b'])
        assert fetch.call_count == 82
    finally:
        sys.modules.pop('avatar_probe.render_utils', None)


async def test_datastore_shutdown_waits_for_both_pools_without_delayed_tasks(modules_dir, tmp_path, monkeypatch):
    target = tmp_path / 'modules' / 'datastore'
    shutil.copytree(modules_dir / 'datastore', target, ignore=shutil.ignore_patterns('data', '__pycache__'))
    manager = ModuleManager(target.parent)
    manager.discover()
    monkeypatch.setattr(ModuleContext, 'ensure_config', lambda *a, **kw: {'mysql_enabled': False, 'redis_enabled': False})
    try:
        assert await manager.enable('datastore', _skip_deps=True, _persist=False)
        pools, timers = [], []
        for kind in ('mysql', 'redis'):
            mod = importlib.import_module('modules.datastore.' + kind + '.main')
            pool = SimpleNamespace(close=AsyncMock(), is_available=lambda: True)
            pools.append((mod, pool))
            mod._holder.update(sig=mod._sig({}), pool=pool)
            mod.schedule_close()
            timer = mod._holder['pending_close']
            assert await mod.get_pool({}, Mock()) is pool
            await asyncio.gather(timer, return_exceptions=True)
            pool.close.assert_not_awaited()
            mod.schedule_close()
            timers.append(mod._holder['pending_close'])
            mod.schedule_close()
            assert mod._holder['pending_close'] is timers[-1]
        await manager.shutdown()
        await manager.shutdown()
        assert all(t.done() for t in timers)
        for mod, pool in pools:
            pool.close.assert_awaited_once()
            assert mod._holder == {'pool': None, 'pending_close': None, 'sig': None}
    finally:
        ModuleManager._forget_imports('datastore')
