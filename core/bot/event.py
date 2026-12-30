#!/usr/bin/env python
"""事件处理 Mixin — 事件分发 / 去重 / 生命周期 / 用户追踪 / 群组记录"""

import asyncio
import json
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from itertools import islice
from weakref import WeakValueDictionary

from core.base.cache_budget import CacheBudget
from core.base.config import cfg
from core.base.logger import FRAMEWORK, get_logger, now_str, report_error
from core.base.tasks import spawn
from core.message.event import (
    C2C_MESSAGE_CREATE,
    C2C_MSG_RECEIVE,
    C2C_MSG_REJECT,
    FRIEND_ADD,
    FRIEND_DEL,
    GROUP_ADD_ROBOT,
    GROUP_BOT_PERMISSION_CHANGE,
    GROUP_BOT_PROACTIVE_MSG_CHANGE,
    GROUP_BOT_RECV_SCOPE_CHANGE,
    GROUP_DEL_ROBOT,
    GROUP_JOIN_REQUEST,
    GROUP_MEMBER_ADD,
    GROUP_MEMBER_REMOVE,
    GROUP_MEMBER_ROLE_CHANGE,
    GROUP_MESSAGE_CREATE,
    INTERACTION_CREATE,
    MESSAGE_TYPES,
    RETIRED_GROUP_EVENTS,
    SILENT_TYPES,
    SUBSCRIBE_MESSAGE_STATUS,
    Event,
    is_non_at_group_message,
)
from core.message.group_notice import summarize_group_change
from core.message.nudge import summarize_nudge
from core.message.parsers import IdentityHelper
from core.message.parsers.base import MessageUtils
from core.storage._base import PendingLogWritesError

log = get_logger(FRAMEWORK, '事件处理')

_TRACK_USER_SQL = (
    'INSERT INTO users (user_id, name) VALUES (?, ?) '
    'ON CONFLICT(user_id) DO UPDATE SET name=excluded.name '
    "WHERE excluded.name <> '' AND (users.name = '' OR users.name IS NULL)"
)
_USER_CACHE_TTL = 3600
_DEDUP_TTL = 300
_FULL_ACCESS_CACHE_TTL = 1800
_FULL_ACCESS_CACHE_INITIAL = 10000
_TRACK_WORKERS = 8  # 用户追踪后台 worker 数
_TRACK_QUEUE_MAX = 5000  # 排队和处理中的不同追踪键共用容量
_TRACK_DEDUP_TTL = 60  # 同键群消息追踪去重窗口(秒): 追踪任务对同键幂等, 短时重复直接跳过
_CACHE_PRUNE_INTERVAL = 1.0
_CACHE_PRUNE_BATCH = 2048
_TRACK_CACHE_INITIAL = 100_000  # 两个追踪缓存各自的初始容量。淘汰后可重查数据库，事件去重不提前淘汰。


_today_cache = ('', 0.0)  # (date_str, valid_until_epoch)


def _today_str():
    """缓存当天日期字符串 (秒级失效检查), 避免每条群消息都 datetime.now().strftime。"""
    global _today_cache
    now = time.time()
    if now >= _today_cache[1]:
        d = datetime.now()
        # 缓存到当天 23:59:59.x, 跨天自动失效
        nxt = d.replace(hour=23, minute=59, second=59, microsecond=0).timestamp()
        _today_cache = (d.strftime('%Y-%m-%d'), nxt)
    return _today_cache[0]


class _TrackingCache(dict):
    """仅存可从数据库恢复的追踪标记。消息去重表不参与容量控制。"""

    def __init__(self, limit, unit_bytes, *, ttl=0):
        super().__init__()
        self.budget = CacheBudget(self, limit, adaptive=True, unit_bytes=unit_bytes, ttl=ttl)
        self.rescan_at = float('inf')
        self.reordered_until = 0.0

    def touch(self, key):
        self.budget.hits += 1
        # 只在可能发生淘汰时重排热键，不改变原过期时间。
        if len(self) * 4 >= self.budget.capacity * 3:
            expiry = self.pop(key)
            self[key] = expiry
            if expiry < self.rescan_at:
                self.rescan_at = expiry
            if expiry > self.reordered_until:
                self.reordered_until = expiry

    def _cache_usage(self):
        return len(self)

    def _trim_cache(self, count):
        excess = len(self) - self.budget.capacity
        for key in tuple(islice(self, min(count, excess))):
            del self[key]


