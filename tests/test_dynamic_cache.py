"""动态预算、时间窗口与业务状态隔离。显式传入采样时刻，无需等待巡检。"""

import asyncio
import gc
import time
import weakref

from core.base import cache_budget
from core.base.cache import ExpiringCache
from core.base.cache_budget import memory_budget, rebalance_caches
from core.bot.event import _EventDedup, _expire_idle_cache, _remember_expiry, _TrackingCache

_MIB = 1024 ** 2
_FREE = (4096 * _MIB, 2048 * _MIB)
_LOW = (4096 * _MIB, 192 * _MIB)


async def _tick(cache, minute, limits=_FREE):
    await rebalance_caches(limits, 70, now=minute * 60, budgets=[cache.budget])


async def test_scan_does_not_expand_but_repeated_evictions_do():
    cache = ExpiringCache(100, max_capacity=200)
    for i in range(1000):
        assert cache.get(i) is None
        cache.put(i, i, 300)
    await _tick(cache, 0)
    assert cache.capacity == 100
    for i in range(900, 1020):
        cache.get(i)
        cache.put(i, i, 300)
    assert cache.get(900) is None
    await _tick(cache, 0.5)
    assert cache.capacity == 100
    await _tick(cache, 1)
    assert cache.capacity == 150
    for i in range(900, 1320):
        cache.get(i)
        cache.put(i, i, 300)
    await _tick(cache, 2)
    assert cache.capacity == 200
    await _tick(cache, 3, _LOW)
    assert cache.capacity == len(cache._entries) == 100
    for i in range(1300, 1450):
        cache.get(i)
        cache.put(i, i, 300)
    await _tick(cache, 4)
    assert cache.capacity == 100


async def test_eviction_order_and_ttl_are_independent():
    cache = ExpiringCache(4)
    for i in range(4):
        cache.put(i, i, 300 if i else 20)
    assert cache.get(0) == 0
    cache.put(4, 4, 300)
    assert cache.get(1) is None
    assert cache.get(0) == 0
    cache.expire(time.monotonic() + 21)
    assert cache.get(0) is None and cache.get(3) == 3
    for i in range(3):
        await _tick(cache, i)
    assert cache.capacity == 4
    await _tick(cache, 3)
    assert cache.capacity == 2


async def test_pressure_shares_budget_and_yields_during_trimming():
    a = ExpiringCache(20000, unit_bytes=512)
    b = ExpiringCache(4 * _MIB, unit_bytes=1, max_entries=256)
    for i in range(20000):
        a.put(i, i, 300)
    for i in range(64):
        b.put(i, i, 300, weight=65536)
    task = asyncio.create_task(rebalance_caches(
        (256 * _MIB, 12 * _MIB), 70, now=0, budgets=[a.budget, b.budget]))
    await asyncio.sleep(0)
    assert not task.done()
    await task
    assert a.capacity * 512 + b.capacity <= 12 * _MIB // 5
    assert 0 < a._weight <= a.capacity
    assert 0 < b._weight <= b.capacity
    assert a.get(19999) == 19999 and b.get(63) == 63


async def test_large_image_can_reenter_after_memory_recovers():
    cache = ExpiringCache(1024, unit_bytes=1)
    await _tick(cache, 0, _LOW)
    assert cache.capacity == 512
    for i in (1, 2):
        cache.put('image', b'image', 120, weight=700)
        await _tick(cache, i)
    cache.put('image', b'image', 120, weight=700)
    assert cache.get('image') == b'image'
    assert cache.capacity <= 1024


async def test_tracking_reordering_preserves_expiry_and_dedup():
    cache = _TrackingCache(20, 256)
    now = time.time()
    for i in range(20):
        _remember_expiry(cache, i, i + 1, now=now)
    cache.touch(0)
    _remember_expiry(cache, 20, 30, now=now)
    assert 0 in cache and 1 not in cache
    await _expire_idle_cache(cache, now + 0.5)
    await _expire_idle_cache(cache, now + 1.5)
    assert 0 not in cache
    dedup = _EventDedup()
    assert not dedup.is_dup('event')
    await _tick(cache, 0, _LOW)
    assert len(cache) == 10 and dedup.is_dup('event')


