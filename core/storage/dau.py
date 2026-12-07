#!/usr/bin/env python
"""DAU 统计 — 每日凌晨自动扫描 SQLite 消息日志, 计算昨日统计并写入 dau.db"""

import asyncio
import contextlib
import json
import os
import sqlite3
from datetime import datetime, timedelta

from core.base.logger import FRAMEWORK, get_logger
from core.plugin.bot_scope import bot_is_visible
from core.storage._daily_base import DailyScanService, trim_memory
from core.storage._schema import DAU_TABLE_SQL
from core.storage._workers import SQLITE_EXECUTOR
from core.storage.lifecycle_stats import compute_lifecycle_counts
from core.storage.message_stats import read_message_stats

log = get_logger(FRAMEWORK, 'DAU统计')

# 默认每日执行时间 (凌晨 4 点, 统计昨日)
_SCHEDULE_HOUR = 4
_SCHEDULE_MINUTE = 0


class DAUService(DailyScanService):
    """DAU 统计服务 — 异步调度 + SQLite 直读"""

    __slots__ = ()

    _logger = log

    def __init__(self, log_base_dir, schedule_hour=_SCHEDULE_HOUR, schedule_minute=_SCHEDULE_MINUTE):
        super().__init__(log_base_dir, schedule_hour, schedule_minute)

    async def start(self):
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._scheduler_loop())
        self._startup_task = asyncio.create_task(self._backfill_missing())
        log.info(f'已启动 [每日 {self._schedule_hour:02d}:{self._schedule_minute:02d}]')

    async def _backfill_missing(self):
        """启动补算最近三天；昨日数据到每日统计时间后才允许补算。"""
        await asyncio.sleep(5)  # 等待其他服务就绪
        now = datetime.now()
        today = now.date()
        appids = self.list_appids()
        if not appids:
            return
        first_day = 1 if now >= self._scheduled_time(now) else 2
        for i in range(first_day, 4):
            date_str = (today - timedelta(days=i)).isoformat()
            missing = [
                appid
                for appid in appids
                if not await self.load(appid, date_str) and os.path.isfile(self._message_db_path(appid, date_str))
            ]
            if not missing:
                continue
            log.info(f'补算 {date_str} DAU: {len(missing)} 个机器人')
            for appid in missing:
                with contextlib.suppress(Exception):
                    await self._run_scan(appid, date_str, self._regenerate_missing_sync)

    def _regenerate_missing_sync(self, appid, date_str):
        # 队列等待期间定时任务可能已经完成；执行前再检查，避免重复扫库。
        if self._load_sync(appid, date_str):
            return False
        return self._regenerate_sync(appid, date_str)

    async def _run_scheduled(self):
        await self.regenerate_yesterday()

    async def regenerate_yesterday(self):
        """重算所有机器人昨日 DAU"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
        return await self.regenerate_date(yesterday)

    async def regenerate_date(self, date_str):
        """重算指定日期所有机器人 DAU, 返回 {appid: bool}"""
        return await self._run_date_all(date_str, self.regenerate)

    async def regenerate(self, appid, date_str):
        """重算指定机器人 + 日期的 DAU"""
        return await self._run_scan(appid, date_str, self._regenerate_sync)

    async def load(self, appid, date_str):
        """读取已存储的 DAU 数据"""
        if not bot_is_visible(appid):
            return None
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(SQLITE_EXECUTOR, self._load_sync, appid, date_str)

    async def recent(self, appid, days=7):
        """读取最近 N 天 DAU"""
        if not bot_is_visible(appid):
            return []
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(SQLITE_EXECUTOR, self._recent_sync, appid, days)

    def _lifecycle_db_path(self, appid, date_str):
        return os.path.join(self._log_dir, appid, date_str, 'lifecycle.db')

    def _dau_db_path(self, appid):
        return os.path.join(self._log_dir, appid, 'dau.db')

    def _regenerate_sync(self, appid, date_str):
        msg_db = self._message_db_path(appid, date_str)
        if not os.path.isfile(msg_db):
            log.debug(f'[{appid}] {date_str} 无消息日志')
            return False
        try:
            return self._regenerate_inner(appid, date_str, msg_db)
        finally:
            # 统计完成后归还空闲堆内存, 避免 RSS 居高不下
            trim_memory()

    def _regenerate_inner(self, appid, date_str, msg_db):

        msg_stats = self._compute_message_stats(msg_db)
        if not msg_stats:
            return False

        # 事件计数: 从 lifecycle.db 读取
        event_stats = self._compute_lifecycle_stats(appid, date_str)

        self._save_dau(appid, date_str, msg_stats, event_stats)
        log.info(f'[{appid}] {date_str} 已统计: 消息 {msg_stats["total_messages"]}, 用户 {msg_stats["active_users"]}, 群 {msg_stats["active_groups"]}')
        return True

    def _compute_message_stats(self, db_path):
        try:
            conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=10)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error as e:
            log.warning(f'打开消息库失败 [{db_path}]: {e}')
            return None
        try:
            conn.execute('BEGIN')
            # 新库及已补算的旧库直接复用落库汇总；尚未迁移的历史库保持兼容。
            with contextlib.suppress(sqlite3.OperationalError):
                snapshot = read_message_stats(conn)
                if not snapshot['pending']:
                    return snapshot if snapshot['total_messages'] else None
            cur = conn.cursor()
            # 旧库可能没有 at_bot 列, 按已艾特处理
            has_at_bot = any(r['name'] == 'at_bot' for r in cur.execute('PRAGMA table_info(log)'))
            at_ok = 'COALESCE(at_bot, 1) != 0' if has_at_bot else '1=1'
            cur.execute(f"""
                SELECT COUNT(*) AS total,
                       COUNT(DISTINCT CASE WHEN user_id != '' AND direction != 'send' AND {at_ok}
                                           THEN user_id END) AS users,
                       COUNT(DISTINCT CASE WHEN group_id != '' AND group_id != 'c2c'
                                           AND direction != 'send' AND {at_ok}
                                           THEN group_id END) AS groups_,
                       COUNT(CASE WHEN group_id = 'c2c' OR group_id = '' THEN 1 END) AS private,
                       COUNT(CASE WHEN direction = 'receive' THEN 1 END) AS received,
                       COUNT(CASE WHEN direction = 'send' THEN 1 END) AS sent
                FROM log
            """)
            row = cur.fetchone()
            if not row or row['total'] == 0:
                return None

            stats = {
                'total_messages': row['total'],
                'active_users': row['users'],
                'active_groups': row['groups_'],
                'private_messages': row['private'],
                'received_messages': row['received'],
                'sent_messages': row['sent'],
            }

            # 详情统计仅计接收消息, 全量群仅计艾特机器人的
            cur.execute(f"""
                SELECT substr(timestamp, 12, 2) AS hr, COUNT(*) AS c
                FROM log WHERE direction != 'send' AND {at_ok}
                GROUP BY hr ORDER BY c DESC LIMIT 1
            """)
            r = cur.fetchone()
            stats['peak_hour'] = int(r['hr']) if r and r['hr'] else 0
            stats['peak_hour_count'] = r['c'] if r else 0

            cur.execute(f"""
                SELECT group_id, COUNT(*) AS c FROM log
                WHERE group_id != '' AND group_id != 'c2c' AND direction != 'send' AND {at_ok}
                GROUP BY group_id ORDER BY c DESC LIMIT 10
            """)
            stats['top_groups'] = [{'group_id': r['group_id'], 'message_count': r['c']} for r in cur.fetchall()]

            cur.execute(f"""
                SELECT user_id, COUNT(*) AS c FROM log
                WHERE user_id != '' AND direction != 'send' AND {at_ok}
                GROUP BY user_id ORDER BY c DESC LIMIT 10
            """)
            stats['top_users'] = [{'user_id': r['user_id'], 'message_count': r['c']} for r in cur.fetchall()]

            # plugin_name 仅在回复日志 (direction='send') 中写入
            cur.execute("""
                SELECT plugin_name, COUNT(*) AS c FROM log
                WHERE plugin_name != '' AND direction = 'send'
                GROUP BY plugin_name ORDER BY c DESC LIMIT 10
            """)
            stats['top_commands'] = [{'command': r['plugin_name'], 'count': r['c']} for r in cur.fetchall()]
            return stats
        except Exception as e:
            log.warning(f'计算统计失败: {e}')
            return None
        finally:
            conn.close()

    _EMPTY_LIFECYCLE = {
        'group_join_count': 0,
        'group_leave_count': 0,
        'friend_add_count': 0,
        'friend_remove_count': 0,
    }

    def _compute_lifecycle_stats(self, appid, date_str):
        conn = self._open_ro(self._lifecycle_db_path(appid, date_str))
        if not conn:
            return dict(self._EMPTY_LIFECYCLE)
        try:
            cur = conn.execute('SELECT type, user_id, group_id FROM log ORDER BY id')
            return compute_lifecycle_counts(
                (row['type'], row['user_id'], row['group_id']) for row in cur
            )
        except Exception as e:
            log.debug(f'[{appid}] 读取 lifecycle 统计失败: {e}')
            return dict(self._EMPTY_LIFECYCLE)
        finally:
            conn.close()

    def _save_dau(self, appid, date_str, msg_stats, event_stats):
        dau_path = self._dau_db_path(appid)
        os.makedirs(os.path.dirname(dau_path), exist_ok=True)
        conn = sqlite3.connect(dau_path, timeout=10)
        try:
            conn.execute(DAU_TABLE_SQL)
            for col in ('received_messages', 'sent_messages'):
                with contextlib.suppress(sqlite3.OperationalError):
                    conn.execute(f'ALTER TABLE log ADD COLUMN {col} INTEGER DEFAULT 0')
            conn.execute(
                """
                INSERT INTO log (date, active_users, active_groups, total_messages,
                                 private_messages, received_messages, sent_messages,
                                 group_join_count, group_leave_count,
                                 friend_add_count, friend_remove_count,
                                 message_stats_detail, user_stats_detail, command_stats_detail)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(date) DO UPDATE SET
                    active_users=excluded.active_users,
                    active_groups=excluded.active_groups,
                    total_messages=excluded.total_messages,
                    private_messages=excluded.private_messages,
                    received_messages=excluded.received_messages,
                    sent_messages=excluded.sent_messages,
                    group_join_count=excluded.group_join_count,
                    group_leave_count=excluded.group_leave_count,
                    friend_add_count=excluded.friend_add_count,
                    friend_remove_count=excluded.friend_remove_count,
                    message_stats_detail=excluded.message_stats_detail,
                    user_stats_detail=excluded.user_stats_detail,
                    command_stats_detail=excluded.command_stats_detail
            """,
                (
                    date_str,
                    msg_stats['active_users'],
                    msg_stats['active_groups'],
                    msg_stats['total_messages'],
                    msg_stats['private_messages'],
                    msg_stats['received_messages'],
                    msg_stats['sent_messages'],
                    event_stats['group_join_count'],
                    event_stats['group_leave_count'],
                    event_stats['friend_add_count'],
                    event_stats['friend_remove_count'],
                    json.dumps(
                        {k: v for k, v in msg_stats.items() if k not in ('top_users',)},
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {'top_users': msg_stats.get('top_users', [])},
                        ensure_ascii=False,
                    ),
                    json.dumps(msg_stats.get('top_commands', []), ensure_ascii=False),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def _load_sync(self, appid, date_str):
        conn = self._open_ro(self._dau_db_path(appid))
        if not conn:
            return None
        try:
            row = conn.execute('SELECT * FROM log WHERE date=?', (date_str,)).fetchone()
            return self._row_to_dict(row) if row else None
        finally:
            conn.close()

    def _recent_sync(self, appid, days):
        conn = self._open_ro(self._dau_db_path(appid))
        if not conn:
            return []
        try:
            rows = conn.execute('SELECT * FROM log ORDER BY date DESC LIMIT ?', (days,)).fetchall()
            return [self._row_to_dict(r) for r in rows]
        finally:
            conn.close()

    _JSON_KEYS = ('message_stats_detail', 'user_stats_detail', 'command_stats_detail')

    def _row_to_dict(self, row):
        return self._decode_json_fields(dict(row), self._JSON_KEYS)
