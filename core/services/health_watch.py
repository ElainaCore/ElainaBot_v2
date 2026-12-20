"""健康巡检服务 — 周期性记录关键指标并在超阈值时告警。

不引入监控后端: 每分钟采样一次, 每 5 分钟打一条 INFO 摘要, 命中阈值
时打 WARNING。阈值来自内存审计报告 (主进程 RSS 与缓存/队列水位)。
"""

import asyncio

from core.base.cache import expire_caches
from core.base.cache_budget import memory_limits, rebalance_caches, rss_thresholds
from core.base.logger import SERVICE, get_logger
from core.base.metrics import gauge, snapshot

log = get_logger(SERVICE, '健康巡检')

_INTERVAL = 60
_SUMMARY_EVERY = 5  # 每 5 次采样打一条摘要
_BACKLOG_WARN = 1000


class HealthWatchService:
    """采样进程 RSS、追踪队列积压与业务计数器。"""

    def __init__(self, app=None, interval: float = _INTERVAL):
        self._app = app
        self._interval = interval
        self._task = None
        self._ticks = 0
        self._warned: set[str] = set()
        self._last_rejected = 0

    async def __call__(self):
        while True:
            await asyncio.sleep(self._interval)
            if expire := getattr(self._app, '_expire_idle_event_caches', None):
                try:
                    await expire()
                except Exception:
                    log.exception('清理过期事件缓存失败')
            try:
                limits = await asyncio.to_thread(self._maintain_caches)
                rss_mb = self.sample(limits)
                await rebalance_caches(limits, rss_mb)
            except Exception:
                log.exception('健康采样或缓存调节失败')

    @staticmethod
    def _maintain_caches():
        expire_caches()
        return memory_limits()

    def sample(self, limits=None):
        """采样一次并输出 (可被测试直接调用)。"""
        self._ticks += 1
        rss_mb = self._rss_mb()
        backlog = self._track_backlog()
        if rss_mb is not None:
            gauge('process.rss_mb', round(rss_mb, 1))
        if backlog is not None:
            gauge('track.queue_backlog', backlog)
            jobs = getattr(self._app, '_track_jobs', {})
            gauge('track.in_progress', max(0, len(jobs) - backlog))
            gauge('track.admission_waiters', getattr(self._app, '_track_waiting', 0))
        gauge('track.disk_overflow', sum(getattr(self._app, '_track_disk_counts', {}).values()))
        gauge('track.known_users', len(getattr(self._app, '_known_users', {})))
        gauge('track.recent', len(getattr(self._app, '_track_recent', {})))
        gauge('event.dedup_entries', sum(len(d._seen) for d in getattr(self._app, '_dedup', {}).values()))

        counters = snapshot()['counters']
        rejected = counters.get('log_queue_rejected', 0)
        if rejected > self._last_rejected:
            log.warning(f'日志队列已满，本次巡检间隔内拒收 {int(rejected - self._last_rejected)} 条')
        self._last_rejected = rejected

        warn_mb, critical_mb = rss_thresholds(limits)
        if rss_mb is not None and rss_mb >= critical_mb:
            self._warn_once('rss_crit', f'主进程 RSS {rss_mb:.0f} MB 超过高危阈值 {critical_mb} MB')
        elif rss_mb is not None and rss_mb >= warn_mb:
            self._warn_once('rss_warn', f'主进程 RSS {rss_mb:.0f} MB 超过预警阈值 {warn_mb} MB')
        if backlog is not None and backlog >= _BACKLOG_WARN:
            self._warn_once('backlog', f'用户追踪队列积压 {backlog} 项')

        if self._ticks % _SUMMARY_EVERY == 0:
            parts = [f'RSS {rss_mb:.0f} MB' if rss_mb is not None else 'RSS n/a']
            if backlog is not None:
                parts.append(f'追踪队列 {backlog}')
            for key in ('group_member_writes', 'group_member_removes',
                        'group_record_cache_hit', 'group_record_cache_miss',
                        'group_migration_rows', 'group_migration_failures'):
                if key in counters:
                    parts.append(f'{key}={int(counters[key])}')
            log.info('健康巡检: ' + ' | '.join(parts))
        return rss_mb

    def _warn_once(self, key, message):
        """同一类告警只打一次, 避免刷屏。"""
        if key in self._warned:
            return
        self._warned.add(key)
        log.warning(message)

    def _rss_mb(self):
        try:
            import psutil
            return psutil.Process().memory_info().rss / (1024 ** 2)
        except Exception:
            return None

    def _track_backlog(self):
        queue = getattr(self._app, '_track_queue', None)
        try:
            return queue.qsize() if queue is not None else None
        except Exception:
            return None

    def start(self):
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self())

    def stop(self):
        if self._task:
            self._task.cancel()
            self._task = None
