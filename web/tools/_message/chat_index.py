"""可重建的会话索引；独立读连接分批追赶消息，不占用日志服务的读锁。"""

import hashlib
import logging
import sqlite3
import threading
import time
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path

log = logging.getLogger('ElainaBot.web.message')
_BATCH = 2000
_TAIL = 2000
_jobs: set[str] = set()
_jobs_lock = threading.Lock()


def _reader(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
    conn.execute('PRAGMA query_only=ON')
    return conn


def _open_index(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=2, uri=True)
    try:
        # SQLite 切换日志模式时可能直接返回 BUSY，不会等待连接的 busy_timeout。
        # 两个进程首次创建同一索引时，短暂退避后重试；已有 WAL 索引无需再次切换。
        deadline = time.monotonic() + 2
        while True:
            try:
                if conn.execute('PRAGMA journal_mode').fetchone()[0].lower() != 'wal':
                    conn.execute('PRAGMA journal_mode=WAL')
                break
            except sqlite3.OperationalError as exc:
                if ('locked' not in str(exc).lower() and 'busy' not in str(exc).lower()) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        conn.execute('PRAGMA synchronous=NORMAL')
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS progress (id INTEGER PRIMARY KEY, source TEXT NOT NULL, cursor INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS chats (
                kind TEXT NOT NULL, chat_id TEXT NOT NULL, last_id INTEGER NOT NULL,
                last_time TEXT NOT NULL, msg_count INTEGER NOT NULL,
                PRIMARY KEY (kind, chat_id)
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS idx_chats_page ON chats(kind, last_time DESC, last_id DESC);
        ''')
        stat = source.stat()
        identity = f'{source.resolve()}:{stat.st_dev}:{stat.st_ino}'
        row = conn.execute('SELECT source, cursor FROM progress WHERE id=1').fetchone()
        if row is None or row[0] != identity:
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                row = conn.execute('SELECT source FROM progress WHERE id=1').fetchone()
                if row is None or row[0] != identity:
                    conn.execute('DELETE FROM chats')
                    conn.execute('INSERT OR REPLACE INTO progress VALUES (1, ?, 0)', (identity,))
        return conn
    except BaseException:
        conn.close()
        raise


def _summarize(rows):
    counts = Counter()
    latest = {}
    for ident, timestamp, group_id, user_id in rows:
        if group_id not in ('', 'c2c', None):
            key = ('group', str(group_id))
        elif user_id:
            key = ('user', str(user_id))
        else:
            continue
        counts[key] += 1
        if key not in latest or ident > latest[key][0]:
            latest[key] = (ident, timestamp or '')
    return [(kind, cid, *latest[(kind, cid)], count) for (kind, cid), count in counts.items()]


def sync_index(source, index, *, max_batches=None):
    """游标与计数一起提交，重启、重试和并发写入不会重复计数。"""
    source, index = Path(source), Path(index)
    if not source.is_file():
        return
    with closing(_reader(source)) as reader, closing(_open_index(index, source)) as writer:
        end = reader.execute('SELECT COALESCE(MAX(id), 0) FROM log').fetchone()[0]
        cursor = writer.execute('SELECT cursor FROM progress WHERE id=1').fetchone()[0]
        if cursor > end:
            with writer:
                writer.execute('DELETE FROM chats')
                writer.execute('UPDATE progress SET cursor=0 WHERE id=1')
            cursor = 0
        batches = 0
        while cursor < end and (max_batches is None or batches < max_batches):
            previous_cursor = cursor
            rows = reader.execute(
                'SELECT id, timestamp, group_id, user_id FROM log WHERE id>? AND id<=? ORDER BY id LIMIT ?',
                (cursor, end, _BATCH),
            ).fetchall()
            cursor = rows[-1][0] if rows else end
            with writer:
                # 同一派生索引也可能被另一个面板进程追赶，先在写事务内比较游标。
                writer.execute('BEGIN IMMEDIATE')
                stored = writer.execute('SELECT cursor FROM progress WHERE id=1').fetchone()[0]
                if stored != previous_cursor:
                    cursor = stored
                    continue
                writer.executemany('''
                    INSERT INTO chats VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(kind, chat_id) DO UPDATE SET
                        last_time=CASE WHEN excluded.last_id>last_id THEN excluded.last_time ELSE last_time END,
                        last_id=MAX(last_id, excluded.last_id), msg_count=msg_count+excluded.msg_count
                ''', _summarize(rows))
                writer.execute('UPDATE progress SET cursor=? WHERE id=1', (cursor,))
            batches += 1
            if max_batches is None:
                time.sleep(0.005)


def _schedule(source, index):
    key = str(index)
    with _jobs_lock:
        if key in _jobs:
            return
        _jobs.add(key)

    def run():
        try:
            sync_index(source, index)
        except Exception:
            log.exception('会话索引更新失败: %s', source)
        finally:
            with _jobs_lock:
                _jobs.discard(key)

    threading.Thread(target=run, name='message-chat-index', daemon=True).start()


@contextmanager
def chat_snapshot(source, cache_root, kind, search='', lookup_nicknames=None, group_path=None, remarks=()):
    """索引快照与尚未补算的最后一批合并。计数、搜索、排序均在 SQLite 中执行。"""
    source = Path(source)
    if not source.is_file():
        yield None
        return
    key = hashlib.sha256(str(source.resolve()).encode()).hexdigest()[:24]
    index = Path(cache_root) / (key + '.db')
    with closing(_open_index(index, source)) as conn, closing(_reader(source)) as reader:
        conn.create_function('text_lower', 1, lambda value: (value or '').lower(), deterministic=True)
        group_profiles = False
        if search and kind == 'group':
            conn.execute('CREATE TEMP TABLE labels(chat_id TEXT PRIMARY KEY, name TEXT) WITHOUT ROWID')
            conn.executemany('INSERT INTO labels VALUES (?,?)', ((gid, name) for gid, name in remarks if name))
            if group_path and Path(group_path).is_file():
                conn.execute('ATTACH DATABASE ? AS profile', (Path(group_path).resolve().as_uri() + '?mode=ro',))
                group_profiles = bool(conn.execute("SELECT 1 FROM profile.sqlite_master WHERE name='groups_users'").fetchone())
            conn.commit()
        conn.execute('BEGIN')
        cursor = conn.execute('SELECT cursor FROM progress WHERE id=1').fetchone()[0]
        reader.execute('BEGIN')
        end = reader.execute('SELECT COALESCE(MAX(id), 0) FROM log').fetchone()[0]
        reset = cursor > end
        if reset:
            cursor = 0
        tail = reader.execute(
            'SELECT id, timestamp, group_id, user_id FROM log WHERE id>? ORDER BY id DESC LIMIT ?', (cursor, _TAIL)
        ).fetchall() if cursor < end else []
        pending = bool(tail and reader.execute('SELECT 1 FROM log WHERE id>? AND id<? LIMIT 1', (cursor, tail[-1][0])).fetchone())
        reader.rollback()
        if cursor != end or reset:
            _schedule(source, index)
        if reset:
            source_sql = 'SELECT chat_id,last_time,last_id,msg_count FROM chats WHERE 0 AND kind=?'
        else:
            source_sql = 'SELECT chat_id,last_time,last_id,msg_count FROM chats WHERE kind=?'
        params = (kind,)
        if tail:
            conn.execute('CREATE TEMP TABLE tail(chat_id TEXT PRIMARY KEY,last_id INTEGER,last_time TEXT,msg_count INTEGER) WITHOUT ROWID')
            conn.executemany('INSERT INTO tail VALUES (?,?,?,?)', (row[1:] for row in _summarize(tail) if row[0] == kind))
            source_sql += ' AND NOT EXISTS (SELECT 1 FROM tail WHERE tail.chat_id=chats.chat_id)'
            source_sql += (' UNION ALL SELECT t.chat_id,t.last_time,t.last_id,t.msg_count+COALESCE(c.msg_count,0)'
                           ' FROM tail t LEFT JOIN chats c ON c.kind=? AND c.chat_id=t.chat_id AND ?')
            params += (kind, not reset)
        from_sql = f' FROM ({source_sql}) AS c'
        if search:
            if kind == 'user' and lookup_nicknames:
                # 仅查询当前快照中的会话；昵称与展示共用跨账号查找顺序和缓存。
                conn.execute('CREATE TEMP TABLE matched_names(chat_id TEXT PRIMARY KEY) WITHOUT ROWID')
                candidates = conn.execute('SELECT c.chat_id' + from_sql, params)
                while batch := candidates.fetchmany(500):
                    names = lookup_nicknames([row[0] for row in batch])
                    conn.executemany('INSERT INTO matched_names VALUES (?)',
                                     ((cid,) for cid, name in names.items() if search in name.lower()))
                from_sql += ' WHERE instr(text_lower(c.chat_id),?) OR c.chat_id IN (SELECT chat_id FROM matched_names)'
                params += (search,)
            elif kind == 'group':
                from_sql += ' LEFT JOIN labels AS label ON label.chat_id=c.chat_id'
                display = "COALESCE(label.name,c.chat_id)"
                if group_profiles:
                    from_sql += ' LEFT JOIN profile.groups_users AS g ON g.group_id=c.chat_id'
                    display = "COALESCE(label.name,NULLIF(g.group_name,''),c.chat_id)"
                from_sql += f' WHERE instr(text_lower(c.chat_id),?) OR instr(text_lower({display}),?)'
                params += (search, search)
            else:
                from_sql += " WHERE instr(text_lower(c.chat_id),?) OR instr('用户'||text_lower(substr(c.chat_id,-6)),?)"
                params += (search, search)
        yield conn, from_sql, params, pending
