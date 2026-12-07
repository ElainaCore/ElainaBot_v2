"""有容量预算的进程内 TTL 缓存，由健康巡检主动回收过期对象。"""

import threading
import time
from collections import OrderedDict
from weakref import WeakSet

_caches: WeakSet['ExpiringCache'] = WeakSet()
_registry_lock = threading.Lock()


class ExpiringCache:
    def __init__(self, capacity, *, max_entries=None):
        self.capacity = capacity
        self._max_entries = max_entries or capacity
        self._entries = OrderedDict()
        self._weight = 0
        self._lock = threading.Lock()
        with _registry_lock:
            _caches.add(self)

    def get(self, key):
        with self._lock:
            item = self._entries.get(key)
            if item is not None:
                if item[0] > time.monotonic():
                    return item[2]
                self._remove(key)
        return None

    def put(self, key, value, ttl, weight=1):
        with self._lock:
            self._remove(key)
            if weight > self.capacity:
                return
            while self._weight + weight > self.capacity or len(self._entries) >= self._max_entries:
                _, (_, removed, _) = self._entries.popitem(last=False)
                self._weight -= removed
            self._entries[key] = (time.monotonic() + ttl, weight, value)
            self._weight += weight

    def _remove(self, key):
        item = self._entries.pop(key, None)
        if item is not None:
            self._weight -= item[1]

    def discard(self, key):
        with self._lock:
            self._remove(key)

    def expire(self, now):
        with self._lock:
            for key in [k for k, item in self._entries.items() if item[0] <= now]:
                self._remove(key)


def expire_caches():
    now = time.monotonic()
    with _registry_lock:
        caches = list(_caches)
    for cache in caches:
        cache.expire(now)