def test_weak_registration_and_fail_safe():
    cache = ExpiringCache(16)
    ref = weakref.ref(cache.budget)
    del cache
    gc.collect()
    assert ref() is None
    assert memory_budget(None, None)[1] == 'unknown'
    assert memory_budget(_FREE, 520)[1] == 'guarded'
    assert memory_budget(_FREE, 780)[1] == 'high'
    assert memory_budget(_LOW, 70)[1] == 'high'
    assert memory_budget(_FREE, 70)[1] == 'normal'


def test_container_memory_constrains_host(tmp_path, monkeypatch):
    import psutil

    monkeypatch.setattr(cache_budget, 'Path', lambda path: tmp_path)
    monkeypatch.setattr(cache_budget.sys, 'platform', 'linux')
    monkeypatch.setattr(psutil, 'virtual_memory', lambda: type('Memory', (), {'total': 4096, 'available': 2048}))
    (tmp_path / 'memory.max').write_text('1000', encoding='ascii')
    (tmp_path / 'memory.current').write_text('960', encoding='ascii')
    assert cache_budget.memory_limits() == (1000, 40)


async def test_empty_caches_surrender_spare_capacity_before_active_keys():
    active = ExpiringCache(100, unit_bytes=1024)
    idle = ExpiringCache(100, unit_bytes=1024)
    for i in range(75):
        active.put(i, i, 120)
    await rebalance_caches((1024 * 1024, 512 * 1024), 70, now=0, budgets=[active.budget, idle.budget])
    assert active.capacity >= 75 and idle.capacity < active.capacity
    assert active.capacity + idle.capacity <= 102
    assert all(active.get(i) == i for i in range(75))


async def test_bidirectional_evictions_treat_reverse_misses_as_reuse():
    cache = ExpiringCache(20, max_capacity=40)
    cache.budget.evicted('openid', alternate=123)
    cache.budget.miss(123)
    await _tick(cache, 0)
    assert cache.capacity == 30


async def test_starved_image_cache_recovers_on_demand_after_cooldown():
    other = ExpiringCache(1024, unit_bytes=1024)
    image = ExpiringCache(16 * _MIB, unit_bytes=1, max_entries=512)
    for i in range(1024):
        other.put(i, i, 300)
    await rebalance_caches((64 * _MIB, _MIB), 70, now=0, budgets=[image.budget, other.budget])
    assert image.capacity == 1
    for minute in (1, 2):
        image.put('icon', b'icon', 300, weight=128 * 1024)
        assert image.get('icon') is None
        await _tick(image, minute)
    assert image.capacity == 2 * _MIB
    image.put('icon', b'icon', 300, weight=128 * 1024)
    assert image.get('icon') == b'icon'


def test_host_budget_scales_and_pressure_overrides_free_space():
    large = (32768 * _MIB, 28672 * _MIB)
    assert memory_budget(large, 900) == (4096 * _MIB, 'normal')
    assert memory_budget(large, 4096)[1] == 'guarded'
    assert memory_budget(large, 6144)[1] == 'high'
    assert memory_budget((1024 * _MIB, 300 * _MIB), 80) == (60 * _MIB, 'normal')
    assert memory_budget((4096 * _MIB, 768 * _MIB), 70)[1] == 'guarded'
    assert memory_budget((4096 * _MIB, -5), 70) == (0, 'high')
    assert memory_budget(None, 900)[1] == 'high'


def test_cgroup_nested_parent_and_legacy_limits(tmp_path):
    parent = tmp_path / 'service'
    leaf = parent / 'bot'
    leaf.mkdir(parents=True)
    (leaf / 'memory.max').write_text('max')
    (parent / 'memory.max').write_text('2048')
    (parent / 'memory.current').write_text('2000')
    assert cache_budget._cgroup_limits(8192, 4096, tmp_path, '0::/service/bot') == (2048, 48)
    legacy = tmp_path / 'memory' / 'bot'
    legacy.mkdir(parents=True)
    (legacy / 'memory.limit_in_bytes').write_text('1024')
    (legacy / 'memory.usage_in_bytes').write_text('640')
    assert cache_budget._cgroup_limits(8192, 4096, tmp_path, '3:memory:/bot') == (1024, 384)


