#!/usr/bin/env python
"""SQLite 日志 + 数据服务 — LogService / SharedLogService"""

import asyncio
import json
import os
import sqlite3
from datetime import datetime, timedelta
from itertools import groupby
from queue import Full

from core.base.cache import ExpiringCache
from core.base.logger import SERVICE, get_logger, now_str, on_error
from core.base.metrics import counter
from core.base.tasks import spawn
from core.storage._base import _DATE_DIR_RE, _BaseLogService, _BatchQueue
from core.storage._schema import (
    _QUEUE_MAXSIZE,
    ALL_TYPES,
    CommandUse,
    _json_field,
)
from core.storage.chat_index_cleanup import clean_chat_indexes
from core.storage.group_profile import admin_permissions, may_remove_member
from core.storage.members import build_member_entry, merge_member_page_rows
from core.storage.message_stats import backfill_message_stats, empty_message_stats, read_message_stats
from core.storage.share import ShareMixin
from core.storage.subscribe import SubscribeMixin
from core.storage.wakeup import WakeupMixin

log = get_logger(SERVICE, '日志')
_DATA_BATCH_SIZE = 1000  # 后台事务分批提交，让插件确认写入有机会穿插执行。
# 回复使用原生 OpenID。先利用反向索引确认已知地址，避免缓存未命中时逐日扫描历史消息。
# Union ID 映射优先，空字符串仍表示已失效。
_C2C_OPENID_QUERY = """
    SELECT COALESCE(
        (SELECT user_openid FROM c2c_openids WHERE union_openid=?1),
        (SELECT user_openid FROM c2c_openids WHERE user_openid=?1 LIMIT 1)
    ) AS user_openid
"""
_C2C_OPENID_LOG_QUERY = """
    WITH received AS (
        SELECT id, CASE WHEN json_valid(raw_message) THEN raw_message END AS raw
        FROM log
        WHERE user_id=? AND group_id IN ('', 'c2c') AND direction='receive' AND raw_message<>''
    )
    SELECT openid FROM (
        SELECT id, COALESCE(NULLIF(json_extract(raw, '$.d.author.user_openid'), ''),
                            json_extract(raw, '$.d.author.id')) AS openid
        FROM received
        WHERE json_extract(raw, '$.t')='C2C_MESSAGE_CREATE'
          AND json_extract(raw, '$.d.author.union_openid')=?
    )
    WHERE typeof(openid)='text' AND openid NOT IN ('', ?)
    ORDER BY id DESC LIMIT 1
"""