def _remember_expiry(cache, key, ttl, *, capacity=None, now=None):
    budget = cache.budget
    limit = budget.capacity if capacity is None else min(capacity, budget.capacity)
    budget.miss(key)
    # 等待数据库期间可能有其他任务写入同一键，续期时仍应移到队尾。
    cache.pop(key, None)
    if len(cache) >= limit:
        if len(cache) > limit:
            return  # 正在巡检分批缩容
        batch = max(1, min(_CACHE_PRUNE_BATCH, limit // 50))
        oldest_keys = tuple(islice(cache, batch))
        budget.evicted_batch(oldest_keys)
        for oldest in oldest_keys:
            del cache[oldest]
    cache[key] = (time.time() if now is None else now) + ttl


def _prune_expired_entries(cache, now, limit=_CACHE_PRUNE_BATCH):
    """热路径仅清理过期前缀，已重排的冷键由巡检补扫。"""
    expired = []
    for key, expiry in cache.items():
        if expiry > now:
            break
        expired.append(key)
        if len(expired) == limit:
            break
    for key in expired:
        del cache[key]
    if expired and not cache:
        cache.clear()  # 删除最后一个条目不会自动释放 dict 的哈希表。
    return len(expired) == limit


async def _expire_idle_cache(cache, now):
    while _prune_expired_entries(cache, now):
        await asyncio.sleep(0)
    if isinstance(cache, _TrackingCache) and now >= cache.rescan_at:
        # 只有重排过的键可能到期时才复制键列表。先重置时间，使扫描期间
        # 新发生的访问也能登记下一次复核时间。
        until = cache.reordered_until
        cache.rescan_at = float('inf')
        if until <= now:
            cache.reordered_until = 0.0
        keys = list(cache)
        for offset in range(0, len(keys), _CACHE_PRUNE_BATCH):
            for key in keys[offset:offset + _CACHE_PRUNE_BATCH]:
                expiry = cache.get(key, 0)
                if expiry <= now:
                    cache.pop(key, None)
                elif expiry <= until and expiry < cache.rescan_at:
                    cache.rescan_at = expiry
            await asyncio.sleep(0)
    # 洪峰过后即使只剩几个活跃键，dict 也可能保留整张稀疏表。
    # 只在巡检时压缩明显稀疏的大表，避免正常负载反复扩容。
    if isinstance(cache, dict) and sys.getsizeof(cache, 0) > max(1024 * 1024, len(cache) * 128):
        remaining = dict(cache)
        cache.clear()
        cache.update(remaining)
        await asyncio.sleep(0)


@dataclass(slots=True)
class _TrackItem:
    """用户追踪所需的最小状态；插件仍使用原始 Event。"""

    bot: object
    appid: str
    uid: str
    gid: str
    username: str
    member_role: str
    is_bot: bool
    is_direct: bool
    reply_event: dict | None
    version: int = 0
    active_date: str = field(default_factory=_today_str)

    def merge(self, newer):
        """合并积压更新，保留最新状态以及仍需执行的副作用。"""
        self.bot = newer.bot
        self.username = newer.username or self.username
        if newer.active_date >= self.active_date:
            self.member_role = newer.member_role or self.member_role
        self.is_bot = self.is_bot or newer.is_bot
        self.is_direct = self.is_direct or newer.is_direct
        self.reply_event = newer.reply_event or self.reply_event
        self.active_date = max(self.active_date, newer.active_date)
        self.version += 1

    @property
    def key(self):
        return self.appid, self.uid, self.gid


_WELCOME_FIELDS = ('appid', 'event_type', 'message_id', 'event_id', 'user_id', 'raw_user_id',
                   'group_id', 'channel_id', 'guild_id', 'is_group', 'is_direct', 'is_channel')


_DEDUP_SHARD_THRESHOLD = 131_072
_DEDUP_SWEEP = 5  # 分散过期回收，命中仍逐个检查原始 TTL。
_DEDUP_SHARDS = 64  # 2 的幂，按键的哈希低位分散扩容和清理


class _DedupBuckets:
    """高负载机器人的去重表。每次只清一片，仍用完整 ID 判断重复。"""

    __slots__ = ('tables', 'cursor')

    def __init__(self, seen):
        self.tables = tables = tuple({} for _ in range(_DEDUP_SHARDS))
        self.cursor = 0
        for key, expiry in seen.items():
            tables[hash(key) & (_DEDUP_SHARDS - 1)][key] = expiry

    def __len__(self):
        return sum(map(len, self.tables))

    def __contains__(self, key):
        return key in self.tables[hash(key) & (_DEDUP_SHARDS - 1)]


class _EventDedup:
    """轻量 TTL 去重"""

    __slots__ = ('_seen', '_next_purge', '_next_size_purge')

    def __init__(self):
        self._seen = {}
        self._next_purge = 0
        self._next_size_purge = 0

    def is_dup(self, *ids) -> bool:
        now = time.time()
        seen = self._seen
        if isinstance(seen, _DedupBuckets):
            return self._is_dup_sharded(seen, ids, now)
        large = len(seen) > 5000 and now >= self._next_size_purge
        if large or now >= self._next_purge:
            more = _prune_expired_entries(seen, now, _CACHE_PRUNE_BATCH * (4 if large else 1))
            self._next_purge = now if more else now + _CACHE_PRUNE_INTERVAL
            if large:
                self._next_size_purge = now + 60
            if not more and len(seen) >= _DEDUP_SHARD_THRESHOLD:
                self._seen = _DedupBuckets(seen)
                return self._is_dup_sharded(self._seen, ids, now)
        # 批量回收可能滞后。先逐个检查所有 ID，再登记整条事件，避免同一事件自碰撞。
        for eid in ids:
            if eid and (expiry := seen.get(eid)) is not None:
                if expiry > now:
                    return True
                del seen[eid]
        expires = now + _DEDUP_TTL
        for eid in ids:
            if eid:
                seen[eid] = expires
        return False

    def _is_dup_sharded(self, seen, ids, now) -> bool:
        tables = seen.tables
        if now >= self._next_purge:
            more = _prune_expired_entries(tables[seen.cursor], now)
            if not more:
                seen.cursor = (seen.cursor + 1) % _DEDUP_SHARDS
                self._next_purge = max(self._next_purge, now - _DEDUP_SWEEP) + _DEDUP_SWEEP / _DEDUP_SHARDS
        if len(ids) == 3 and ids[2] is None and ids[0] and ids[1]:
            # 群消息通常有两个 ID，复用定位结果，避免对同一组键重复计算哈希。
            first, second, _ = ids
            a = tables[hash(first) & (_DEDUP_SHARDS - 1)]
            b = tables[hash(second) & (_DEDUP_SHARDS - 1)]
            if (left := a.get(first)) is not None and left > now:
                return True
            if (right := b.get(second)) is not None and right > now:
                return True
            if left is not None:
                del a[first]
            if right is not None and first != second:
                del b[second]
            a[first] = b[second] = now + _DEDUP_TTL
            return False
        for eid in ids:
            if eid:
                table = tables[hash(eid) & (_DEDUP_SHARDS - 1)]
                expiry = table.get(eid)
                if expiry is not None:
                    if expiry > now:
                        return True
                    del table[eid]
        expires = now + _DEDUP_TTL
        for eid in ids:
            if eid:
                tables[hash(eid) & (_DEDUP_SHARDS - 1)][eid] = expires
        return False

    async def expire(self, now):
        seen = self._seen
        if isinstance(seen, dict):
            await _expire_idle_cache(seen, now)
        else:
            for table in seen.tables:
                await _expire_idle_cache(table, now)
                await asyncio.sleep(0)
            # 洪峰过去后恢复单表。按到期时间合并，防止跨片打乱过期前缀。
            if len(seen) < _DEDUP_SHARD_THRESHOLD // 8 and self._seen is seen:
                live = (item for table in seen.tables for item in table.items())
                self._seen = dict(sorted(live, key=lambda item: item[1]))


class EventHandlerMixin:
    """事件处理混入类 (由 BotManager 继承)"""

    def _init_event_state(self):
        self._dedup = {}
        self._known_users = _TrackingCache(_TRACK_CACHE_INITIAL, 224, ttl=_USER_CACHE_TTL)
        self._cache_clean_ts = 0
        self._group_locks = WeakValueDictionary()
        self._full_access_cache = _TrackingCache(_FULL_ACCESS_CACHE_INITIAL, 224, ttl=_FULL_ACCESS_CACHE_TTL)
        # 用户追踪后台队列 (有界, 背压): 替代每条消息 create_task 无界堆积
        self._track_queue = None
        self._track_workers = []
        self._track_waiting = 0
        self._track_stopped = False
        self._track_closing = asyncio.Event()
        self._track_deferred = {}  # 仅停机时暂存无法落盘的已接收任务，按机器人移交
        self._track_idle = {}
        self._track_disk_counts = {}
        self._track_disk_writes = {}
        self._track_disk_workers = {}
        self._track_disk_dirty = set()
        self._track_recent = _TrackingCache(_TRACK_CACHE_INITIAL, 320)  # {去重键: 过期时间} 同键短时跳过
        self._track_recent_purge = 0.0
        self._track_jobs = {}  # {(appid, uid, gid): 轻量合并任务}

    # ==================== 用户追踪后台队列 ====================

    def _ensure_track_workers(self):
        """惰性创建用户追踪队列与 worker (需在事件循环内调用)"""
        if self._track_queue is not None:
            return
        self._track_queue = asyncio.Queue(maxsize=_TRACK_QUEUE_MAX)
        self._track_workers = [asyncio.create_task(self._track_worker()) for _ in range(_TRACK_WORKERS)]

    def _enqueue_track(self, bot, event, appid):
        """快速准入；只有落盘才返回须由当前事件等待的协程。"""
        if self._track_stopped:
            return
        self._ensure_track_workers()
        uid = str(event.user_id or '')
        gid = event.group_id or ''
        active_date = _today_str()
        timestamp = getattr(event, 'timestamp', None)
        if isinstance(timestamp, str) and timestamp:
            try:
                stamp = datetime.fromisoformat(timestamp)
                active_date = stamp.astimezone().date().isoformat() if stamp.tzinfo else stamp.date().isoformat()
            except (ValueError, OverflowError, OSError):
                pass
        username = getattr(event, 'username', '') or ''
        is_bot = bool(getattr(event, 'is_bot', False))
        member_role = event.member_role or ''
        recent_key = None
        if event.is_group and gid:
            # 追踪对同(用户/群/角色/当天)幂等, 同键短时重复无新信息, 跳过以削减洪峰任务量
            recent_key = (appid, event.user_id, gid, active_date, member_role, bool(username), is_bot)
            now = time.time()
            if now >= self._track_recent_purge:
                more = _prune_expired_entries(self._track_recent, now)
                self._track_recent_purge = now if more else now + _CACHE_PRUNE_INTERVAL
            if self._track_recent.get(recent_key, 0) > now:
                self._track_recent.touch(recent_key)
                return

        needs_welcome = (event.event_type != GROUP_MESSAGE_CREATE and self._known_users.get((appid, uid), 0) <= time.time()
                         and cfg.get_bot_setting(appid, 'welcome.new_user_welcome', False))
        item = _TrackItem(
            bot=bot,
            appid=str(appid),
            uid=uid,
            gid=gid,
            username=username,
            member_role=member_role,
            is_bot=is_bot,
            is_direct=bool(event.is_direct),
            reply_event={field: getattr(event, field, None) for field in _WELCOME_FIELDS} if needs_welcome else None,
            active_date=active_date,
        )
        key = item.key
        job = self._track_jobs.get(key)
        if job is not None:
            job.merge(item)
        elif (len(self._track_jobs) < _TRACK_QUEUE_MAX and not self._track_disk_counts.get(item.appid)
              and item.appid not in self._track_disk_writes):
            self._track_jobs[key] = item
            # 正常追踪只维护计数，等到有停机等待者时才需要 Event。
            count, idle = self._track_idle.get(item.appid, (0, None))
            self._track_idle[item.appid] = count + 1, idle
            self._track_queue.put_nowait(item)
        else:
            return self._admit_track_on_disk(item, recent_key)
        if recent_key is not None:
            _remember_expiry(self._track_recent, recent_key, _TRACK_DEDUP_TTL, now=now)

    async def _admit_track_on_disk(self, item, recent_key):
        self._track_waiting += 1
        self._track_disk_writes[item.appid] = self._track_disk_writes.get(item.appid, 0) + 1
        delay = 1
        try:
            while True:
                try:
                    await self._persist_track(item)
                    break
                except Exception as exc:
                    log.warning('[%s] 用户追踪暂存失败，%d 秒后重试: %s', item.appid, delay, exc)
                    if await self._defer_on_shutdown(item, delay, overflow=True):
                        return
                    delay = min(delay * 2, 60)
            if recent_key is not None:
                _remember_expiry(self._track_recent, recent_key, _TRACK_DEDUP_TTL)
        finally:
            self._track_disk_writes[item.appid] -= 1
            if not self._track_disk_writes[item.appid]:
                self._track_disk_writes.pop(item.appid)
            self._track_waiting -= 1

    async def _defer_on_shutdown(self, item, delay, *, overflow):
        # 平时维持原有背压。开始停机时唤醒重试中的 worker 和阻塞在暂存上的入口。
        try:
            async with asyncio.timeout(delay):
                await self._track_closing.wait()
        except TimeoutError:
            return False
        self._track_deferred.setdefault(item.appid, deque()).append((item, overflow))
        return True

    async def _flush_deferred_tracking(self, pending):
        """只确认成功的前缀。失败时保留当前项和剩余项，交给持久化重试。"""
        while pending:
            item, overflow = pending[0]
            try:
                if not overflow:
                    try:
                        await self._track_user(item, durable=True)
                    except Exception:
                        await self._persist_track(item)
                else:
                    await self._persist_track(item)
            except Exception as exc:
                raise PendingLogWritesError(f'[{item.appid}] 仍有 {len(pending)} 条用户追踪未写入: {exc}') from exc
            pending.popleft()

    async def _track_worker(self):
        q = self._track_queue
        while True:
            job = await q.get()
            try:
                # 一个库已确认无法写入，停机期间后续积压也交给它自己的重试，
                # 避免大量同库任务逐个等待 SQLite 超时，耗尽公共 worker。
                if self._track_deferred and job.appid in self._track_deferred:
                    self._track_deferred[job.appid].append((job, False))
                    continue
                delay = 1
                while True:
                    version = job.version
                    try:
                        await self._track_user(job)
                    except Exception as e:
                        report_error(
                            FRAMEWORK, '用户追踪', e,
                            context={'appid': job.appid},
                        )
                        try:
                            await self._persist_track(job)
                        except Exception:
                            log.exception('[%s] 无法暂存失败的用户追踪，%d 秒后重试', job.appid, delay)
                            if await self._defer_on_shutdown(job, delay, overflow=False):
                                break
                            delay = min(delay * 2, 60)
                            continue
                    if version == job.version:
                        break
            finally:
                self._track_jobs.pop(job.key, None)
                count, idle = self._track_idle[job.appid]
                if count == 1:
                    self._track_idle.pop(job.appid)
                    if idle is not None:
                        idle.set()
                else:
                    self._track_idle[job.appid] = count - 1, idle
                q.task_done()
                del job

    async def _persist_track(self, item):
        # 同键保留最近非空字段；旧版本的消费者只可确认自己读取的修订。
        logs = item.bot.log_service
        persist = getattr(logs, 'write_track_overflow', logs.db_execute_ops)
        inserted = await persist((
            ('INSERT OR IGNORE INTO track_overflow(uid,gid) VALUES (?,?)', (item.uid, item.gid)),
            ("""UPDATE track_overflow SET username=COALESCE(NULLIF(?,''),username),
                role=CASE WHEN ?>=active_date THEN COALESCE(NULLIF(?,''),role) ELSE role END,
                is_bot=MAX(is_bot,?), is_direct=MAX(is_direct,?),
                welcome=COALESCE(NULLIF(?,''),welcome), active_date=MAX(active_date,?),
                revision=revision+1 WHERE uid=? AND gid=?""",
             (item.username, item.active_date, item.member_role, int(item.is_bot), int(item.is_direct),
              json.dumps(item.reply_event) if item.reply_event else '', item.active_date, item.uid, item.gid)),
        ))
        if self._track_closing.is_set():
            return  # 已提交至 track_overflow，下次启动回灌，避免重启已排空的消费者。
        self._track_disk_counts[item.appid] = self._track_disk_counts.get(item.appid, 0) + inserted
        self._wake_track_disk(item.bot)

    async def _recover_bot_tracking(self, bot):
        count = await bot.log_service.read_track_overflow(count=True)
        if count:
            self._track_disk_counts[bot.appid] = count
            self._wake_track_disk(bot)

    def _wake_track_disk(self, bot):
        self._track_disk_dirty.add(bot.appid)
        task = self._track_disk_workers.get(bot.appid)
        if task is None or task.done():
            self._track_disk_workers[bot.appid] = asyncio.create_task(self._run_track_disk(bot))

    async def _replay_group_batch(self, bot, rows):
        """仅纯群聊追踪合并提交。欢迎消息、私聊唤醒和旧适配器保留逐条处理。"""
        replay = getattr(bot.log_service, 'replay_group_tracking', None)
        if replay is None or any(
            not r['gid'] or r['gid'] == 'c2c' or not r['uid'] or r['welcome'] or r['is_direct']
            for r in rows
        ):
            return False
        removed = await replay(rows, _TRACK_USER_SQL)
        if removed is None:
            return False
        self._track_disk_counts[bot.appid] = max(0, self._track_disk_counts.get(bot.appid, 0) - removed)
        now = time.time()
        self._prune_event_caches(now)
        for row in rows:
            key = (bot.appid, row['uid'])
            if self._known_users.get(key, 0) > now:
                self._known_users.touch(key)
            elif not self._track_stopped:
                _remember_expiry(self._known_users, key, _USER_CACHE_TTL, now=now)
        return True

    async def _run_track_disk(self, bot):
        await asyncio.sleep(0)
        delay = 1
        while True:
            self._track_disk_dirty.discard(bot.appid)
            try:
                rows = await bot.log_service.read_track_overflow()
                if not rows and bot.appid not in self._track_disk_dirty:
                    self._track_disk_counts.pop(bot.appid, None)
                    return
                if len(rows) > 1 and await self._replay_group_batch(bot, rows):
                    delay = 1
                    continue
                for row in rows:
                    item = _TrackItem(bot, bot.appid, row['uid'], row['gid'], row['username'], row['role'],
                                      bool(row['is_bot']), bool(row['is_direct']),
                                      json.loads(row['welcome']) if row['welcome'] else None,
                                      active_date=row['active_date'])
                    await self._track_user(item, durable=True)
                    removed = await bot.log_service.db_execute_ops((
                        ('DELETE FROM track_overflow WHERE uid=? AND gid=? AND revision=?',
                         (item.uid, item.gid, row['revision'])),
                    ))
                    self._track_disk_counts[bot.appid] = max(0, self._track_disk_counts.get(bot.appid, 0) - removed)
                delay = 1
            except Exception as exc:
                log.warning('[%s] 无法回灌持久化用户追踪，%s 秒后重试: %s', bot.appid, delay, exc)
                await asyncio.sleep(delay)
                delay = min(60, delay * 2)

    async def _finish_bot_tracking(self, bot):
        pending = self._track_idle.get(bot.appid)
        if pending:
            count, idle = pending
            if idle is None:
                idle = asyncio.Event()
                self._track_idle[bot.appid] = count, idle
            await idle.wait()
        task = self._track_disk_workers.get(bot.appid)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._track_disk_workers.pop(bot.appid)
        self._track_disk_dirty.discard(bot.appid)
        self._track_disk_counts.pop(bot.appid, None)
        deferred = self._track_deferred.pop(bot.appid, None)
        if deferred:
            return partial(self._flush_deferred_tracking, deferred)

    def _message_content(self, event):
        content = MessageUtils.sanitize_content(event.raw_content, keep_at=True) or event.content or ''
        images = MessageUtils.image_attachment_urls(event.attachments)
        if images:
            return MessageUtils.append_images(content, images)
        if event.image_url:
            image = f'<{event.image_url}>'
            return content if image in content else f'{content}{image}'
        if media := MessageUtils.media_attachment_label(event.attachments):
            return f'{content}\n\n{media}' if content else media
        return content

    def _message_log_data(self, event, content):
        # record_raw_message 关闭时不存原始响应, 大幅减少日志体积
        raw_json = json.dumps(event.raw, ensure_ascii=False) if cfg.get('settings', 'logging.record_raw_message', True) else ''
        data = {
            'message_id': event.message_id or '',
            'user_id': event.user_id or '',
            # 头像需要原始 OpenID。未反转时写空串，NULL 留给需从原文恢复的旧记录。
            'raw_user_id': event.raw_user_id if event.raw_user_id != event.user_id else '',
            'reference_id': getattr(event, 'message_reference_id', '') or '',
            'group_id': event.group_id or '',
            'content': content,
            'raw_message': raw_json,
            'direction': 'receive',
            'at_bot': not is_non_at_group_message(event),
        }
        if event.is_group and (files := MessageUtils.group_file_attachments(event.attachments)):
            data['group_files'] = files
            data['content'] = content or '[群文件]'
        if getattr(event, 'is_nudge', False):
            data['nudge'] = summarize_nudge(event.nudge, direct=event.is_direct)
        return data

    def _record_message_event(self, bot, event, appid):
        content = self._message_content(event)
        log_data = self._message_log_data(event, content)
        stamp = now_str()
        record = getattr(bot.log_service, 'record_command', None)
        accepted = bot.log_service.add_sync('message', dict(log_data, timestamp=stamp, command_tracked=record is not None))
        if (accepted and record is not None and log_data['at_bot']
                and event.event_type in MESSAGE_TYPES and not getattr(event, 'is_nudge', False)):
            event._record_command = partial(record, stamp, log_data['user_id'], log_data['group_id'])
        self._push_web_log(
            'message',
            {
                **log_data,
                'timestamp': stamp,
                'appid': appid,
                'bot_name': bot.name,
                'bot_qq': getattr(bot, 'robot_qq', '') or '',
                'event_type': event.event_type,
            },
        )

    # ==================== 事件入口 ====================

    def _prepare_event(self, event, *, transport='internal', session_id=None):
        if event._group_lifecycle_prepared:
            return
        if self.get_bot(event.appid) is not None:
            self._hook_manager.group_lifecycle.prepare(event, transport=transport, session_id=session_id)

    async def _on_event(self, event):
        interaction = event if event.event_type == INTERACTION_CREATE else None
        appid = event.appid
        bot = self.get_bot(appid)
        if not bot:
            return

        # 内置传输在调度前登记顺序；此处为自定义适配器保留回退。
        self._prepare_event(event)
        await self._hook_manager.group_lifecycle.wait(event)
        if event.event_type in RETIRED_GROUP_EVENTS:
            return

        # 去重
        if cfg.get_bot_setting(appid, 'dedup.enabled', False):
            dedup = self._dedup.get(appid)
            if dedup is None:
                dedup = self._dedup[appid] = _EventDedup()
            msg_idx = None
            if event.event_type == C2C_MESSAGE_CREATE and event.user_openid and event.message_reference_id:
                msg_idx = ('c2c_msg_idx', event.user_openid, event.message_reference_id)
            if dedup.is_dup(event.message_id, event.event_id, msg_idx):
                return

        # union_id 交换
        if event.user_id and event.union_openid:
            need_swap = (
                cfg.get_bot_setting(appid, 'identity.use_union_id_for_group', False)
                if event.is_group
                else cfg.get_bot_setting(appid, 'identity.use_union_id_for_channel', True)
                if event.is_channel
                else cfg.get_bot_setting(appid, 'identity.use_union_id_for_group', False)
            )
            if need_swap:
                if (
                    event.event_type == C2C_MESSAGE_CREATE
                    and isinstance(event.union_openid, str)
                    and event.user_openid
                    and event.user_openid != event.union_openid
                ):
                    try:
                        await bot.log_service.remember_c2c_openid(event.union_openid, event.user_openid)
                    except Exception as e:
                        report_error(FRAMEWORK, '记录单聊 OpenID', e, context={'appid': appid})
                event.user_id, event.union_openid, _ = IdentityHelper.swap_ids(event.raw_user_id, event.union_openid, True)

        hooks = self._hook_manager
        try:
            if hooks.has('before_event'):
                # 仅在管道放行且校验通过后替换，拦截时后置钩子仍能收到原事件。
                prepared = await hooks.pipeline('before_event', event)
                if prepared is None:
                    return
                if prepared.appid != appid:
                    raise ValueError('before_event hook must preserve appid')
                event = prepared
            await self._process_event(bot, event, interaction)
        finally:
            if hooks.has('after_event'):
                # 即使提前拦截，也不让后置回调延迟原始按钮的应答。
                if interaction is not None:
                    interaction.finish_dispatch()
                # 原地改写 appid 不能让其他机器人的订阅者收到本次事件。
                event.appid = appid
                await hooks.emit('after_event', event)

    async def _process_event(self, bot, event, interaction):
        appid = event.appid
        et = event.event_type

        # 生命周期事件
        lc = self._LIFECYCLE_HANDLERS.get(et)
        if lc:
            await lc(self, bot, event)
            if self._plugin_manager:
                try:
                    await self._plugin_manager.dispatch(event, bot.sender, wait_handlers=True)
                except Exception as e:
                    report_error(
                        FRAMEWORK,
                        '事件分发',
                        e,
                        context={'appid': appid, 'event_type': et, 'user_id': event.user_id},
                    )
            return

        # 静默事件
        if et in SILENT_TYPES:
            raw_json = json.dumps(event.raw, ensure_ascii=False)
            bot.log_service.add_sync(
                'lifecycle',
                {
                    'type': et,
                    'user_id': event.user_id or '',
                    'group_id': event.group_id or '',
                    'extra': raw_json,
                },
            )
            self._push_web_log(
                'event',
                {
                    'appid': appid,
                    'event_type': et,
                    'content': raw_json,
                    'raw_message': raw_json,
                    'bot_name': bot.name,
                },
            )
            return

        # 未预设事件
        if et not in MESSAGE_TYPES and et != INTERACTION_CREATE:
            raw_json = json.dumps(event.raw, ensure_ascii=False)
            report_error(
                FRAMEWORK,
                '未知事件',
                f'收到未预设事件类型: {et}',
                context={'appid': appid, 'event_type': et, 'raw': raw_json},
            )

        # 消息日志 + 用户追踪
        if et in MESSAGE_TYPES or et == INTERACTION_CREATE:
            self._record_message_event(bot, event, appid)
            if event.user_id:
                pending = self._enqueue_track(bot, event, appid)
                if pending is not None:
                    # 当前入口承担暂存重试的背压；插件可以独立执行并决定按钮应答。
                    async with asyncio.TaskGroup() as tasks:
                        tasks.create_task(pending)
                        try:
                            await self._dispatch_message_event(bot, event, appid)
                        finally:
                            if interaction is not None:
                                interaction.finish_dispatch()
                    return

        await self._dispatch_message_event(bot, event, appid)

    async def _dispatch_message_event(self, bot, event, appid):
        et = event.event_type
        if et == GROUP_MESSAGE_CREATE and event.group_id:
            full_access = self._record_full_access_group(bot, event.group_id)
            admin = None
            if event.is_at_self and event.bot_member_role in ('admin', 'owner'):
                admin = self._record_bot_admin(bot, event.group_id)
            if full_access or admin:
                # 队列已满时由当前入口等待提交，不能丢失只出现一次的权限信息。
                try:
                    await bot.log_service.db_execute_ops(tuple(op for op in (full_access, admin) if op))
                    bot.sender._forget_group_record(event.group_id)
                except Exception as e:
                    report_error(FRAMEWORK, '群状态记录', e, context={'appid': appid, 'group_id': event.group_id})

        # 全量群 @全体成员 跳过
        if et == GROUP_MESSAGE_CREATE and event.is_at_all:
            return

        # 屏蔽其他机器人发送的消息 (author.bot=true)
        if getattr(event, 'is_bot', False) and cfg.get_bot_setting(appid, 'non_at_message.ignore_bot_sender', False):
            return

        # 插件分发
        if not self._plugin_manager:
            return
        try:
            await self._plugin_manager.dispatch(event, bot.sender, wait_handlers=True)
        except Exception as e:
            ctx = {'appid': appid, 'event_type': et, 'user_id': event.user_id}
            report_error(FRAMEWORK, '事件分发', e, context=ctx)
            web_log_err_item = {'appid': appid, 'source': '事件分发', 'content': str(e), 'event_type': et}
            self._push_web_log('error', web_log_err_item)

    # ==================== 全量群记录 ====================

    def _record_full_access_group(self, bot, group_id):
        """记录实际收到全量消息的群，返回未能入队的写入。"""
        now = time.time()
        cache_key = (bot.appid, group_id)
        if self._full_access_cache.get(cache_key, 0) > now:
            self._full_access_cache.touch(cache_key)
            return
        op = (
            'INSERT INTO groups_users (group_id, is_full_access, in_group) VALUES (?, 1, 1) '
            'ON CONFLICT(group_id) DO UPDATE SET is_full_access=1 '
            "WHERE in_group=1 AND recv_msg_setting IN ('', 'all')",
            (group_id,),
        )
        if not bot.log_service.db_queue(*op):
            return op
        _remember_expiry(self._full_access_cache, cache_key, _FULL_ACCESS_CACHE_TTL, now=now)

    def _record_bot_admin(self, bot, group_id):
        """记录机器人在该群为管理员，返回未能入队的写入。"""
        op = (
            'INSERT INTO groups_users (group_id, is_admin, in_group) VALUES (?, 1, 1) '
            'ON CONFLICT(group_id) DO UPDATE SET is_admin=1 '
            "WHERE in_group=1 AND bot_member_role IN ('', 'admin', 'owner')",
            (group_id,),
        )
        if not bot.log_service.db_queue(*op):
            return op

    def get_full_access_groups(self):
        """从所有 bot 的 data.db 拉取全量群记录 (含所属 appid)"""
        rows = []
        for appid, bot in self._bots.items():
            try:
                bot_rows = bot.log_service.query_data(
                    'SELECT group_id, group_name, group_member_num, in_group, allow_proactive_msg '
                    'FROM groups_users WHERE is_full_access=1 AND in_group=1'
                )
            except Exception as e:
                log.debug(f'读取全量群记录失败 {appid}: {e}')
                continue
            rows.extend(
                {
                    'group_id': r['group_id'],
                    'group_name': str(r.get('group_name') or ''),
                    'group_member_num': int(r.get('group_member_num') or 0),
                    'in_group': bool(r.get('in_group', 1)),
                    'allow_proactive_msg': bool(r.get('allow_proactive_msg')),
                    'appid': appid,
                }
                for r in bot_rows
                if r.get('group_id')
            )
        return rows

    # ==================== 生命周期 ====================

    def _log_lifecycle(self, bot, log_type, extra=None, raw_event=None):
        entry = {'type': log_type, 'user_id': '', 'group_id': '', 'timestamp': now_str()}
        if extra:
            entry.update(extra)
        if raw_event:
            raw_json = json.dumps(raw_event, ensure_ascii=False)
            entry['extra'] = raw_json
        bot.log_service.add_sync('lifecycle', entry)
        web_entry = {'appid': bot.appid, 'bot_name': bot.name, **entry}
        if raw_event:
            web_entry['raw_message'] = entry['extra']
        self._push_web_log('lifecycle', web_entry)

    async def _handle_group_add(self, bot, event):
        gid = event.group_id or ''
        if gid:
            should_refresh = False
            async with self._group_lock(gid):
                existing = await bot.log_service.db_fetch_one(
                    'SELECT in_group FROM groups_users WHERE group_id=?', (gid,))
                if existing:
                    await bot.log_service.db_execute(
                        'UPDATE groups_users SET in_group=1 WHERE group_id=?',
                        (gid,),
                    )
                    should_refresh = not existing['in_group']
                else:
                    # 先占位，避免同一新群的重复事件并发触发受限接口。
                    await bot.log_service.db_execute(
                        'INSERT OR IGNORE INTO groups_users (group_id, in_group) VALUES (?, 1)',
                        (gid,),
                    )
                    should_refresh = True
            bot.sender._forget_group_record(gid)
            if should_refresh:
                spawn(bot.sender.refresh_group_info(gid))
        self._log_lifecycle(
            bot,
            'group_add',
            {'group_id': gid, 'user_id': event.user_id or ''},
            raw_event=event.raw,
        )
        await self._lifecycle_reply(
            bot,
            event,
            'welcome.group_welcome',
            'welcome',
            {'group_id': gid},
        )

    async def _handle_group_del(self, bot, event):
        if event.group_id:
            await bot.sender._mark_group_left(event.group_id)
            self._full_access_cache.pop((bot.appid, event.group_id), None)
        self._log_lifecycle(
            bot,
            'group_del',
            {'group_id': event.group_id or '', 'user_id': event.user_id or ''},
            raw_event=event.raw,
        )

    async def _handle_group_member_add(self, bot, event):
        gid, uid = event.group_id or '', event.user_id or ''
        if gid and uid:
            await self._persist_group_member_change(bot, gid, uid, adding=True)
        self._log_lifecycle(bot, 'group_member_add', {'group_id': gid, 'user_id': uid}, raw_event=event.raw)

    async def _handle_group_member_remove(self, bot, event):
        gid, uid = event.group_id or '', event.user_id or ''
        if gid and uid:
            await self._persist_group_member_change(bot, gid, uid, adding=False)
        self._log_lifecycle(bot, 'group_member_del', {'group_id': gid, 'user_id': uid}, raw_event=event.raw)

    async def _persist_group_member_change(self, bot, group_id, user_id, *, adding):
        try:
            if adding:
                changed = await bot.log_service.group_member_touch(group_id, user_id, _today_str(), adjust_count=True)
            else:
                changed = await bot.log_service.group_member_remove(group_id, user_id, adjust_count=True)
            if changed:
                bot.sender._forget_group_record(group_id)
        except Exception as e:
            report_error(
                FRAMEWORK, '群成员记录' if adding else '群成员移除', e,
                context={'group_id': group_id, 'user_id': str(user_id)},
            )

    async def _handle_group_state_change(self, bot, event):
        """先提交变更，再通知面板和插件。无需额外调用受限的 bot_state 接口。"""
        gid = event.group_id
        et = event.event_type
        state = {}
        if gid:
            try:
                if et == GROUP_MEMBER_ROLE_CHANGE and event.member_openid and event.member_role in ('owner', 'admin', 'member'):
                    snapshot = await bot.log_service.group_bot_role_change(gid, event.member_openid, event.member_role, event.admin_permissions)
                    state = {'bot_member_role': event.member_role, 'is_admin': event.member_role in ('admin', 'owner'), 'admin_permissions': snapshot}
                elif et == GROUP_BOT_PERMISSION_CHANGE and event.changes:
                    state = {'admin_permissions': await bot.log_service.group_bot_permission_change(gid, event.changes)}
                elif et == GROUP_BOT_PROACTIVE_MSG_CHANGE and event.allow_proactive_msg is not None:
                    state = {'allow_proactive_msg': event.allow_proactive_msg}
                elif et == GROUP_BOT_RECV_SCOPE_CHANGE and event.recv_msg_setting:
                    state = {'recv_msg_setting': event.recv_msg_setting, 'is_full_access': event.recv_msg_setting == 'all'}
                    self._full_access_cache.pop((bot.appid, gid), None)
                if state and et in (GROUP_BOT_PROACTIVE_MSG_CHANGE, GROUP_BOT_RECV_SCOPE_CHANGE):
                    await bot.log_service.db_upsert('groups_users', {'group_id': gid, **state}, ('group_id',))
                if state:
                    bot.sender._forget_group_record(gid)
            except Exception as exc:
                state = {}
                report_error(FRAMEWORK, '群状态同步', exc, context={'appid': bot.appid, 'group_id': gid, 'event_type': et})
        self._log_lifecycle(bot, et.lower(), {
            'group_id': gid or '', 'user_id': event.user_id or '', 'group_state': state,
            'group_notice': summarize_group_change(event),
        }, raw_event=event.raw)

    async def _handle_group_join_request(self, bot, event):
        self._log_lifecycle(bot, 'group_join_request', {
            'group_id': event.group_id or '',
            'user_id': event.user_id or '',
            'join_request_id': event.join_request_id or '',
            'username': event.username or '',
            'apply_at': event.apply_at or '',
            'apply_source': event.apply_source or '',
            'verify_method': event.verify_method or '',
            'review_qa_list': event.review_qa_list or [],
            'auto_approved': event.auto_approved or {},
        }, raw_event=event.raw)

    async def _handle_friend_add(self, bot, event):
        uid = event.user_id or ''
        sharer_id = event.sharer_id or ''
        scene = event.scene or 0
        if uid:
            await bot.log_service.db_execute('INSERT OR IGNORE INTO members (user_id) VALUES (?)', (uid,))
            if sharer_id:
                try:
                    await bot.log_service.share_record(sharer_id, uid, scene)
                except Exception as e:
                    report_error(FRAMEWORK, '好友邀请记录', e, context={'appid': event.appid})
        self._log_lifecycle(bot, 'friend_add', {'user_id': uid}, raw_event=event.raw)
        await self._lifecycle_reply(bot, event, 'welcome.friend_add_message', 'friend_add', {'user_id': uid})

    async def _handle_friend_del(self, bot, event):
        uid = event.user_id or ''
        if uid:
            await bot.log_service.friend_row_delete(uid)
        self._log_lifecycle(bot, 'friend_del', {'user_id': uid}, raw_event=event.raw)

    async def _handle_private_msg_setting(self, bot, event):
        uid = event.raw_user_id or event.user_id or ''
        if uid and event.allow_proactive_msg is not None:
            try:
                await bot.log_service.set_private_push(uid, event.allow_proactive_msg)
            except Exception as exc:
                report_error(FRAMEWORK, '单聊推送状态同步', exc, context={'appid': event.appid, 'user_id': uid, 'event_type': event.event_type})
        self._log_lifecycle(bot, event.event_type.lower(), {'user_id': uid}, raw_event=event.raw)

    async def _handle_subscribe_status(self, bot, event):
        try:
            await bot.log_service.subscribe_record(
                event.subscribe_results, event.group_id or '', event.user_id or '')
        except Exception as e:
            report_error(FRAMEWORK, '订阅记录', e, context={'appid': event.appid})
        self._log_lifecycle(
            bot, 'subscribe_status',
            {'group_id': event.group_id or '', 'user_id': event.user_id or ''},
            raw_event=event.raw,
        )

    async def _lifecycle_reply(self, bot, event, cfg_key, template, tvars):
        """生命周期欢迎消息 (复用)"""
        if cfg.get_bot_setting(event.appid, cfg_key, False):
            try:
                await bot.sender.reply(event, template_name=template, template_vars=tvars)
            except Exception as e:
                report_error(FRAMEWORK, cfg_key, e, context={'appid': event.appid})

    _LIFECYCLE_HANDLERS = {
        GROUP_ADD_ROBOT: _handle_group_add,
        GROUP_DEL_ROBOT: _handle_group_del,
        GROUP_MEMBER_ADD: _handle_group_member_add,
        GROUP_MEMBER_REMOVE: _handle_group_member_remove,
        GROUP_MEMBER_ROLE_CHANGE: _handle_group_state_change,
        GROUP_BOT_PERMISSION_CHANGE: _handle_group_state_change,
        GROUP_BOT_PROACTIVE_MSG_CHANGE: _handle_group_state_change,
        GROUP_BOT_RECV_SCOPE_CHANGE: _handle_group_state_change,
        GROUP_JOIN_REQUEST: _handle_group_join_request,
        FRIEND_ADD: _handle_friend_add,
        FRIEND_DEL: _handle_friend_del,
        C2C_MSG_REJECT: _handle_private_msg_setting,
        C2C_MSG_RECEIVE: _handle_private_msg_setting,
        SUBSCRIBE_MESSAGE_STATUS: _handle_subscribe_status,
    }

    # ==================== 用户/群组追踪 ====================

    async def _run_side_tasks(self, item):
        """wakeup + 群组记录 (复用)"""
        tasks = []
        if item.is_direct and item.active_date:
            logs = item.bot.log_service
            update_at = getattr(logs, 'wakeup_update_at', None)
            tasks.append(update_at(item.uid, item.active_date) if update_at else logs.wakeup_update(item.uid))
        if item.gid and item.gid != 'c2c':
            tasks.append(
                item.bot.log_service.group_member_touch(
                    item.gid, item.uid, item.active_date, item.member_role, is_bot=item.is_bot,
                )
            )
        if len(tasks) == 1:
            await tasks[0]
        elif tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException):
                    raise result

    def _prune_event_caches(self, now):
        if now < self._cache_clean_ts:
            return
        more_users = _prune_expired_entries(self._known_users, now)
        more_groups = _prune_expired_entries(self._full_access_cache, now)
        self._cache_clean_ts = now if more_users or more_groups else now + _CACHE_PRUNE_INTERVAL

    async def _expire_idle_event_caches(self):
        """无新消息或已停用的机器人也应释放过期数据。固定截止时间，分批让出事件循环。"""
        now = time.time()
        for cache in (self._track_recent, self._known_users, self._full_access_cache):
            await _expire_idle_cache(cache, now)
        for appid, dedup in tuple(self._dedup.items()):
            await dedup.expire(now)
            if not dedup._seen and self._dedup.get(appid) is dedup:
                del self._dedup[appid]

    async def _track_user(self, item, *, durable=False):
        uid = item.uid
        bot = item.bot
        now = time.time()

        self._prune_event_caches(now)

        user_key = (item.appid, uid)
        known = self._known_users.get(user_key, 0) > now
        if known:
            self._known_users.touch(user_key)
        welcome_enabled = (
            not known
            and item.reply_event is not None
            and cfg.get_bot_setting(item.appid, 'welcome.new_user_welcome', False)
        )
        if not welcome_enabled:
            if durable or item.username or not known:
                if durable or not bot.log_service.db_queue(_TRACK_USER_SQL, (uid, item.username)):
                    await bot.log_service.db_execute(_TRACK_USER_SQL, (uid, item.username))
                if not known and not self._track_stopped:
                    _remember_expiry(self._known_users, user_key, _USER_CACHE_TTL)
            await self._run_side_tasks(item)
            return

        # 群成员写回在后台并行进行，不阻塞新用户欢迎。
        side_task = asyncio.create_task(self._run_side_tasks(item))
        registered = False
        try:
            total = await bot.log_service.register_user_for_welcome(uid, item.username)
            registered = True
            if not self._track_stopped:
                _remember_expiry(self._known_users, user_key, _USER_CACHE_TTL)
            if total is not None:
                reply_event = Event()
                for name, value in item.reply_event.items():
                    setattr(reply_event, name, value)
                await bot.sender.reply(
                    reply_event,
                    template_name='user_welcome',
                    template_vars={'user_id': uid, 'user_count': str(total)},
                )
        except Exception as e:
            if durable or not registered:
                raise
            report_error(FRAMEWORK, '新用户欢迎', e, context={'appid': item.appid})
        finally:
            await side_task

    def _group_lock(self, group_id):
        """取或建群级写锁 (建群占位等竞态场景使用)"""
        lock = self._group_locks.get(group_id)
        if lock is None:
            lock = self._group_locks[group_id] = asyncio.Lock()
        return lock
