"""线程安全的加权 TTL 缓存。按访问顺序淘汰，读操作不延长有效期。"""

import threading
import time
from collections import OrderedDict
from weakref import WeakSet

from core.base.cache_budget import CacheBudget

_caches: WeakSet['ExpiringCache'] = WeakSet()
_registry_lock = threading.Lock()


class ExpiringCache:
    def __init__(self, capacity, *, max_entries=None, unit_bytes=None, max_capacity=None, adaptive=False):
        # 旧版图片插件按字节传入 capacity，不能再乘以普通键的估算大小。
        if unit_bytes is None:
            unit_bytes = 1 if max_entries and capacity >= 1024 * 1024 else 384
        # 指定的条目上限独立于总权重，防止海量极小对象耗尽内存。
        self._max_entries = max_entries
        self._entries = OrderedDict()
        self._weight = 0
        self._next_expiry = float('inf')
        self._lock = threading.Lock()
        self.budget = CacheBudget(self, capacity, unit_bytes=unit_bytes, maximum=max_capacity, adaptive=adaptive)
        with _registry_lock:
            _caches.add(self)

    @property
    def capacity(self):
        return self.budget.capacity

    def get(self, key, default=None):
        with self._lock:
            entries = self._entries
            item = entries.get(key)
            if item is not None:
                if item[0] > time.monotonic():
                    entries.move_to_end(key)
                    self.budget.hits += 1
                    return item[2]
                self._remove(key)
            self.budget.miss(key)
            return default

    def put(self, key, value, ttl, weight=1):
        with self._lock:
            entries = self._entries
            budget = self.budget
            limit = budget.capacity
            if key in entries:
                self._weight -= entries.pop(key)[1]
            if weight < 1:
                weight = 1
            if weight > limit:
                budget.oversized(weight)
                return
            if self._weight > limit:
                # 正在后台分批缩容时，不能让一次写入承担全部淘汰工作。
                return
            total = self._weight + weight
            while total > limit:
                oldest, (_, removed, _) = entries.popitem(last=False)
                budget.evicted(oldest)
                total -= removed
            if self._max_entries and len(entries) >= self._max_entries:
                # 仅条目数达到硬上限时，增加字节预算不能改善命中率。
                _, (_, removed, _) = entries.popitem(last=False)
                total -= removed
                budget.evictions += 1
            expiry = time.monotonic() + ttl
            if expiry < self._next_expiry:
                self._next_expiry = expiry
            entries[key] = (expiry, weight, value)
            self._weight = total

    def _cache_entry_count(self):
        return len(self._entries)

    def _cache_usage(self):
        return self._weight

    def _trim_cache(self, count):
        with self._lock:
            while count and self._weight > self.budget.capacity:
                _, (_, removed, _) = self._entries.popitem(last=False)
                self._weight -= removed
                count -= 1

    def _remove(self, key):
        item = self._entries.pop(key, None)
        if item is not None:
            self._weight -= item[1]

    def discard(self, key):
        with self._lock:
            self._remove(key)

    def clear(self):
        with self._lock:
            self._entries.clear()
            self._weight = 0
            self._next_expiry = float('inf')

    def expire(self, now):
        with self._lock:
            # 连续多次巡检之间没有到期项时无需持锁遍历整个缓存。
            if now < self._next_expiry:
                return
            expired = []
            earliest = float('inf')
            for key, (expiry, _, _) in self._entries.items():
                if expiry <= now:
                    expired.append(key)
                elif expiry < earliest:
                    earliest = expiry
            if len(expired) == len(self._entries):
                self._entries.clear()
                self._weight = 0
            else:
                for key in expired:
                    self._remove(key)
            self._next_expiry = earliest


def expire_caches():
    now = time.monotonic()
    with _registry_lock:
        caches = list(_caches)
    for cache in caches:
        cache.expire(now)
