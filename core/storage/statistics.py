#!/usr/bin/env python
"""统计服务 — 每日定时扫描消息日志, 幂等累加用户/群统计到 statistics.db"""

import asyncio
import contextlib
import gc
import os
import sqlite3
from collections import Counter
from datetime import datetime, timedelta

from core.base.config import cfg
from core.base.logger import FRAMEWORK, get_logger, now_str
from core.plugin.bot_scope import bot_is_visible
from core.storage import annual_stats
from core.storage._daily_base import DailyScanService, trim_memory
from core.storage._workers import DAILY_SCAN_EXECUTOR, SQLITE_EXECUTOR

log = get_logger(FRAMEWORK, '统计')

# 默认每日执行时间 (凌晨 4 点)
_SCHEDULE_HOUR = 4
_SCHEDULE_MINUTE = 0

# 私聊判定: group_id 为空或 'c2c'
_PRIVATE_GIDS = ('', 'c2c')

# 包括每个用户/群的成员、指令等细分项。
_FLUSH_KEYS = 4096

_USER_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS user_stats (
        userid TEXT PRIMARY KEY,
        total_messages INTEGER DEFAULT 0,
        private_messages INTEGER DEFAULT 0,
        group_messages TEXT DEFAULT '{}',
        command_stats TEXT DEFAULT '{}',
        daily_messages TEXT DEFAULT '{}',
        updated_at TEXT
    )
"""

_GROUP_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS group_stats (
        groupid TEXT PRIMARY KEY,
        total_messages INTEGER DEFAULT 0,
        user_messages TEXT DEFAULT '{}',
        command_stats TEXT DEFAULT '{}',
        daily_messages TEXT DEFAULT '{}',
        updated_at TEXT
    )
"""

_PROCESSED_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS processed (
        date TEXT PRIMARY KEY,
        processed_at TEXT
    )
