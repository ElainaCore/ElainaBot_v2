"""消息管理 — SQL 查询 (聊天列表聚合, 历史消息)"""

import heapq
import logging
import os
import sqlite3
from contextlib import ExitStack, closing
from datetime import date as _date
from datetime import datetime, timedelta
from itertools import islice
from pathlib import Path

import web.tools._message.shared as _shared
from web.tools._bots import iter_bots
from web.tools._message.chat_index import _reader, chat_snapshot
from web.tools._message.history import CHAT_EVENT_FILTER, CHAT_EVENT_TYPES, legacy_raw_user_id

log = logging.getLogger('ElainaBot.web.message')

_MSG_COLS = 'id, timestamp, message_id, reference_id, user_id, group_id, content, raw_message, plugin_name, direction'


def _recent_dates(days=1):
    """返回最近 N 天的日期字符串列表 (含今天)"""
    today = _date.today()
    return [(today - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(days)]


def _query_chat_messages_sync(chat_type, chat_id, appid_filter, days=3, limit=300):
    """查某个聊天会话的最近消息 — 优先查今天, 不够再往前补"""
    if not _shared._bot_manager:
        return []
    dates = _recent_dates(days)
    results = []
    if chat_type == 'group':
        where = 'group_id = ?'
        params = (chat_id,)
    else:
        where = "user_id = ? AND (group_id = '' OR group_id = 'c2c')"
        params = (chat_id,)
    sql = f'SELECT {_MSG_COLS} FROM log WHERE {where} ORDER BY id DESC LIMIT {limit}'
    for appid, inst in iter_bots(_shared._bot_manager, appid_filter):
        bot_qq = getattr(inst, 'robot_qq', '') or ''
        bot_name = getattr(inst, 'name', appid)
        for d in dates:
            try:
                rows = inst.log_service.query('message', sql, params, date=d)
                for r in rows:
                    r['appid'] = appid
                    r['bot_name'] = bot_name
                    r['bot_qq'] = bot_qq
                    r['_date'] = d
                results.extend(rows)
            except Exception as e:
                log.debug(f'查询消息失败 {appid} {d}: {e}')
            # 今天已经够了就不查更早的日期
            if len(results) >= limit:
                break
    results.sort(key=lambda r: (r.get('_date', ''), r.get('id', 0)))
    return results[-limit:]


def _query_older_messages_sync(chat_type, chat_id, appid_filter, before_date_str, limit=300, max_days=14):
    """从 before_date 前一天开始往前搜索, 找到第一个有消息的日期即返回"""
    if not _shared._bot_manager:
        return [], '', False
    try:
        bd = datetime.strptime(before_date_str, '%Y-%m-%d').date()
    except ValueError:
        return [], '', False

    if chat_type == 'group':
        where = 'group_id = ?'
        params = (chat_id,)
    else:
        where = "user_id = ? AND (group_id = '' OR group_id = 'c2c')"
        params = (chat_id,)
    sql = f'SELECT {_MSG_COLS} FROM log WHERE {where} ORDER BY id DESC LIMIT {limit}'

    for offset in range(1, max_days + 1):
        d = (bd - timedelta(days=offset)).strftime('%Y-%m-%d')
        results = []
        for appid, inst in iter_bots(_shared._bot_manager, appid_filter):
            bot_qq = getattr(inst, 'robot_qq', '') or ''
            bot_name = getattr(inst, 'name', appid)
            try:
                rows = inst.log_service.query('message', sql, params, date=d)
                for r in rows:
                    r['appid'] = appid
                    r['bot_name'] = bot_name
                    r['bot_qq'] = bot_qq
                    r['_date'] = d
                results.extend(rows)
            except Exception as e:
                log.debug(f'查询历史消息失败 {appid} {d}: {e}')
        if results:
            results.sort(key=lambda r: r.get('id', 0))
            return results[-limit:], d, True
    return [], '', False


def _query_lifecycle_events_sync(chat_type, chat_id, appid_filter, dates, limit=100):
    """查某个群聊的成员进退和群设置变更事件"""
    if not _shared._bot_manager or chat_type != 'group':
        return []
    sql = f'SELECT * FROM log WHERE group_id = ? AND {CHAT_EVENT_FILTER} ORDER BY id DESC LIMIT ?'
    params = (chat_id, *CHAT_EVENT_TYPES, limit)
    results = []
    for appid, inst in iter_bots(_shared._bot_manager, appid_filter):
        for d in dates:
            try:
                rows = inst.log_service.query('lifecycle', sql, params, date=d)
                for r in rows:
                    r['appid'] = appid
                    r['_date'] = d
                results.extend(rows)
            except Exception as e:
                log.debug(f'查询生命周期事件失败 {appid} {d}: {e}')
    results.sort(key=lambda r: (r.get('_date', ''), r.get('id', 0)))
    return results[-limit:]


# 单次覆盖索引扫描得到全部会话的最后消息 id/时间与条数, 取代逐会话点查
_GROUP_CHATS_SQL = (
    'SELECT group_id AS cid, MAX(id) AS last_id, MAX(timestamp) AS last_time, COUNT(*) AS n '
    "FROM log WHERE group_id != '' AND group_id != 'c2c' GROUP BY group_id"
)
# group_id 等值分支拆开, 每个分支都可走 (group_id, user_id, id, timestamp) 索引
_PRIVATE_CHATS_SQL = (
    'SELECT cid, MAX(last_id) AS last_id, MAX(last_time) AS last_time, SUM(n) AS n FROM ('
    'SELECT user_id AS cid, MAX(id) AS last_id, MAX(timestamp) AS last_time, COUNT(*) AS n '
    "FROM log WHERE group_id = '' AND user_id != '' GROUP BY user_id "
    'UNION ALL '
    'SELECT user_id, MAX(id), MAX(timestamp), COUNT(*) '
    "FROM log WHERE group_id = 'c2c' AND user_id != '' GROUP BY user_id"
    ') GROUP BY cid'
)


def _chat_rows(cursor, appid, inst, today):
    for cid, last_time, last_id, count in cursor:
        yield {'chat_id': cid, 'last_time': last_time, 'last_id': last_id, 'msg_count': count,
               'appid': appid, 'bot_name': getattr(inst, 'name', appid), 'last_date': today}


def query_chats_page(chat_type, appid_filter, search, page, page_size, remarks):
    today = _recent_dates(1)[0]
    cache_root = os.path.join(_shared._base_dir, 'data', 'web', 'message_chats')
    total = 0
    pending = False
    sources = []
    with ExitStack() as stack:
        for appid, inst in iter_bots(_shared._bot_manager, appid_filter):
            store = inst.log_service
            snap = stack.enter_context(chat_snapshot(
                store._resolve_db_path('message', today), cache_root, chat_type, search,
                _shared._batch_get_nicknames, store._resolve_db_path('data'), remarks.items(),
            ))
            if snap is None:
                continue
            conn, from_sql, params, indexing = snap
            pending |= indexing
            count = conn.execute('SELECT count(*)' + from_sql, params).fetchone()[0]
            if count:
                total += count
                sources.append((appid, inst, conn, from_sql, params))
        page = min(page, max((total + page_size - 1) // page_size, 1))
        start = (page - 1) * page_size
        streams = []
        for appid, inst, conn, from_sql, params in sources:
            # 单账号直接 OFFSET；多个有序游标按需归并，每个库只占一个候选项。
            offset = start if len(sources) == 1 else 0
            sql = ('SELECT c.chat_id,c.last_time,c.last_id,c.msg_count' + from_sql +
                   ' ORDER BY c.last_time DESC,c.last_id DESC LIMIT ? OFFSET ?')
            cursor = conn.execute(sql, (*params, start + page_size - offset, offset))
            streams.append(_chat_rows(cursor, appid, inst, today))
        merged = heapq.merge(*streams, key=lambda row: (row['last_time'], row['last_id']), reverse=True)
        skip = 0 if len(sources) == 1 else start
        return list(islice(merged, skip, skip + page_size)), total, page, pending


def query_group_directory(chat_type, appid_filter, search, page, page_size, remarks):
    """按原顺序跨账号去重；备注群也可在机器人离线时查看。"""
    bots = dict(iter_bots(_shared._bot_manager, appid_filter))
    with closing(sqlite3.connect('', uri=True)) as conn:
        conn.create_function('text_lower', 1, lambda value: (value or '').lower(), deterministic=True)
        conn.execute('CREATE TABLE directory(chat_id TEXT UNIQUE, appid TEXT, name TEXT)')
        conn.execute('CREATE TABLE remarks(chat_id TEXT PRIMARY KEY, name TEXT) WITHOUT ROWID')
        conn.executemany('INSERT INTO remarks VALUES (?,?)', remarks.items())
        default_bot = appid_filter or next(iter(bots), '')
        if chat_type == 'remark':
            conn.executemany('INSERT INTO directory VALUES (?,?,?)', ((gid, default_bot, '') for gid in remarks))
        conn.commit()
        for appid, inst in bots.items():
            if chat_type == 'remark' and appid != default_bot:
                continue
            profile = Path(inst.log_service._resolve_db_path('data'))
            if not profile.is_file():
                continue
            conn.execute('ATTACH DATABASE ? AS profile', (profile.resolve().as_uri() + '?mode=ro',))
            try:
                if conn.execute("SELECT 1 FROM profile.sqlite_master WHERE name='groups_users'").fetchone():
                    with conn:
                        if chat_type == 'full_access':
                            conn.execute("INSERT OR IGNORE INTO directory SELECT group_id,?,group_name FROM profile.groups_users "
                                         "WHERE is_full_access=1 AND in_group=1 AND group_id!=''", (appid,))
                        elif search:
                            conn.execute('UPDATE directory SET name=(SELECT group_name FROM profile.groups_users WHERE group_id=chat_id)')
            finally:
                conn.execute('DETACH DATABASE profile')
        query = ' FROM directory d'
        params = ()
        if search:
            query += (" LEFT JOIN remarks r USING(chat_id) WHERE instr(text_lower(d.chat_id),?)"
                      " OR instr(text_lower(COALESCE(NULLIF(r.name,''),NULLIF(d.name,''),d.chat_id)),?)")
            params = (search, search)
        total = conn.execute('SELECT count(*)' + query, params).fetchone()[0]
        page = min(page, max((total + page_size - 1) // page_size, 1))
        rows = conn.execute('SELECT d.chat_id,d.appid' + query + ' ORDER BY d.rowid LIMIT ? OFFSET ?',
                            (*params, page_size, (page - 1) * page_size))
        items = [{'chat_id': cid, 'appid': appid, 'bot_name': getattr(bots.get(appid), 'name', appid)}
                 for cid, appid in rows]
        return items, total, page, False


def _fill_chat_previews_sync(chats, *, private=False):
    """分页完成后只读本页的短预览，不为几万会话加载完整正文。"""
    chats = [dict(chat) for chat in chats]
    by_path = {}
    for item in chats:
        if item.get('last_id'):
            item['last_content'] = ''
            by_path.setdefault((item['appid'], item['last_date']), {})[item['last_id']] = item
    for (appid, d), items in by_path.items():
        inst = _shared._bot_manager._bots.get(appid)
        if not inst:
            continue
        try:
            with closing(_reader(inst.log_service._resolve_db_path('message', d))) as conn:
                avatar = 'NULL'
                if private:
                    # 频道私信没有单聊地址映射。最后一条可能是机器人回复，按私聊时间索引取最近的来信。
                    fields = {col[1] for col in conn.execute('PRAGMA table_info(log)')}
                    column = 'r.raw_user_id' if 'raw_user_id' in fields else 'NULL'
                    conn.create_function('legacy_openid', 2, legacy_raw_user_id)
                    avatar = f"""(SELECT COALESCE({column}, legacy_openid(r.user_id,r.raw_message))
                                  FROM log r WHERE r.user_id=m.user_id
                                  AND r.group_id IN ('', 'c2c') AND r.direction='receive'
                                  ORDER BY r.timestamp DESC, r.id DESC LIMIT 1)"""
                ph = ','.join('?' for _ in items)
                sql = f'SELECT m.id, substr(m.content,1,240), {avatar} FROM log m WHERE m.id IN ({ph})'
                for ident, content, raw_user_id in conn.execute(sql, tuple(items)):
                    items[ident]['last_content'] = content
                    if raw_user_id:
                        items[ident]['raw_user_id'] = raw_user_id
        except sqlite3.Error as exc:
            log.debug('查询消息内容失败: %s', exc)
    return chats