class LogService(_BaseLogService, ShareMixin, WakeupMixin, SubscribeMixin):
    """SQLite 日志服务 (每个 bot 一个实例, 异步)"""

    def __init__(
        self,
        base_dir,
        appid,
        wal_mode=True,
        insert_interval=2,
        batch_size=0,
        retention_days=5,
    ):
        super().__init__(
            os.path.join(base_dir, str(appid)),
            wal_mode,
            insert_interval,
            batch_size,
            retention_days,
            ALL_TYPES,
        )
        self._appid = str(appid)
        self._log_tag = self._appid
        self._data_write_queue = _BatchQueue(maxsize=_QUEUE_MAXSIZE)
        self._flush_queues['_data'] = self._data_write_queue
        self._data_pending = []
        self._track_batch = None
        self._message_stats_loop = None
        self._message_stats_jobs = {}
        self._c2c_openids = ExpiringCache(4096, adaptive=True)

    async def start(self):
        """启动日志服务"""
        self._message_stats_loop = asyncio.get_running_loop()
        await self._run_io(self._ensure_today_message_schema)
        # 昨日库结构/索引后台预热, 避免首次统计查询时现场建索引
        spawn(self._run_io(self._warm_yesterday_message_schema))
        await self._start_tasks()
        for day in (datetime.now(), datetime.now() - timedelta(days=1)):
            self._start_message_stats_backfill(day.strftime('%Y-%m-%d'))

    def message_statistics(self, date=None, *, before=None):
        """线程中读取汇总；旧库补算交给后台，HTTP 请求不等待扫库。"""
        date = date or datetime.now().strftime('%Y-%m-%d')
        path = self._resolve_db_path('message', date)
        if not os.path.isfile(path):
            return empty_message_stats()
        try:
            with self._locked_conn(path, 'message', read_only=True) as conn:
                conn.execute('BEGIN')
                try:
                    stats = read_message_stats(conn, before=before)
                finally:
                    conn.rollback()
        except FileNotFoundError:
            return empty_message_stats()
        if stats['pending'] and self._message_stats_loop is not None and self._message_stats_loop.is_running():
            self._message_stats_loop.call_soon_threadsafe(self._start_message_stats_backfill, date)
        return stats

    def _start_message_stats_backfill(self, date):
        if not self._accepting or date in self._message_stats_jobs:
            return
        task = asyncio.create_task(self._backfill_message_statistics(date))
        self._message_stats_jobs[date] = task
        self._tasks.append(task)

        def finished(done):
            self._message_stats_jobs.pop(date, None)
            self._tasks.remove(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)

    async def _backfill_message_statistics(self, date):
        path = self._resolve_db_path('message', date)
        if not os.path.isfile(path):
            return
        try:
            while self._accepting:
                if await self._run_write(path, self._backfill_message_stats_sync, path):
                    return
                await asyncio.sleep(0.05)  # 每批释放写锁，让消息落库优先穿插。
        except Exception as exc:
            log.warning(f'[{self._appid}] {date} 消息统计补算失败，下次查询重试: {exc}')

    def _backfill_message_stats_sync(self, path):
        with self._transaction(path, 'message') as conn:
            return backfill_message_stats(conn)

    def _ensure_today_message_schema(self):
        """启动时主动校验当天 message.db 结构。"""
        self._ensure_schema(self._resolve_db_path('message'), 'message')

    def _warm_yesterday_message_schema(self):
        """预热昨日 message.db (补建缺失索引供同期对比查询)"""
        try:
            yesterday = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
            db_path = self._resolve_db_path('message', yesterday)
            if os.path.isfile(db_path):
                self._ensure_schema(db_path, 'message')
        except Exception as e:
            log.warning(f'[{self._log_tag}] 昨日消息库预热失败: {e}')

    async def shutdown(self):
        """关闭日志服务, 刷写缓冲"""
        await self._shutdown_base()
        log.info(f'[{self._appid}] 日志服务已关闭')

    async def add(self, log_type, data):
        """添加日志条目到队列 (队列满时丢弃, 不阻塞)"""
        if not self.add_sync(log_type, data):
            return False
        # DAU 立即刷写 (异步后台, 不阻塞调用方)
        if log_type == 'dau':
            self._flush_job(log_type)
        return True

    def query_data(self, sql, params=()):
        """同步查询 data.db (users/groups/members 表)"""
        return self.query('data', sql, params)

    def _extract_row(self, log_type, data):
        """dict → INSERT 参数元组"""
        ts = data['timestamp'] if 'timestamp' in data else now_str()
        if log_type == 'message':
            if isinstance(data.get('_command_use'), CommandUse):
                return data['_command_use']
            def _s(v): return str(v) if not isinstance(v, str) else v
            return (
                ts,
                _s(data.get('message_id', '')),
                _s(data.get('reference_id', '')),
                _s(data.get('user_id', '')),
                _s(data.get('group_id', '')),
                _s(data.get('content', '')),
                _s(data.get('raw_message', '')),
                _s(data.get('plugin_name', '')),
                _s(data.get('direction', '')),
                1 if data.get('at_bot', True) else 0,
                _json_field(data, 'context', ''),
                int(bool(data.get('command_tracked'))),
                _json_field(data, 'nudge') if data.get('nudge') else None,
                _s(data['raw_user_id']) if data.get('raw_user_id') is not None else None,
                # 有原文时历史接口直接从中提取附件，避免重复保存链接。
                _json_field(data, 'group_files') if data.get('group_files') and not data.get('raw_message') else None,
            )
        common = self._extract_common_row(log_type, data, ts)
        if common:
            return common
        if log_type == 'dau':
            return (
                data.get('date', datetime.now().strftime('%Y-%m-%d')),
                data.get('active_users', 0),
                data.get('active_groups', 0),
                data.get('total_messages', 0),
                data.get('private_messages', 0),
                data.get('received_messages', 0),
                data.get('sent_messages', 0),
                data.get('group_join_count', 0),
                data.get('group_leave_count', 0),
                data.get('friend_add_count', 0),
                data.get('friend_remove_count', 0),
                _json_field(data, 'message_stats_detail'),
                _json_field(data, 'user_stats_detail'),
                _json_field(data, 'command_stats_detail'),
            )
        if log_type == 'lifecycle':
            return (
                ts,
                data.get('type', ''),
                data.get('user_id', ''),
                data.get('group_id', ''),
                data.get('extra', ''),
            )
        return None

    def record_command(self, timestamp, user_id, group_id, name):
        """已入队时立即返回；队列满时由处理该消息的协程等待准入。"""
        entry = {'timestamp': timestamp, '_command_use': CommandUse(user_id, group_id, name, timestamp)}
        if self.add_sync('message', entry):
            return True
        return self._admit_command(entry)

    async def _admit_command(self, entry):
        delay = 0.1
        while self._accepting:
            flushed = await self._flush_type('message')
            if self.add_sync('message', entry):
                return True
            if not flushed:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 5)
        raise RuntimeError('命令记账在日志服务关闭后仍未能入队')

    def _has_backlog(self):
        return super()._has_backlog() or bool(self._data_pending) or not self._data_write_queue.empty()

    def _pending_details(self):
        details = super()._pending_details()
        if self._data_pending or not self._data_write_queue.empty():
            path = self._resolve_db_path('data')
            details.append(f'{path} (未提交 {len(self._data_pending)} 条，待分批 {self._data_write_queue.qsize()} 条)')
        return details

    def db_queue(self, sql, params=()):
        """非阻塞入队；返回是否接受。需提交确认/原子事务时用 db_execute / db_execute_ops。"""
        with self._queue_lock:
            if not self._accepting:
                return False
            try:
                self._data_write_queue.put_nowait((sql, params))
                return True
            except Full:
                counter('data_queue_rejected')
                return False

    async def _flush_type_inner(self, log_type):
        if log_type != '_data':
            return await super()._flush_type_inner(log_type)
        ops = self._data_pending
        if not ops and self._data_write_queue.empty():
            return True
        remaining = max(self._batch_size or 10000, len(ops))
        try:
            while remaining > 0:
                await self._run_write(
                    self._resolve_db_path('data'), self._flush_data_queue_sync,
                    ops, min(remaining, _DATA_BATCH_SIZE), draining=True,
                )
                remaining -= len(ops)
                ops.clear()  # 已提交批次不重试，失败批次仍保留在 ops 中。
                if self._data_write_queue.empty():
                    break
        except Exception as exc:
            counter('data_flush_failures')
            log.error(f'[{self._appid}] data.db 刷写失败，保留批次重试: {exc}')
            return False
        return True

    def _flush_data_queue_sync(self, ops, limit):
        if not ops:
            ops.extend(self._data_write_queue.take(limit))
        with self._transaction(self._resolve_db_path('data'), 'data') as conn:
            # 仅合并相邻同 SQL；保留 INSERT→DELETE→INSERT 等业务顺序。
            for sql, adjacent in groupby(ops, key=lambda op: op[0]):
                conn.executemany(sql, (params for _, params in adjacent))

    async def db_execute(self, sql, params=()):
        """执行写操作, 返回 lastrowid"""
        return await self._run_write(self._resolve_db_path('data'), self._db_execute_sync, sql, params)

    async def _flush_before_removal(self):
        """先落盘已排队的用户或群登记，防止旧 INSERT 在删除后重建记录。"""
        if '_data' in self._flush_jobs:
            await self._flush_type('_data')
        pending = len(self._data_pending) + self._data_write_queue.qsize()
        for _ in range(0, pending, self._batch_size or 10000):
            if not await self._flush_type('_data'):
                raise RuntimeError('清理失效记录前写入 data.db 失败')

    async def friend_row_delete(self, user_id, *, delete_user=False, invalidate_mapping=True):
        """移除好友及其别名。仅用户不存在时删除资料。"""
        if not user_id:
            return
        if delete_user:
            await self._flush_before_removal()
        aliases = await self._run_write(
            self._resolve_db_path('data'), self._delete_friend_sync, user_id, delete_user, invalidate_mapping,
        )
        for alias in aliases:
            self._c2c_openids.put(alias, '', 3600)

    def _delete_friend_sync(self, user_id, delete_user, invalidate_mapping):
        with self._transaction(self._resolve_db_path('data'), 'data') as conn:
            aliases = [row[0] for row in conn.execute('SELECT union_openid FROM c2c_openids WHERE user_openid=?', (user_id,))]
            ids = [(user_id,), *((alias,) for alias in aliases)]
            conn.executemany('DELETE FROM members WHERE user_id=?', ids)
            if delete_user:
                conn.executemany('DELETE FROM users WHERE user_id=?', ids)
            if not invalidate_mapping:
                return ()
            if aliases:
                # 空值表示关系已失效，防止从旧日志重新补出过期地址。收到新的单聊后再覆盖。
                conn.execute("UPDATE c2c_openids SET user_openid='' WHERE user_openid=?", (user_id,))
            return aliases

    async def set_private_push(self, user_id, enabled):
        """单聊推送开关事件同时确认好友关系，名单统一使用原始 OpenID。"""
        if not user_id:
            return
        await self.db_execute_ops((
            ('INSERT INTO members (user_id, allow_proactive_msg) VALUES (?, ?) '
             'ON CONFLICT(user_id) DO UPDATE SET allow_proactive_msg=excluded.allow_proactive_msg',
             (user_id, int(enabled))),
            # 清除旧名单中的 Union ID 别名，避免同一好友收到两条推送。
            ('DELETE FROM members WHERE user_id<>? AND user_id IN '
             '(SELECT union_openid FROM c2c_openids WHERE user_openid=?)', (user_id, user_id)),
        ))

    async def can_push_to_friend(self, user_id):
        """按好友名单查询推送资格，同时支持已映射的 Union ID。"""
        if not user_id:
            return False
        return bool(await self.db_fetch_value(
            'SELECT allow_proactive_msg FROM members WHERE user_id=COALESCE('
            '(SELECT user_openid FROM c2c_openids WHERE union_openid=?), ?)', (user_id, user_id),
        ))

    async def _store_c2c_openid(self, union_openid, user_openid, *, from_history=False):
        sql = (
            'INSERT INTO c2c_openids (union_openid, user_openid) VALUES (?, ?) '
            'ON CONFLICT(union_openid) DO UPDATE SET user_openid=excluded.user_openid '
            'WHERE NOT ? AND user_openid<>excluded.user_openid'
        )
        # 开关事件可能早于映射。原始 OpenID 已有好友记录时，旧别名不能绕过推送开关。
        await self.db_execute_ops(
            ((sql, (union_openid, user_openid, from_history)),),
            on_change=(
                'DELETE FROM members WHERE user_id=?1 AND ?1<>?2 AND EXISTS (SELECT 1 FROM members WHERE user_id=?2)',
                (union_openid, user_openid),
            ),
        )

    async def remember_c2c_openid(self, union_openid, user_openid):
        """保存当前机器人的单聊地址，独立于原始消息日志的保留设置。"""
        if self._c2c_openids.get(union_openid) == user_openid:
            return
        await self._store_c2c_openid(union_openid, user_openid)
        self._c2c_openids.put(union_openid, user_openid, 3600)

    async def resolve_c2c_openid(self, user_id):
        """未知 ID 原样发送，已明确失效的 Union ID 返回 None。"""
        cached = self._c2c_openids.get(user_id)
        if cached is not None:
            return cached or None
        openid = await self.db_fetch_value(_C2C_OPENID_QUERY, (user_id,))
        if openid is None:
            logged_openid = await self._run_io(self._find_logged_c2c_openid, user_id)
            if logged_openid:
                # 收到新消息时可能已写入更新的映射，历史记录只用于补空。
                await self._store_c2c_openid(user_id, logged_openid, from_history=True)
                openid = await self.db_fetch_value(_C2C_OPENID_QUERY, (user_id,))
        cached = self._c2c_openids.get(user_id)
        if cached is not None:
            return cached or None
        if openid is None:
            self._c2c_openids.put(user_id, user_id, 30)
            return user_id
        self._c2c_openids.put(user_id, openid, 3600)
        return openid or None

    def _find_logged_c2c_openid(self, union_openid):
        try:
            days = sorted(os.listdir(self._base_dir), reverse=True)
        except FileNotFoundError:
            return None
        for day in days:
            if _DATE_DIR_RE.fullmatch(day):
                rows = self.query('message', _C2C_OPENID_LOG_QUERY, (union_openid,) * 3, date=day)
                if rows:
                    return rows[0]['openid']
        return None

    async def write_track_overflow(self, ops):
        """同一轮事件循环的溢出写入共用事务。每个调用者等待提交并获得自己的新增数。"""
        if not self._accepting:
            raise RuntimeError('SQLite 日志服务正在关闭')
        if self._track_batch is None:
            rows = []
            task = self._track_io(asyncio.create_task(self._commit_track_batch(rows)))
            self._track_batch = rows, task
        else:
            rows, task = self._track_batch
        index = len(rows)
        rows.append(ops)
        if len(rows) >= 64:
            self._track_batch = None
        try:
            return (await asyncio.shield(task))[index]
        except (sqlite3.IntegrityError, sqlite3.DataError, sqlite3.ProgrammingError, OverflowError):
            # 整批已回滚，隔离单条异常，其他用户仍能入队。
            return await self.db_execute_ops(ops)

    async def _commit_track_batch(self, rows):
        await asyncio.sleep(0)
        if self._track_batch is not None and self._track_batch[0] is rows:
            self._track_batch = None
        path = self._resolve_db_path('data')

        def commit():
            inserted = []
            with self._transaction(path, 'data') as conn:
                for insert, update in rows:
                    inserted.append(conn.execute(*insert).rowcount)
                    conn.execute(*update)
            return inserted

        return await self._run_write(path, commit, draining=True)

    async def read_track_overflow(self, *, count=False):
        """使用已初始化的连接，区分无待办数据与读盘失败。"""
        path = self._resolve_db_path('data')
        def read():
            with self._locked_conn(path, 'data') as conn:
                if count:
                    return conn.execute('SELECT COUNT(*) FROM track_overflow').fetchone()[0]
                cursor = conn.cursor()
                cursor.row_factory = sqlite3.Row
                return cursor.execute('SELECT * FROM track_overflow ORDER BY rowid LIMIT 32').fetchall()
        return await self._run_write(path, read)

    async def replay_group_tracking(self, rows, user_sql):
        """一页普通群消息在同一事务中登记并确认。单条数据异常时回到原逐条路径。"""
        path = self._resolve_db_path('data')

        def replay():
            added = removed = 0
            with self._transaction(path, 'data') as conn:
                for row in rows:
                    uid, gid = row['uid'], row['gid']
                    conn.execute(user_sql, (uid, row['username']))
                    ops = self._member_ops(gid, uid, row['active_date'], row['role'], '', row['is_bot'], keep_extra=True)
                    added += conn.execute(*ops[0]).rowcount
                    for op in ops[1:]:
                        conn.execute(*op)
                    removed += conn.execute(
                        'DELETE FROM track_overflow WHERE uid=? AND gid=? AND revision=?',
                        (uid, gid, row['revision']),
                    ).rowcount
            counter('group_member_writes', len(rows))
            if added:
                counter('group_member_new', added)
            return removed

        try:
            return await self._run_write(path, replay)
        except (sqlite3.IntegrityError, sqlite3.DataError):
            return None

    def _db_execute_sync(self, sql, params):
        with self._transaction(self._resolve_db_path('data'), 'data') as conn:
            cursor = conn.execute(sql, params)
            return cursor.lastrowid

    async def register_user_for_welcome(self, user_id, name):
        """仅首次登记返回包含该用户的总数，供欢迎消息使用。"""
        return await self._run_write(self._resolve_db_path('data'), self._register_user_for_welcome_sync, user_id, name)

    def _register_user_for_welcome_sync(self, user_id, name):
        with self._transaction(self._resolve_db_path('data'), 'data') as conn:
            inserted = conn.execute('INSERT OR IGNORE INTO users (user_id, name) VALUES (?, ?)', (user_id, name))
            if inserted.rowcount:
                return conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]
            if name:
                conn.execute("UPDATE users SET name=? WHERE user_id=? AND (name='' OR name IS NULL)", (name, user_id))
            return None

    async def db_execute_many(self, sql, params_list):
        return await self._run_write(self._resolve_db_path('data'), self._db_execute_many_sync, sql, params_list)

    def _db_execute_many_sync(self, sql, params_list):
        with self._transaction(self._resolve_db_path('data'), 'data') as conn:
            conn.executemany(sql, params_list)

    async def db_execute_ops(self, ops, *, on_change=None):
        """在单个事务中执行多条语句, 返回首条语句的 rowcount。

        首条语句影响了行时，在同一事务末尾执行可选的 on_change 语句。
        """
        return await self._run_write(self._resolve_db_path('data'), self._db_execute_ops_sync, ops, on_change)

    def _db_execute_ops_sync(self, ops, on_change=None):
        with self._transaction(self._resolve_db_path('data'), 'data') as conn:
            first = 0
            for index, (sql, params) in enumerate(ops):
                cursor = conn.execute(sql, params)
                if index == 0:
                    first = cursor.rowcount
            if first > 0 and on_change is not None:
                conn.execute(*on_change)
            return first

    async def db_execute_script(self, script):
        return await self._run_write(self._resolve_db_path('data'), self._db_execute_script_sync, script)

    def _db_execute_script_sync(self, script):
        # executescript 的显式事务语义仍由调用方提供，不改写脚本文本。
        with self._transaction(self._resolve_db_path('data'), 'data') as conn:
            conn.executescript(script)

    async def db_fetch_one(self, sql, params=()):
        return await self._run_read('data', self._db_fetch_one_sync, sql, params)

    def _db_fetch_one_sync(self, sql, params):
        rows = self.query('data', sql, params)
        return rows[0] if rows else None

    async def db_fetch_all(self, sql, params=()):
        return await self._run_read('data', self._db_fetch_all_sync, sql, params)

    def _db_fetch_all_sync(self, sql, params):
        return self.query('data', sql, params)

    async def db_fetch_value(self, sql, params=(), default=None):
        """查询单个值"""
        row = await self.db_fetch_one(sql, params)
        return list(row.values())[0] if row else default

    async def db_upsert(self, table, data, conflict_columns):
        """INSERT OR UPDATE"""
        columns = list(data.keys())
        values = list(data.values())
        placeholders = ','.join(['?'] * len(columns))
        col_str = ','.join(columns)
        update_cols = [c for c in columns if c not in conflict_columns]
        conflict_str = ','.join(conflict_columns)
        sql = f'INSERT INTO {table} ({col_str}) VALUES ({placeholders})'
        if update_cols:
            update_str = ','.join(f'{c}=excluded.{c}' for c in update_cols)
            sql += f' ON CONFLICT({conflict_str}) DO UPDATE SET {update_str}'
        else:
            sql += f' ON CONFLICT({conflict_str}) DO NOTHING'
        return await self.db_execute(sql, values)

    async def db_table_exists(self, table_name):
        row = await self.db_fetch_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        )
        return row is not None

    # ==================== 群成员 (group_members / bots) ====================
    #
    # 成员数据自 2.1.0 起一用户一行, 消息路径只写一行, 不再整群读写。
    # 所有写入都走 db_execute* (提交确认), 不使用可能静默丢弃的 db_queue。

    _MEMBER_INSERT_SQL = (
        'INSERT OR IGNORE INTO group_members '
        '(group_id, user_id, last_active, member_role, extra) VALUES (?,?,?,?,?)'
    )
    # 活跃时间或角色没有变化时不动库, 与迁移前的"当天重复消息跳过写入"一致
    _MEMBER_TOUCH_SQL = (
        'UPDATE group_members SET last_active=?, '
        "member_role=CASE WHEN ?<>'' THEN ? ELSE member_role END "
        'WHERE group_id=? AND user_id=? '
        "AND (last_active<? OR (last_active=? AND ?<>'' AND member_role<>?))"
    )
    # 成员同步路径: 整行覆盖 (含 extra), 角色为空时保留原值
    _MEMBER_UPDATE_SQL = (
        'UPDATE group_members SET last_active=?, '
        "member_role=CASE WHEN ?<>'' THEN ? ELSE member_role END, extra=? "
        'WHERE group_id=? AND user_id=?'
    )
    _MEMBER_SET_SQL = (
        'INSERT INTO group_members '
        '(group_id, user_id, last_active, member_role, extra) VALUES (?,?,?,?,?) '
        'ON CONFLICT(group_id, user_id) DO UPDATE SET '
        'last_active=excluded.last_active, member_role=excluded.member_role, '
        'extra=excluded.extra'
    )
    _BOT_MARK_SQL = (
        'INSERT OR IGNORE INTO bots (user_id, first_seen) VALUES (?, ?)'
    )
    _GROUP_ENSURE_SQL = (
        'INSERT OR IGNORE INTO groups_users (group_id, in_group) VALUES (?, 1)'
    )

    @staticmethod
    def _member_ops(group_id, user_id, last_active, member_role, extra, is_bot, keep_extra):
        """组装"插入判定 + 更新"语句序列; keep_extra=True 时不动已有 extra。"""
        ops = [
            (LogService._MEMBER_INSERT_SQL,
             (group_id, user_id, last_active, member_role, extra)),
            # 与迁移前一致: 成员事件会为未知群补一条群记录
            (LogService._GROUP_ENSURE_SQL, (group_id,)),
        ]
        if keep_extra:
            ops.append((
                LogService._MEMBER_TOUCH_SQL,
                (last_active, member_role, member_role, group_id, user_id,
                 last_active, last_active, member_role, member_role),
            ))
        else:
            ops.append((
                LogService._MEMBER_UPDATE_SQL,
                (last_active, member_role, member_role, extra, group_id, user_id),
            ))
        if is_bot:
            ops.append((LogService._BOT_MARK_SQL, (user_id, now_str())))
        return tuple(ops)

    async def group_member_touch(self, group_id, user_id, last_active,
                                 member_role='', is_bot=False, *, adjust_count=False):
        """记录成员活跃 (消息热路径)。返回是否为新成员。

        保留成员同步写入的其他字段 (extra)。仅明确的入群通知同步更新群人数。
        """
        group_id, user_id = str(group_id or ''), str(user_id or '')
        if not group_id or not user_id:
            return False
        ops = self._member_ops(
            group_id, user_id, str(last_active or ''),
            str(member_role or ''), '', is_bot, keep_extra=True,
        )
        increment = None
        if adjust_count:
            increment = ('UPDATE groups_users SET group_member_num=COALESCE(group_member_num,0)+1 WHERE group_id=?', (group_id,))
        added = await self.db_execute_ops(ops, on_change=increment) == 1
        counter('group_member_writes')
        if added:
            counter('group_member_new')
        return added

    async def group_member_set(self, group_id, user_id, last_active,
                               member_role='', extra='', is_bot=False):
        """整行写入一个成员 (成员同步路径)。返回是否为新成员。"""
        group_id, user_id = str(group_id or ''), str(user_id or '')
        if not group_id or not user_id:
            return False
        ops = self._member_ops(
            group_id, user_id, str(last_active or ''),
            str(member_role or ''), str(extra or ''), is_bot, keep_extra=False,
        )
        added = await self.db_execute_ops(ops) == 1
        counter('group_member_writes')
        return added

    async def group_member_remove(self, group_id, user_id, *, adjust_count=False, alias=None):
        """移除一个群成员，已知同一成员的另一种 ID 时一并清理，人数只减一次。"""
        group_id = str(group_id or '')
        decrement = None
        if adjust_count:
            decrement = ('UPDATE groups_users SET group_member_num=MAX(COALESCE(group_member_num,0)-1,0) WHERE group_id=?', (group_id,))
        removed = await self.db_execute_ops((
            ('DELETE FROM group_members WHERE group_id=? AND user_id IN (?,?)',
             (group_id, str(user_id or ''), alias)),
        ), on_change=decrement) > 0
        if removed:
            counter('group_member_removes')
        return removed

    async def group_member_rows(self, group_id):
        """读取成员原始行 (供成员同步合并), 返回 [dict]。"""
        return await self.db_fetch_all(
            'SELECT user_id, last_active, member_role, extra '
            'FROM group_members WHERE group_id=?',
            (str(group_id or ''),),
        )

    async def group_moderation_info(self, group_id, user_id):
        """单次索引点查同时读取机器人在群内的权限和目标成员的角色。"""
        row = await self.db_fetch_one(
            'SELECT g.in_group, g.is_admin, g.admin_permissions, g.owner_openid, g.owner_union_openid, '
            'm.user_id, m.last_active, m.member_role, m.extra, '
            'b.user_id IS NOT NULL AS is_bot FROM groups_users g '
            'LEFT JOIN group_members m ON m.group_id=g.group_id AND m.user_id=? '
            'LEFT JOIN bots b ON b.user_id=? WHERE g.group_id=?',
            (user_id, user_id, group_id),
        )
        if not row:
            return None
        if not row['user_id']:
            return row['in_group'], row['is_admin'], None
        member = build_member_entry(user_id, row['last_active'], row['member_role'], row['extra'], row['is_bot'])
        if user_id in (row['owner_openid'], row['owner_union_openid']):
            member['member_role'] = 'owner'
        member['can_remove'] = may_remove_member(row['admin_permissions'])
        return row['in_group'], row['is_admin'], member

    async def group_members_write(self, rows):
        """批量整行写入成员 (user_id, last_active, member_role, extra), 单事务。"""
        if not rows:
            return 0
        await self._run_write(self._resolve_db_path('data'), self._group_members_write_sync, rows)
        counter('group_member_writes', len(rows))
        return len(rows)

    def _group_members_write_sync(self, rows):
        """批量写成员并确保群元数据行存在。"""
        with self._transaction(self._resolve_db_path('data'), 'data') as conn:
            groups = dict.fromkeys(str(row[0]) for row in rows)
            conn.executemany(self._GROUP_ENSURE_SQL, ((gid,) for gid in groups))
            conn.executemany(self._MEMBER_SET_SQL, rows)

    async def group_members_merge_page(self, group_id, updates, bot_ids):
        """在一个写事务中按本页成员的主键读取、合并资料并登记机器人。"""
        if updates:
            written = await self._run_write(
                self._resolve_db_path('data'), self._merge_member_page_sync, group_id, updates, bot_ids
            )
            counter('group_member_writes', written)

    def _merge_member_page_sync(self, group_id, updates, bot_ids):
        with self._transaction(self._resolve_db_path('data'), 'data') as conn:
            # 先取得写事务，避免读到的 last_active/extra 被并发事件更新后再覆盖。
            conn.execute(self._GROUP_ENSURE_SQL, (group_id,))
            ids = list(updates)
            written = 0
            for offset in range(0, len(ids), 900):
                page = ids[offset:offset + 900]
                existing = conn.execute(
                    'SELECT user_id, last_active, member_role, extra FROM group_members '
                    'WHERE group_id=? AND user_id IN (SELECT value FROM json_each(?))',
                    (group_id, json.dumps(page, ensure_ascii=False)),
                )
                rows = merge_member_page_rows(group_id, {uid: updates[uid] for uid in page}, existing)
                conn.executemany(self._MEMBER_SET_SQL, rows)
                written += len(rows)
            if bot_ids:
                timestamp = now_str()
                conn.executemany(self._BOT_MARK_SQL, ((uid, timestamp) for uid in bot_ids))
            return written

    async def group_bot_mark(self, user_id):
        """登记机器人账号 (全局去重)。"""
        user_id = str(user_id or '')
        if not user_id:
            return
        await self.db_execute(self._BOT_MARK_SQL, (user_id, now_str()))

    async def group_bot_role_change(self, group_id, member_openid, role, permissions):
        """角色变更替换权限快照，同步机器人角色但不改变活跃日期和群人数。"""
        is_admin = role in ('admin', 'owner')
        snapshot = admin_permissions(permissions) if is_admin else []
        await self.db_execute_ops((
            ('INSERT INTO groups_users (group_id, is_admin, bot_member_role, admin_permissions) VALUES (?, ?, ?, ?) '
             'ON CONFLICT(group_id) DO UPDATE SET is_admin=excluded.is_admin, '
             'bot_member_role=excluded.bot_member_role, admin_permissions=excluded.admin_permissions',
             (group_id, int(is_admin), role, json.dumps(snapshot, ensure_ascii=False))),
            ('INSERT INTO group_members (group_id, user_id, member_role) VALUES (?, ?, ?) '
             'ON CONFLICT(group_id, user_id) DO UPDATE SET member_role=excluded.member_role',
             (group_id, member_openid, role)),
            (self._BOT_MARK_SQL, (member_openid, now_str())),
        ))
        return snapshot

    async def group_bot_permission_change(self, group_id, changes):
        """在同一个写事务中合并增量，避免并发的不同权限变更互相覆盖。"""
        path = self._resolve_db_path('data')

        def merge():
            with self._transaction(path, 'data') as conn:
                conn.execute(self._GROUP_ENSURE_SQL, (group_id,))
                row = conn.execute('SELECT admin_permissions FROM groups_users WHERE group_id=?', (group_id,)).fetchone()
                snapshot = admin_permissions(row[0], changes)
                conn.execute('UPDATE groups_users SET admin_permissions=? WHERE group_id=?', (json.dumps(snapshot, ensure_ascii=False), group_id))
                return snapshot

        return await self._run_write(path, merge)

    # ---- 读取接口 ----
    # 每个接口都提供同步实现 (插件在工作线程中直接调用) 与异步包装 (框架内部用),
    # 让调用方不必知道成员存在哪张表、有哪些列。

    def group_member_entries_sync(self, group_id, limit=None):
        """群成员完整条目 (公开 API 形状, 含 is_bot 标记), 同步版。"""
        sql = (
            'SELECT m.user_id, m.last_active, m.member_role, m.extra, '
            'b.user_id IS NOT NULL AS is_bot '
            'FROM group_members m LEFT JOIN bots b ON b.user_id = m.user_id '
            'WHERE m.group_id=?'
        )
        params = [str(group_id or '')]
        if limit is not None:
            sql += ' LIMIT ?'
            params.append(int(limit))
        rows = self.query_data(sql, tuple(params)) or []
        return [
            build_member_entry(
                row['user_id'], row['last_active'], row['member_role'],
                row['extra'], bool(row['is_bot']),
            )
            for row in rows
        ]

    async def group_member_entries(self, group_id, limit=None):
        """群成员完整条目 (异步包装)。"""
        return await self._run_read('data', self.group_member_entries_sync, group_id, limit)

    def group_member_ids_sync(self, group_id, *, exclude_bots=True,
                              roles=None, limit=None):
        """群成员 ID 列表 (同步版)。

        exclude_bots: 排除机器人账号; roles: 只取这些角色, 如 ('admin','owner');
        limit: 最多返回多少个 (抽人场景)。
        """
        sql = 'SELECT m.user_id FROM group_members m WHERE m.group_id=?'
        params = [str(group_id or '')]
        if exclude_bots:
            sql += ' AND m.user_id NOT IN (SELECT user_id FROM bots)'
        if roles:
            placeholders = ','.join('?' for _ in roles)
            sql += f' AND m.member_role IN ({placeholders})'
            params.extend(str(role) for role in roles)
        if limit is not None:
            sql += ' LIMIT ?'
            params.append(int(limit))
        rows = self.query_data(sql, tuple(params)) or []
        return [str(row['user_id']) for row in rows if row.get('user_id')]

    async def group_member_ids(self, group_id, exclude_bots=True, *,
                               roles=None, limit=None):
        """群成员 ID 列表 (异步包装)。"""
        return await self._run_read(
            'data',
            lambda: self.group_member_ids_sync(
                group_id, exclude_bots=exclude_bots,
                roles=roles, limit=limit),
        )

    def group_admin_ids_sync(self, group_id):
        """群主与管理员 ID (同步版)。"""
        return self.group_member_ids_sync(group_id, roles=('admin', 'owner'))

    def group_member_roles_sync(self, group_id):
        """成员角色映射 {user_id: {role?, is_bot?}} (同步版, 面板/群管用)。"""
        rows = self.query_data(
            'SELECT m.user_id, m.member_role, b.user_id IS NOT NULL AS is_bot '
            'FROM group_members m LEFT JOIN bots b ON b.user_id = m.user_id '
            'WHERE m.group_id=?',
            (str(group_id or ''),),
        ) or []
        result = {}
        for row in rows:
            info = {}
            if row.get('member_role'):
                info['role'] = str(row['member_role'])
            if row.get('is_bot'):
                info['is_bot'] = True
            if info:
                result[str(row['user_id'])] = info
        return result

    async def group_member_roles(self, group_id):
        """成员角色映射 (异步包装)。"""
        return await self._run_read('data', self.group_member_roles_sync, group_id)

    def group_last_active_map_sync(self, limit, offset=0):
        """跨群扫描: [{'group_id', 'last_active'}] (同步版)。

        供"找出长期不活跃的群"这类需要遍历所有群的场景; last_active 取该群
        成员的最大值, 群内没有任何成员行时为 None。
        """
        return self.query_data(
            'SELECT g.group_id AS group_id, '
            '(SELECT MAX(m.last_active) FROM group_members m '
            ' WHERE m.group_id = g.group_id) AS last_active '
            'FROM groups_users g ORDER BY g.group_id LIMIT ? OFFSET ?',
            (int(limit), int(offset)),
        ) or []

    def group_member_count_sync(self, group_id):
        """群成员数 (同步版)。"""
        rows = self.query_data(
            'SELECT COUNT(*) AS total FROM group_members WHERE group_id=?',
            (str(group_id or ''),),
        ) or []
        return int(rows[0]['total']) if rows else 0

    async def group_member_count(self, group_id):
        """群成员数 (异步包装)。"""
        return await self._run_read('data', self.group_member_count_sync, group_id)

    async def group_row_delete(self, group_id):
        """群资源失效时，单事务清掉群记录与其成员行。"""
        group_id = str(group_id or '')
        await self._flush_before_removal()
        await self.db_execute_ops((
            ('DELETE FROM group_members WHERE group_id=?', (group_id,)),
            ('DELETE FROM groups_users WHERE group_id=?', (group_id,)),
        ))

    @staticmethod
    def _global_framework_dispatch(log_data):
        if SharedLogService._instance:
            SharedLogService._instance.add_sync('framework', log_data)