async def test_elastic_cache_grows_only_with_reuse_and_respects_unknown_memory():
    cache = ExpiringCache(8, adaptive=True)
    for i in range(128):
        cache.get(i)
        cache.put(i, i, 300)
        cache.get(i)
    await _tick(cache, 0)
    assert cache.capacity == 8
    for minute in range(1, 7):
        for i in range(17):
            if cache.get(i) is None:
                cache.put(i, i, 300)
        await _tick(cache, minute, None if minute == 1 else _FREE)
        if minute == 1:
            assert cache.capacity == 8
    assert cache.capacity == 18 and all(cache.get(i) == i for i in range(17))
    await _tick(cache, 7, _LOW)
    assert len(cache._entries) == cache.capacity == 9


async def test_large_working_set_releases_cold_entries_even_with_sparse_hits():
    caches = [ExpiringCache(64 * _MIB, unit_bytes=1, max_entries=128, adaptive=True) for _ in range(4)]
    for cache in caches:
        for i in range(64):
            cache.put(i, i, 3600, weight=_MIB)
            cache.get(i)
    budgets = [c.budget for c in caches]
    await rebalance_caches(_FREE, 70, now=0, budgets=budgets)
    assert sum(c._weight for c in caches) == 256 * _MIB
    for minute in range(1, 4):
        for cache in caches:
            assert cache.get(0) == 0
        await rebalance_caches(_FREE, 70, now=minute * 60, budgets=budgets)
    assert sum(c._weight for c in caches) == 128 * _MIB
    assert all(c.get(0) == 0 for c in caches)


async def test_explicit_entry_cap_does_not_trigger_useless_expansion():
    cache = ExpiringCache(1024, unit_bytes=1, max_entries=2, adaptive=True)
    for _ in range(3):
        for key in range(3):
            cache.get(key)
            cache.put(key, key, 60)
    await _tick(cache, 0)
    assert len(cache._entries) == 2 and cache.capacity == 1024


def test_earlier_ttl_after_maintenance_is_not_missed(monkeypatch):
    from core.base import cache as cache_module

    monkeypatch.setattr(cache_module, 'time', type('Clock', (), {'monotonic': lambda: 100}))
    cache = ExpiringCache(8, adaptive=True)
    cache.put('long', 1, 3600)
    cache.expire(105)
    cache.put('short', 2, 10)
    cache.expire(110)
    assert list(cache._entries) == ['long'] and cache._weight == 1
    cache.expire(float('inf'))
    assert not cache._entries and cache._weight == 0


def test_repeated_timestamp_rollover_and_clock_correction(monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace

    from core.base import logger

    for second in (1700000000, 1700000001, 1699999900):
        monkeypatch.setattr(logger, 'time', SimpleNamespace(time_ns=lambda sec=second: sec * 10**9))
        stamp = logger.now_str()
        assert stamp == datetime.fromtimestamp(second).isoformat(' ', 'seconds')
        assert stamp is logger.now_str()


async def test_tracking_waiter_allocated_only_when_draining():
    from types import SimpleNamespace

    from core.bot.event import EventHandlerMixin
    from core.message.event import GROUP_MESSAGE_CREATE, Event

    handler = EventHandlerMixin()
    handler._init_event_state()
    release = asyncio.Event()
    handler._track_user = lambda item: release.wait()
    bot = SimpleNamespace(appid='bot')
    event = Event()
    event.event_type = GROUP_MESSAGE_CREATE
    event.user_id = 'u'
    event.group_id = 'g'
    event.is_group = True
    handler._enqueue_track(bot, event, bot.appid)
    try:
        assert handler._track_idle['bot'] == (1, None)
        tasks = [asyncio.create_task(handler._finish_bot_tracking(bot)) for _ in range(2)]
        await asyncio.sleep(0)
        assert all(not task.done() for task in tasks)
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 2)
        assert not handler._track_idle and not handler._track_jobs
    finally:
        release.set()
        for worker in handler._track_workers:
            worker.cancel()
        await asyncio.gather(*handler._track_workers, return_exceptions=True)


async def test_rescan_waits_for_the_first_moved_expiry_and_keeps_later_deadlines():
    cache = _TrackingCache(4, 256)
    for i in range(4):
        _remember_expiry(cache, i, i + 1, now=100)
    cache.touch(1)
    cache.touch(0)
    assert cache.rescan_at == 101
    await _expire_idle_cache(cache, 100.5)
    assert len(cache) == 4
    await _expire_idle_cache(cache, 101)
    assert 0 not in cache and cache.rescan_at == 102
    await _expire_idle_cache(cache, 102)
    assert set(cache) == {2, 3} and cache.rescan_at == float('inf')
