"""进程内可重建缓存的软预算。限额调整只在健康巡检中进行。"""

import asyncio
import sys
import threading
import time
from collections import deque
from itertools import islice
from pathlib import Path
from weakref import WeakSet, ref

from core.base.metrics import gauge

_MIB = 1024 * 1024
_INTERVAL = 60
_TRIM_BATCH = 1024
_REUSE_WINDOW = 30 * _INTERVAL
_HISTORY_SAMPLE = 16
_registry_lock = threading.Lock()
_budgets: WeakSet['CacheBudget'] = WeakSet()


class CacheBudget:
    """一个缓存的容量和采样计数。用弱引用避免巡检持有已卸载的插件。"""

    def __init__(self, owner, initial, *, unit_bytes, maximum=None, adaptive=False, ttl=0):
        self.owner = ref(owner)
        self.initial = self.capacity = initial
        # 仅主动接入的缓存允许随负载突破初始容量。显式上限始终有效。
        self.maximum = maximum if adaptive or maximum is not None else initial
        if initial <= 0 or unit_bytes <= 0 or (self.maximum is not None and initial > self.maximum):
            raise ValueError('缓存容量、单位大小必须为正，初始值不能超过上限')
        self.unit_bytes = unit_bytes
        self.minimum = max(1, initial // 8)
        self.hits = self.misses = self.evictions = 0
        self._recent: set[int] = set()
        self._history: dict[int, float] = {}
        self._activity_intervals = max(16, ttl // _INTERVAL)
        # 只为长效追踪标记保留分钟级访问量，不记录用户键。
        self._activity_window = min(_REUSE_WINDOW, ttl // 2)
        self._activity = deque() if ttl >= 30 * _INTERVAL else None
        self._churn = 0
        self._reused = False
        self._oversized = False
        self._quiet = 0
        self._next_sample = 0.0
        self._grow_after = 0.0
        with _registry_lock:
            _budgets.add(self)

    def miss(self, key):
        self.misses += 1
        if not self._reused and (self._recent or self._history):
            fingerprint = hash(key)
            self._reused = fingerprint in self._recent or fingerprint in self._history

    def oversized(self, weight):
        # 不能让单个超大对象不断抬高整个缓存的额度。
        if weight <= (self.maximum or self.initial):
            self._oversized = True

    def evicted(self, key, *, alternate=None):
        self.evictions += 1
        # 只记录少量哈希，识别循环访问刚超过容量的工作集，不保留键对象。
        if len(self._recent) < 64:
            self._recent.add(hash(key))
            if alternate is not None:
                self._recent.add(hash(alternate))

    def evicted_batch(self, keys):
        self.evictions += len(keys)
        count = 64 - len(self._recent)
        if count > 0:
            self._recent.update(map(hash, keys[:count]))

    def propose(self, size, now, pressure, *, entries=None):
        limit = self.capacity
        if now < self._next_sample:
            return limit
        self._next_sample = now + _INTERVAL
        hits, misses = self.hits, self.misses
        evictions, reused = self.evictions, self._reused
        oversized, self._oversized = self._oversized, False
        self.hits = self.misses = self.evictions = 0
        # 除本轮采样外，每分钟最多保留 16 个哈希，30 分钟内最多 480 个。
        # 用快照切换，消息入口只做哈希查找，不读取时钟或遍历历史。
        if self._recent or self._history:
            recent, self._recent = self._recent, set()
            history = {key: end for key, end in self._history.items() if end > now}
            history.update((key, now + _REUSE_WINDOW) for key in islice(recent, _HISTORY_SAMPLE))
            self._history = history
        self._reused = False
        active = False
        if self._activity is not None:
            while self._activity and self._activity[0][0] <= now - self._activity_window:
                self._activity.popleft()
            if hits or misses:
                self._activity.append((now, hits + misses))
            # 用最近半个有效期的访问量判断批量签到之间的空档。仅正常水位享受保护。
            demand = sum(count for _, count in self._activity)
            active = pressure == 'normal' and demand > 0 and demand * 2 >= size
        if not active or hits or misses or evictions:
            self._churn = self._churn + 1 if evictions and misses >= 8 and misses * 49 >= hits else 0
        # 洪峰过后仅有零星读取时也要释放大批冷键。按条目数比较，
        # 避免将图片等对象的字节权重当成访问次数。
        # 周期访问的追踪标记应按整个有效期估算需求，刚写入的新键不算冷键。
        cold = (self.maximum is None and entries is not None and not evictions and not misses
                and hits * self._activity_intervals < entries)
        idle = not active and (cold or not (hits or misses or evictions))
        quiet = not oversized and (idle or size * 4 < limit)
        self._quiet = self._quiet + 1 if quiet else 0
        if pressure == 'high':
            return min(limit, max(self.minimum, limit // 2))
        if self._quiet >= 3:
            self._quiet = 0
            return min(limit, max(self.minimum, limit // 2))
        if pressure != 'normal' or now < self._grow_after:
            return limit
        # 总预算可能把空缓存压到 1 字节。恢复后按实际需求申请基础额度，
        # 避免大对象等几十轮才能重新缓存，最终额度仍由全局预算控制。
        if limit < self.minimum and (oversized or evictions):
            return self.minimum
        # 只有淘汰后再次访问才值得超出初始容量。避免少量热键夹杂
        # 大量一次性请求时持续增加驻留内存。低于初始值时允许快速恢复。
        if self.maximum is None and limit >= self.initial and misses * 49 < hits:
            return limit  # 命中率已超过 98%，优先节省常驻内存。
        recovery_limit = self.maximum or self.initial
        # 工作集超过缩小后的容量时，循环扫描可能完全没有命中。
        # 连续两轮有淘汰和大量未命中允许恢复，单靠这个信号不超过初始值。
        recovering = limit < recovery_limit and self._churn and (hits or self._churn >= 2)
        # 历史重访可能只是补齐上次扩容腾出的空间。本轮已能容纳时停止增长。
        if not (oversized or (reused and evictions) or recovering):
            return limit
        target = limit + max(1, limit // 2)
        if not reused:
            target = min(target, recovery_limit)
        return target if self.maximum is None else min(self.maximum, target)


def _cgroup_limits(total, available, root, membership):
    """按当前进程所在的控制组及其父级取最小余量，兼容容器内重映射的根目录。"""
    groups = {True: (), False: ()}
    for line in membership.splitlines():
        fields = line.split(':', 2)
        if len(fields) != 3:
            continue
        _, controllers, path = fields
        parts = tuple(part for part in path.split('/') if part)
        if '..' in parts:
            continue
        if not controllers:
            groups[True] = parts
        elif 'memory' in controllers.split(','):
            groups[False] = parts
    for v2, parts in groups.items():
        base = root if v2 else root / 'memory'
        cap, used = ('memory.max', 'memory.current') if v2 else ('memory.limit_in_bytes', 'memory.usage_in_bytes')
        for depth in range(len(parts), -1, -1):
            folder = base.joinpath(*parts[:depth])
            try:
                limit = int((folder / cap).read_text(encoding='ascii'))
            except (OSError, ValueError):
                continue  # v2 的 max 表示这一层没有上限，仍要检查父级。
            if limit <= 0:
                continue
            total = min(total, limit)
            try:
                usage = int((folder / used).read_text(encoding='ascii'))
            except (OSError, ValueError):
                # 已知限额但无法读取用量时暂停扩容，不能使用宿主机的全部余量。
                available = min(available, limit // 5)
            else:
                available = min(available, max(0, limit - usage))
    return total, available


def memory_limits():
    """在工作线程读取主机可用内存，容器中同时考虑 cgroup 限额。"""
    try:
        import psutil
    except ImportError:
        return None
    try:
        mem = psutil.virtual_memory()
    except (OSError, RuntimeError, psutil.Error):
        return None
    if sys.platform != 'linux':
        return mem.total, mem.available
    try:
        membership = Path('/proc/self/cgroup').read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        membership = ''
    return _cgroup_limits(mem.total, mem.available, Path('/sys/fs/cgroup'), membership)


def rss_thresholds(limits):
    """巡检告警和缓存保护共用阈值。小机器及采样失败时保留原保护线。"""
    total = limits[0] if limits else 0
    warn = max(512, total // (8 * _MIB))
    return warn, warn * 3 // 2


def memory_budget(limits, rss_mb):
    """只计算可用的共享额度，不预分配。未知时冻结增长，仍允许回收。"""
    warn, critical = rss_thresholds(limits)
    rss = rss_mb or 0
    if not limits or limits[0] <= 0:
        return None, 'high' if rss >= critical else 'unknown'
    total, available = limits
    available = max(0, available)
    budget = min(total // 8, available // 5)
    if rss >= critical or available * 10 <= total:
        return budget, 'high'
    if rss >= warn or available * 5 <= total:
        return budget, 'guarded'
    return budget, 'normal'


async def rebalance_caches(limits, rss_mb, *, now=None, budgets=None):
    """按估计字节分配全局额度。每批缩容后让出事件循环，不在消息入口采样。"""
    if now is None:
        now = time.monotonic()
    if budgets is None:
        with _registry_lock:
            budgets = list(_budgets)
    budget_bytes, pressure = memory_budget(limits, rss_mb)
    plan = []
    requested = active = hits = misses = evictions = 0
    for budget in budgets:
        owner = budget.owner()
        if owner is None:
            continue
        hits += budget.hits
        misses += budget.misses
        evictions += budget.evictions
        size = owner._cache_usage()
        entry_count = getattr(owner, '_cache_entry_count', None)
        desired = budget.propose(size, now, pressure, entries=entry_count() if entry_count else size)
        occupied = min(size, desired)
        requested += desired * budget.unit_bytes
        active += occupied * budget.unit_bytes
        plan.append((owner, budget, desired, occupied))

    if budget_bytes is None:
        # 无可靠采样时，各缓存至多保持本轮原有容量，不能按宿主机大小盲目扩容。
        budget_bytes = requested
    allocated = used = 0
    for owner, budget, desired, occupied in plan:
        # 先分摊空闲额度。仅在实际占用也超出预算时淘汰仍有效的数据。
        if requested <= budget_bytes:
            target = desired
        elif active >= budget_bytes:
            target = max(1, occupied * budget_bytes // max(1, active))
        else:
            target = max(1, occupied + (desired - occupied) * (budget_bytes - active) // (requested - active))
        if target < budget.capacity:
            budget._grow_after = now + 2 * _INTERVAL
        budget.capacity = target
        while owner._cache_usage() > target:
            owner._trim_cache(_TRIM_BATCH)
            await asyncio.sleep(0)
        allocated += target * budget.unit_bytes
        used += owner._cache_usage() * budget.unit_bytes
    gauge('cache.memory_sample_valid', int(bool(limits and limits[0] > 0)))
    gauge('cache.budget_bytes', budget_bytes)
    gauge('cache.allocated_bytes', allocated)
    gauge('cache.estimated_bytes', used)
    gauge('cache.hits', hits)
    gauge('cache.misses', misses)
    gauge('cache.evictions', evictions)