# ==================== 通用日志服务 ====================


class SharedLogService(_BaseLogService):
    """通用日志服务 — framework.db / error.db, 不分机器人"""

    _instance = None
    _error_registered = False

    def __init__(self, base_dir, wal_mode=True, insert_interval=2, retention_days=5, *, chat_index_dir=None):
        super().__init__(
            base_dir,
            wal_mode,
            insert_interval,
            0,
            retention_days,
            ('framework', 'error'),
        )
        self._log_tag = '通用日志'
        self._chat_index_dir = chat_index_dir

    @staticmethod
    def _record_error(error_data):
        if SharedLogService._instance:
            SharedLogService._instance.add_sync('error', error_data)

    async def start(self):
        SharedLogService._instance = self
        # 令牌请求早于首个机器人的 LogService.start，面板也允许在零机器人时使用。
        if not SharedLogService._error_registered:
            on_error(SharedLogService._record_error)
            SharedLogService._error_registered = True
        await self._start_tasks()
        if self._chat_index_dir:
            self._tasks.append(asyncio.create_task(clean_chat_indexes(self._chat_index_dir, self._stop, self._run_io)))

    async def shutdown(self):
        SharedLogService._instance = None
        await self._shutdown_base()
        log.info('[通用日志] 已关闭')

    def _extract_row(self, log_type, data):
        ts = data['timestamp'] if 'timestamp' in data else now_str()
        return self._extract_common_row(log_type, data, ts)