"""


def _legacy_command(content):
    """历史记录缺少匹配结果，只认带斜杠且名称不超过 255 字符的指令。"""
    text = (content or '').lstrip()
    if not text.startswith('/'):
        return ''
    name = text.split(None, 1)[0][1:]
    return name if len(name) <= 255 else ''


def _flush_deltas(conn, deltas):
    conn.executemany(
        'INSERT INTO deltas VALUES (?,?,?,?,?) ON CONFLICT(kind, owner, metric, item) '
        'DO UPDATE SET amount=amount+excluded.amount', ((*key, value) for key, value in deltas.items()),
    )
    deltas.clear()


def _merged_map(column, metric):
    """仅在本日有变化时展开旧 JSON，每个实体的每个字段最多合并一次。"""
    additions = f"kind=t.kind AND owner=t.owner AND metric='{metric}'"
    return f"""CASE WHEN EXISTS (SELECT 1 FROM deltas WHERE {additions}) THEN (
        SELECT json_group_object(item, amount) FROM (
            SELECT item, SUM(n) AS amount FROM (
                SELECT key AS item, value AS n FROM json_each(
                    CASE WHEN json_valid(old.{column}) THEN old.{column} ELSE '{{}}' END
                )
                UNION ALL SELECT item, amount FROM deltas WHERE {additions}
            ) GROUP BY item
        )
    ) ELSE COALESCE(old.{column}, '{{}}') END"""


def _apply_totals(conn, kind, date_str, now):
    table, pk = ('user_stats', 'userid') if kind == 'user' else ('group_stats', 'groupid')
    columns = [pk, 'total_messages']
    fields = ['t.owner', 'COALESCE(old.total_messages,0)+t.amount']
    if kind == 'user':
        columns.extend(('private_messages', 'group_messages'))
        fields.extend(("COALESCE(old.private_messages,0)+COALESCE((SELECT amount FROM deltas "
                       "WHERE kind=t.kind AND owner=t.owner AND metric='private' AND item=''),0)",
                       _merged_map('group_messages', 'groups')))
    else:
        columns.append('user_messages')
        fields.append(_merged_map('user_messages', 'users'))
    columns.extend(('command_stats', 'daily_messages', 'updated_at'))
    daily = "CASE WHEN json_valid(old.daily_messages) THEN old.daily_messages ELSE '{}' END"
    fields.extend((_merged_map('command_stats', 'commands'),
                   f"json_set({daily}, ?, COALESCE(json_extract({daily}, ?), 0)+t.amount)", '?'))
    day_key = f'$."{date_str}"'
    conn.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(columns)}) SELECT {', '.join(fields)} "
                 f"FROM deltas t LEFT JOIN {table} old ON old.{pk}=t.owner "
                 "WHERE t.kind=? AND t.metric='total' AND t.item=''",
                 (day_key, day_key, now, kind))


class StatisticsService(DailyScanService):
    """累加统计服务 — 异步调度 + SQLite 直读, 聚合到每个 appid 的 statistics.db"""

    __slots__ = ('_wal_mode',)

    _logger = log

    def __init__(self, log_base_dir, schedule_hour=_SCHEDULE_HOUR, schedule_minute=_SCHEDULE_MINUTE, *, wal_mode=True):
        super().__init__(log_base_dir, schedule_hour, schedule_minute)
        self._wal_mode = wal_mode

    # ===== 开关 =====

    @staticmethod
    def _enabled():
        return bool(cfg.get('settings', 'statistics.enabled', True))

    # ===== 生命周期 =====

    async def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._scheduler_loop())
        self._startup_task = asyncio.create_task(self._startup_catchup())
        log.info(f'已启动 [每日 {self._schedule_hour:02d}:{self._schedule_minute:02d}]')

    async def _startup_catchup(self):
        """启动时清理旧表，启用统计时再补算尚保留的历史库。"""
        await asyncio.sleep(8)  # 等待其他服务就绪
        await self._aggregate_pending(datetime.now(), cleanup_only=not self._enabled())

    async def _aggregate_pending(self, now, *, cleanup_only=False):
        for appid in self.list_appids():
            try:
                await asyncio.get_running_loop().run_in_executor(DAILY_SCAN_EXECUTOR, self._upgrade, appid, cleanup_only)
            except sqlite3.Error as exc:
                log.warning(f'[{appid}] 年度统计迁移失败，将在下次启动或日结时重试: {exc}')
        if cleanup_only:
            return
        days_back = 1 if now >= self._scheduled_time(now) else 2
        latest = (now.date() - timedelta(days=days_back)).isoformat()
        pending = await asyncio.get_running_loop().run_in_executor(SQLITE_EXECUTOR, self._pending_dates, latest)
        for date_str, appid in pending:
            try:
                await self.aggregate(appid, date_str)
            except Exception as e:
                log.warning(f'[{appid}] {date_str} 统计失败: {e}')

    def _pending_dates(self, latest):
        pending = []
        for appid in self.list_appids():
            dates = {
                name for name in os.listdir(os.path.join(self._log_dir, appid))
                if name <= latest and self._DATE_DIR_PATTERN.fullmatch(name)
                and os.path.isfile(self._message_db_path(appid, name))
            }
            if not dates:
                continue
            conn = self._open_ro(self._stats_db_path(appid))
            if conn is not None:
                with contextlib.closing(conn), contextlib.suppress(sqlite3.OperationalError):
                    processed = conn.execute('SELECT date FROM annual_daily WHERE detailed=1 AND date BETWEEN ? AND ?', (min(dates), latest))
                    dates.difference_update(row[0] for row in processed)
            pending.extend((date_str, appid) for date_str in dates)
        return sorted(pending)

    async def _run_scheduled(self):
        if self._enabled():
            await self._aggregate_pending(datetime.now())
        else:
            log.info('统计开关已关闭, 跳过本次聚合')

    # ===== 聚合 =====

    async def aggregate_yesterday(self):
        """聚合所有机器人昨日统计"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
        return await self.aggregate_date(yesterday)

    async def aggregate_date(self, date_str):
        """聚合指定日期所有机器人统计, 返回 {appid: bool}"""
        return await self._run_date_all(date_str, self.aggregate)

    async def aggregate(self, appid, date_str):
        """聚合指定机器人 + 日期的统计 (累加到 statistics.db)"""
        return await self._run_scan(appid, date_str, self._aggregate_sync)

    # ===== 路径 / appid =====

    def _stats_db_path(self, appid):
        return os.path.join(self._log_dir, appid, 'statistics.db')

    def _upgrade(self, appid, cleanup_only=False):
        path = self._stats_db_path(appid)
        if os.path.isfile(path):
            with contextlib.closing(sqlite3.connect(path, timeout=30)) as db:
                if cleanup_only:
                    annual_stats.drop_legacy_bot_commands(db)
                else:
                    self._prepare(db)

    def _prepare(self, db):
        # 大机器人日结可能溢出 SQLite 页缓存，WAL 让报告继续读取上一次已提交的快照。
        if self._wal_mode:
            db.execute('PRAGMA journal_mode=WAL')
        db.execute(_USER_TABLE_SQL)
        db.execute(_GROUP_TABLE_SQL)
        db.execute(_PROCESSED_TABLE_SQL)
        annual_stats.prepare(db)

    # ===== 幂等 =====

    def _is_processed(self, appid, date_str):
        conn = self._open_ro(self._stats_db_path(appid))
        if not conn:
            return False
        try:
            row = conn.execute(
                "SELECT 1 FROM annual_daily WHERE date=? AND detailed=1", (date_str,)
            ).fetchone()
            return row is not None
        except sqlite3.Error:
            return False
        finally:
            conn.close()

    # ===== 核心聚合逻辑 =====

    def _aggregate_sync(self, appid, date_str):
        msg_db = self._message_db_path(appid, date_str)
        if not os.path.isfile(msg_db):
            log.debug(f'[{appid}] {date_str} 无消息日志')
            return False
        if self._is_processed(appid, date_str):
            log.debug(f'[{appid}] {date_str} 已统计, 跳过')
            return False
        try:
            result = self._stream_aggregate(appid, msg_db, date_str)
        finally:
            # 统计完成后主动触发 GC 并归还空闲堆内存, 避免 RSS 居高不下
            gc.collect()
            trim_memory()
        return result

    def _stream_aggregate(self, appid, msg_db, date_str):
        """流式扫描当日 receive 消息并分块累加到 statistics.db (单事务, 内存有界)"""
        src = self._open_ro(msg_db)
        if not src:
            return False
        path = self._stats_db_path(appid)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        dst = sqlite3.connect(path, timeout=30)
        try:
            dst.execute('PRAGMA temp_store=FILE')
            self._prepare(dst)
            # 旧库可能没有 at_bot 列, 按已艾特处理
            src.execute('BEGIN')
            columns = {r['name'] for r in src.execute('PRAGMA table_info(log)')}
            has_at_bot = 'at_bot' in columns
            # 仅统计接收消息, 全量群仅计艾特机器人的
            at_ok = 'COALESCE(at_bot, 1) != 0' if has_at_bot else '1=1'

            # 数据库写事务内确认幂等，跨任务/进程只能有一个累加提交者。
            dst.execute('BEGIN IMMEDIATE')
            if dst.execute('SELECT 1 FROM annual_daily WHERE date=? AND detailed=1', (date_str,)).fetchone():
                return False
            replay = bool(dst.execute('SELECT 1 FROM processed WHERE date=?', (date_str,)).fetchone())
            now = now_str()

            dst.execute("CREATE TEMP TABLE deltas (kind TEXT, owner TEXT, metric TEXT, item TEXT, "
                        "amount INTEGER, PRIMARY KEY(kind,owner,metric,item)) WITHOUT ROWID")
            counts = Counter()
            hours = Counter()
            day_commands = 0
            row_count = 0
            # 新日志按分发命中的处理器名统计，包括无斜杠指令和没有发出回复的指令。
            legacy = 'command_tracked=0' if 'command_tracked' in columns else '1'
            clock = 'substr(timestamp,12,8)' if 'timestamp' in columns else 'NULL'
            cur = src.execute(f"SELECT user_id, group_id, {clock}, CASE WHEN {legacy} THEN substr(ltrim(content),1,257) END "
                              f"FROM log WHERE direction='receive' AND {at_ok}")
            for uid, gid, ts, content in cur:
                row_count += 1
                cmd = _legacy_command(content)
                if cmd:
                    day_commands += 1
                if ts and len(ts) == 8 and ts[:2].isdigit() and int(ts[:2]) < 24:
                    hours[ts[:2]] += 1
                    if uid:
                        counts['user', uid, 'clock', ts] += 1
                        if cmd:
                            counts['user', uid, 'first', ts + cmd] += 1
                private = (gid or '') in _PRIVATE_GIDS
                if uid:
                    counts['user', uid, 'total', ''] += 1
                    if private:
                        counts['user', uid, 'private', ''] += 1
                    else:
                        counts['user', uid, 'groups', gid] += 1
                    if cmd:
                        counts['user', uid, 'commands', cmd] += 1
                if not private:
                    counts['group', gid, 'total', ''] += 1
                    if uid:
                        counts['group', gid, 'users', uid] += 1
                    if cmd:
                        counts['group', gid, 'commands', cmd] += 1
                if len(counts) >= _FLUSH_KEYS:
                    _flush_deltas(dst, counts)

            if 'plugin_name' in columns:
                for uid, n in src.execute("SELECT user_id,COUNT(*) FROM log WHERE direction='send' AND user_id!='' "
                                          "AND COALESCE(plugin_name,'')!='proactive' GROUP BY user_id"):
                    counts['user', uid, 'replies', ''] += n
                    if len(counts) >= _FLUSH_KEYS:
                        _flush_deltas(dst, counts)
            if src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='first_received_command'").fetchone():
                for uid, ts, name in src.execute('SELECT user_id,substr(timestamp,12,8),command FROM first_received_command'):
                    if uid and ts and len(ts) == 8:
                        counts['user', uid, 'first', ts + name] += 1
                    if len(counts) >= _FLUSH_KEYS:
                        _flush_deltas(dst, counts)
            if src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='received_commands'").fetchone():
                for uid, gid, cmd, uses in src.execute('SELECT user_id, group_id, command, uses FROM received_commands'):
                    day_commands += uses
                    if uid:
                        counts['user', uid, 'commands', cmd] += uses
                    if gid and gid not in _PRIVATE_GIDS:
                        counts['group', gid, 'commands', cmd] += uses
                    if len(counts) >= _FLUSH_KEYS:
                        _flush_deltas(dst, counts)
            _flush_deltas(dst, counts)
            if replay:
                expected = dst.execute('SELECT interactions FROM annual_daily WHERE date=?', (date_str,)).fetchone()
                if expected and expected[0] > row_count:
                    log.warning(f'[{appid}] {date_str} 日志不完整，跳过年度明细回放')
                    return False
            annual_stats.apply(dst, date_str, row_count, hours, replay, day_commands)
            if not replay:
                _apply_totals(dst, 'user', date_str, now)
                _apply_totals(dst, 'group', date_str, now)
                dst.execute('INSERT INTO processed (date, processed_at) VALUES (?,?)', (date_str, now))
            dst.commit()
            log.info(f'[{appid}] {date_str} 已累加: 消息 {row_count}')
            return True
        except Exception as e:
            with contextlib.suppress(Exception):
                dst.rollback()
            log.warning(f'统计聚合失败 [{msg_db}]: {e}')
            return False
        finally:
            src.close()
            dst.close()

    # ===== 读取 (供 Web / 调试) =====

    async def get_user_year_stats(self, appid, userid, year):
        return await self._year_stats(appid, 'user', str(userid), year)

    async def get_group_year_stats(self, appid, groupid, year):
        return await self._year_stats(appid, 'group', str(groupid), year)

    async def get_bot_year_stats(self, appid, year):
        return await self._year_stats(appid, 'bot', '', year)

    async def _year_stats(self, appid, kind, owner, year):
        if not bot_is_visible(appid):
            return None
        return await asyncio.get_running_loop().run_in_executor(
            SQLITE_EXECUTOR, self._year_sync, appid, kind, owner, int(year)
        )

    def _year_sync(self, appid, kind, owner, year):
        db = self._open_ro(self._stats_db_path(appid))
        if db is not None:
            with contextlib.closing(db):
                return annual_stats.read(db, kind, owner, year)
        return None

    _USER_JSON_KEYS = ('group_messages', 'command_stats', 'daily_messages')
    _GROUP_JSON_KEYS = ('user_messages', 'command_stats', 'daily_messages')

    async def get_user_stats(self, appid, userid):
        if not bot_is_visible(appid):
            return None
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(SQLITE_EXECUTOR, self._get_one_sync, appid, 'user_stats', 'userid', userid, self._USER_JSON_KEYS)

    async def get_group_stats(self, appid, groupid):
        if not bot_is_visible(appid):
            return None
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(SQLITE_EXECUTOR, self._get_one_sync, appid, 'group_stats', 'groupid', groupid, self._GROUP_JSON_KEYS)

    def _get_one_sync(self, appid, table, pk_col, pk_val, json_keys):
        conn = self._open_ro(self._stats_db_path(appid))
        if not conn:
            return None
        try:
            row = conn.execute(f"SELECT * FROM {table} WHERE {pk_col}=?", (pk_val,)).fetchone()
            if not row:
                return None
            return self._decode_json_fields(dict(row), json_keys)
        except sqlite3.Error:
            return None
        finally:
            conn.close()
