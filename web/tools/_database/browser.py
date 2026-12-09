"""数据库浏览器 — 查询/浏览/删除/搜索/挂载"""

import asyncio
import contextlib
import json
import logging
import os
import re
import sqlite3

from aiohttp import web

from core.base.config import cfg
from web.response import error, ok

log = logging.getLogger('ElainaBot.web.database')

_bot_manager = None
_base_dir = ''

# 判断是否为返回结果集的查询
_READ_PATTERN = re.compile(r'^\s*(SELECT|PRAGMA|EXPLAIN|WITH)\b', re.IGNORECASE)
_SQLITE_EXTENSIONS = ('.db', '.db3', '.s3db', '.sl3', '.sqlite', '.sqlite3')
_USER_TABLES = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'"


def _is_sqlite_path(path):
    return os.fspath(path).lower().endswith(_SQLITE_EXTENSIONS)


def _quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def set_context(bot_manager, base_dir: str):
    global _bot_manager, _base_dir
    _bot_manager = bot_manager
    _base_dir = base_dir


def _mounted_file():
    """挂载数据库配置文件路径"""
    return os.path.join(_base_dir, 'data', 'mounted_databases.json')


def _load_mounted():
    """读取已挂载的数据库路径列表"""
    try:
        with open(_mounted_file(), encoding='utf-8') as f:
            paths = json.load(f)
        return [p for p in paths if isinstance(p, str)]
    except (OSError, ValueError):
        return []


def _save_mounted(paths):
    """保存挂载的数据库路径列表"""
    fpath = _mounted_file()
    os.makedirs(os.path.dirname(fpath), exist_ok=True)
    with open(fpath, 'w', encoding='utf-8') as f:
        json.dump(paths, f, ensure_ascii=False, indent=2)


def _log_base_dir():
    """日志根目录"""
    log_dir = cfg.get('settings', 'logging.dir', 'log')
    return os.path.join(_base_dir, 'data', log_dir)


def _find_databases():
    """扫描所有机器人的 SQLite 文件, 返回 [{appid, name, path, size, date}]"""
    log_base = _log_base_dir()
    result = []
    if not os.path.isdir(log_base):
        return result

    for appid_dir in sorted(os.listdir(log_base)):
        appid_path = os.path.join(log_base, appid_dir)
        if not os.path.isdir(appid_path):
            continue

        bot_name = appid_dir
        if _bot_manager:
            bot = _bot_manager.get_bot(appid_dir)
            if bot:
                bot_name = bot.name or appid_dir

        base = {'appid': appid_dir, 'bot_name': bot_name}

        # 根目录下的 .db 文件 (data.db, dau.db 等)
        _collect_db_files(result, appid_path, base, '')

        # 日期子目录下的 .db 文件
        for date_dir in sorted(os.listdir(appid_path), reverse=True):
            date_path = os.path.join(appid_path, date_dir)
            if os.path.isdir(date_path) and re.match(r'^\d{4}-\d{2}-\d{2}$', date_dir):
                _collect_db_files(result, date_path, base, date_dir)

    return result


def _mounted_databases():
    """已挂载的数据库列表, 返回 [{appid, bot_name, name, path, size, date, mounted}]"""
    result = []
    base_abs = os.path.abspath(_base_dir)
    for p in _load_mounted():
        abs_path = os.path.abspath(p)
        rel = os.path.relpath(abs_path, base_abs).replace('\\', '/')
        result.append(
            {
                'appid': '_mounted',
                'bot_name': '挂载数据库',
                'name': rel,
                'path': abs_path.replace('\\', '/'),
                'size': os.path.getsize(abs_path) if os.path.isfile(abs_path) else 0,
                'date': '',
                'mounted': True,
                'missing': not os.path.isfile(abs_path),
            }
        )
    return result


def _collect_db_files(result, directory, base, date):
    """扫描目录下的 SQLite 文件并追加到 result"""
    for f in sorted(os.listdir(directory)):
        fpath = os.path.join(directory, f)
        if _is_sqlite_path(f) and os.path.isfile(fpath):
            result.append(
                {
                    **base,
                    'name': f,
                    'path': fpath.replace('\\', '/'),
                    'size': os.path.getsize(fpath),
                    'date': date,
                }
            )


def _validate_db_path(db_path):
    """校验路径为 log 目录下或已挂载的 SQLite 文件"""
    abs_path = os.path.abspath(db_path)
    if not _is_sqlite_path(abs_path):
        return False, ''
    if not os.path.isfile(abs_path):
        return False, ''
    log_base = os.path.abspath(_log_base_dir())
    if abs_path == log_base or abs_path.startswith(log_base + os.sep):
        return True, abs_path
    mounted = {os.path.abspath(p) for p in _load_mounted()}
    if abs_path in mounted:
        return True, abs_path
    return False, ''


def _open_readonly(db_path):
    """以只读方式打开 SQLite"""
    uri = f'file:{db_path}?mode=ro'
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.text_factory = lambda b: b.decode('utf-8', errors='replace')
    return conn


def _open_readwrite(db_path):
    """以读写方式打开 SQLite"""
    conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.text_factory = lambda b: b.decode('utf-8', errors='replace')
    return conn


def _list_tables_sync(db_path):
    """读取数据库表结构和行数。"""
    with contextlib.closing(_open_readonly(db_path)) as conn:
        tables = []
        for row in conn.execute(f'{_USER_TABLES} ORDER BY name'):
            tname = row['name']
            quoted_table = _quote_identifier(tname)
            count_row = conn.execute(f'SELECT COUNT(*) as c FROM {quoted_table}').fetchone()
            count = count_row['c'] if count_row else 0
            columns = [
                {
                    'name': col['name'],
                    'type': col['type'],
                    'notnull': bool(col['notnull']),
                    'pk': bool(col['pk']),
                }
                for col in conn.execute(f'PRAGMA table_info({quoted_table})')
            ]
            tables.append({'name': tname, 'count': count, 'columns': columns})
    return tables


def _table_metadata(conn, table):
    """返回表元数据, 并明确区分普通表与 WITHOUT ROWID 表。"""
    schema = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    if not schema:
        raise LookupError(f'表不存在: {table}')
    quoted_table = '"' + table.replace('"', '""') + '"'
    columns = list(conn.execute(f'PRAGMA table_info({quoted_table})'))
    without_rowid = bool(re.search(
        r'\bWITHOUT\s+ROWID\b', schema['sql'] or '', re.IGNORECASE))
    primary_key = [
        col['name'] for col in sorted(columns, key=lambda col: col['pk'])
        if col['pk']
    ]
    return columns, without_rowid, primary_key


def _synthetic_row_key(row, primary_key):
    """为 WITHOUT ROWID 表生成可往返传输的行键。"""
    return json.dumps(
        [row.get(name) for name in primary_key],
        ensure_ascii=False,
        separators=(',', ':'),
    )


def _default_order(primary_key, without_rowid):
    if not without_rowid:
        return 'ORDER BY rowid DESC'
    if primary_key:
        return 'ORDER BY ' + ', '.join(
            f'{_quote_identifier(name)} DESC' for name in primary_key)
    return ''


def _query_table_sync(db_path, table, page, page_size, order_by, order_dir):
    """执行分页查询。"""
    with contextlib.closing(_open_readonly(db_path)) as conn:
        columns, without_rowid, primary_key = _table_metadata(conn, table)
        total = conn.execute(f'SELECT COUNT(*) as c FROM {_quote_identifier(table)}').fetchone()['c']
        # 旧版前端或外部调用可能仍传入 rowid；对无 rowid 表以及未知列
        # 统一回退到安全默认排序，避免再次把查询打成 500。
        column_names = {col['name'] for col in columns}
        if order_by not in column_names:
            order_by = ''
        order_clause = (
            f'ORDER BY {_quote_identifier(order_by)} {order_dir}'
            if order_by else _default_order(primary_key, without_rowid)
        )
        offset = (page - 1) * page_size
        select_clause = (
            'rowid AS _rowid, *' if not without_rowid else '*')
        rows = conn.execute(
            f'SELECT {select_clause} FROM "{table}" {order_clause} LIMIT ? OFFSET ?',
            (page_size, offset),
        ).fetchall()
        data = []
        for row in rows:
            item = dict(row)
            if without_rowid:
                item['_rowid'] = _synthetic_row_key(item, primary_key)
            elif '_rowid' not in item:
                item['_rowid'] = row['rowid']
            data.append(item)
        columns = [{'name': col['name'], 'type': col['type']} for col in columns]
    return {'rows': data, 'columns': columns, 'total': total, 'page': page, 'page_size': page_size}


def _execute_sql_sync(db_path, sql, is_read):
    """执行数据库 SQL。"""
    with contextlib.closing(_open_readwrite(db_path)) as conn:
        statements = [s.strip() for s in sql.split(';') if s.strip()]
        if len(statements) > 1 and not is_read:
            conn.executescript(sql)
            return {'affected': -1}, f'已执行 {len(statements)} 条语句'

        cursor = conn.execute(sql)
        if is_read:
            rows = cursor.fetchmany(1001)
            truncated = len(rows) > 1000
            rows = rows[:1000]
            columns = [{'name': desc[0], 'type': ''} for desc in cursor.description] if cursor.description else []
            return {'rows': [dict(r) for r in rows], 'columns': columns, 'total': len(rows), 'truncated': truncated}, ''

        affected = cursor.rowcount
        conn.commit()
        return {'affected': affected}, f'执行成功, 影响 {affected} 行'


def _search_database_sync(db_path, keyword, limit, table='', column=''):
    """在整个数据库或指定表与列中执行模糊搜索。"""
    escaped = keyword.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    pattern = f'%{escaped}%'
    with contextlib.closing(_open_readonly(db_path)) as conn:
        results = []
        if column and not table:
            raise ValueError('指定搜索列时必须先选择表')
        if table:
            table_rows = conn.execute(f'{_USER_TABLES} AND name=?', (table,)).fetchall()
            if not table_rows:
                raise LookupError(f'表不存在: {table}')
        else:
            table_rows = conn.execute(f'{_USER_TABLES} ORDER BY name').fetchall()

        for trow in table_rows:
            tname = trow['name']
            raw_columns, without_rowid, primary_key = _table_metadata(conn, tname)
            columns = [{'name': col['name'], 'type': col['type']} for col in raw_columns]
            column_names = [
                item['name'] for item in columns
                if not column or item['name'] == column
            ]
            if column and not column_names:
                raise LookupError(f'列不存在: {column}')
            if not column_names:
                continue
            conds = ' OR '.join(
                f"CAST({_quote_identifier(name)} AS TEXT) LIKE ? ESCAPE '\\'"
                for name in column_names
            )
            params = [pattern] * len(column_names)
            quoted_table = _quote_identifier(tname)
            try:
                total = conn.execute(f'SELECT COUNT(*) as c FROM {quoted_table} WHERE {conds}', params).fetchone()['c']
                if not total:
                    continue
                select_clause = (
                    'rowid AS _rowid, *' if not without_rowid else '*')
                rows = conn.execute(
                    f'SELECT {select_clause} FROM {quoted_table} WHERE {conds} '
                    f'{_default_order(primary_key, without_rowid)} LIMIT ?',
                    params + [limit],
                ).fetchall()
            except sqlite3.Error:
                if table:
                    raise
                continue
            data = []
            for row in rows:
                item = dict(row)
                if without_rowid:
                    item['_rowid'] = _synthetic_row_key(item, primary_key)
                elif '_rowid' not in item:
                    item['_rowid'] = row['rowid']
                data.append(item)
            results.append({'table': tname, 'columns': columns, 'data': data, 'total': total})
    return results


def _delete_rows_sync(db_path, table, rowids):
    """删除普通表的 rowid 或 WITHOUT ROWID 表的合成主键行键。"""
    with contextlib.closing(_open_readwrite(db_path)) as conn:
        _columns, without_rowid, primary_key = _table_metadata(conn, table)
        if without_rowid:
            if not primary_key:
                raise ValueError(f'表没有可用主键: {table}')
            clauses = []
            params = []
            for rowid in rowids:
                try:
                    values = json.loads(rowid) if isinstance(rowid, str) else rowid
                except (TypeError, ValueError):
                    raise ValueError('无效的合成行键') from None
                if not isinstance(values, list) or len(values) != len(primary_key):
                    raise ValueError('无效的合成行键')
                clauses.append('(' + ' AND '.join(
                    f'"{name}"=?' for name in primary_key) + ')')
                params.extend(values)
            cursor = conn.execute(
                f'DELETE FROM "{table}" WHERE ' + ' OR '.join(clauses), params)
        else:
            if not all(isinstance(rowid, int) for rowid in rowids):
                raise ValueError('rowids 必须是整数数组')
            placeholders = ','.join('?' * len(rowids))
            cursor = conn.execute(
                f'DELETE FROM "{table}" WHERE rowid IN ({placeholders})', rowids)
        deleted = cursor.rowcount
        conn.commit()
    return deleted


# ==================== API handlers ====================


async def handle_list_databases(request: web.Request):
    """列出所有数据库文件 (含已挂载)"""
    databases = _find_databases() + _mounted_databases()
    return ok({'databases': databases})


async def handle_list_tables(request: web.Request):
    """列出某个数据库的所有表"""
    body = await request.json()
    db_path = body.get('path', '')
    if not db_path:
        return error('缺少 path', status=400)

    valid, abs_path = _validate_db_path(db_path)
    if not valid:
        return error('无效路径', status=403)

    try:
        tables = await asyncio.to_thread(_list_tables_sync, abs_path)
        return ok({'tables': tables})
    except Exception as e:
        log.warning(f'列出表失败: {e}')
        return error(str(e), status=500)


async def handle_query_table(request: web.Request):
    """分页查询表数据"""
    body = await request.json()
    db_path = body.get('path', '')
    table = body.get('table', '')
    page = max(1, int(body.get('page', 1)))
    page_size = min(200, max(1, int(body.get('page_size', 50))))
    order_by = body.get('order_by', '')
    order_dir = body.get('order_dir', 'DESC')

    if not db_path or not table:
        return error('缺少参数', status=400)

    valid, abs_path = _validate_db_path(db_path)
    if not valid:
        return error('无效路径', status=403)

    # 防注入: 表名只允许字母数字下划线
    if not re.match(r'^[\w]+$', table):
        return error('无效表名', status=400)

    if order_dir.upper() not in ('ASC', 'DESC'):
        order_dir = 'DESC'

    if order_by and not re.match(r'^[\w]+$', order_by):
        order_by = ''

    try:
        result = await asyncio.to_thread(_query_table_sync, abs_path, table, page, page_size, order_by, order_dir)
        return ok(result)
    except LookupError as e:
        return error(str(e), status=404)
    except Exception as e:
        log.warning(f'查询表失败: {e}')
        return error(str(e), status=500)


async def handle_execute_sql(request: web.Request):
    """执行任意 SQL (支持 SELECT / INSERT / UPDATE / DELETE / DDL 等全部指令)"""
    body = await request.json()
    db_path = body.get('path', '')
    sql = (body.get('sql', '') or '').strip()

    if not db_path or not sql:
        return error('缺少参数', status=400)

    valid, abs_path = _validate_db_path(db_path)
    if not valid:
        return error('无效路径', status=403)

    is_read = _READ_PATTERN.match(sql)

    # 在游标读取端限制结果，避免给 PRAGMA/EXPLAIN 拼接非法 LIMIT。

    try:
        data, message = await asyncio.to_thread(_execute_sql_sync, abs_path, sql, bool(is_read))
        return ok(data, message=message)
    except Exception as e:
        return error(str(e), status=400)


async def handle_search_database(request: web.Request):
    """在数据库中搜索，支持限定表和列。"""
    body = await request.json()
    db_path = body.get('path') or ''
    keyword = str(body.get('keyword', '') or '').strip()
    table = body.get('table') or ''
    column = body.get('column') or ''

    if not db_path or not keyword:
        return error('缺少参数 (path/keyword)', status=400)
    if not all(isinstance(value, str) for value in (db_path, table, column)):
        return error('path、table 和 column 必须是字符串', status=400)
    if column and not table:
        return error('指定搜索列时必须先选择表', status=400)
    try:
        limit = min(200, max(1, int(body.get('limit', 50))))
    except (TypeError, ValueError, OverflowError):
        return error('limit 必须是整数', status=400)

    valid, abs_path = _validate_db_path(db_path)
    if not valid:
        return error('无效路径', status=403)

    try:
        results = await asyncio.to_thread(
            _search_database_sync, abs_path, keyword, limit, table, column)
        return ok({'results': results, 'keyword': keyword})
    except ValueError as e:
        return error(str(e), status=400)
    except LookupError as e:
        return error(str(e), status=404)
    except Exception as e:
        log.warning(f'数据库搜索失败: {e}')
        return error(str(e), status=500)


async def handle_browse_files(request: web.Request):
    """浏览框架目录下的文件夹与 SQLite 文件 (用于挂载选择)"""
    body = await request.json()
    rel_dir = str(body.get('dir', '') or '').strip().strip('/')

    base_abs = os.path.abspath(_base_dir)
    target = os.path.abspath(os.path.join(base_abs, rel_dir)) if rel_dir else base_abs
    if not (target == base_abs or target.startswith(base_abs + os.sep)):
        return error('无效路径', status=403)
    if not os.path.isdir(target):
        return error('目录不存在', status=404)

    dirs, files = [], []
    try:
        for f in sorted(os.listdir(target)):
            if f.startswith('.') or f in ('__pycache__', 'node_modules'):
                continue
            fpath = os.path.join(target, f)
            if os.path.isdir(fpath):
                dirs.append({'name': f, 'type': 'dir'})
            elif _is_sqlite_path(f) and os.path.isfile(fpath):
                files.append({'name': f, 'type': 'db', 'size': os.path.getsize(fpath), 'path': fpath.replace('\\', '/')})
    except OSError as e:
        return error(str(e), status=500)

    rel = os.path.relpath(target, base_abs).replace('\\', '/')
    return ok({'dir': '' if rel == '.' else rel, 'items': dirs + files})


async def handle_mount_database(request: web.Request):
    """挂载一个框架目录下的 SQLite 文件 (永久保留)"""
    body = await request.json()
    db_path = str(body.get('path', '') or '').strip()
    if not db_path:
        return error('缺少 path', status=400)

    abs_path = os.path.abspath(db_path)
    base_abs = os.path.abspath(_base_dir)
    if not abs_path.startswith(base_abs + os.sep):
        return error('只能挂载框架目录下的数据库', status=403)
    if not _is_sqlite_path(abs_path) or not os.path.isfile(abs_path):
        return error('不是支持的 SQLite 数据库文件', status=400)

    mounted = _load_mounted()
    norm = abs_path.replace('\\', '/')
    if norm not in mounted:
        mounted.append(norm)
        _save_mounted(mounted)
    return ok({'path': norm})


async def handle_unmount_database(request: web.Request):
    """取消挂载 (不删除文件)"""
    body = await request.json()
    db_path = str(body.get('path', '') or '').strip()
    if not db_path:
        return error('缺少 path', status=400)

    abs_path = os.path.abspath(db_path).replace('\\', '/')
    mounted = _load_mounted()
    remaining = [p for p in mounted if os.path.abspath(p).replace('\\', '/') != abs_path]
    if len(remaining) != len(mounted):
        _save_mounted(remaining)
    return ok()


async def handle_delete_rows(request: web.Request):
    """删除表中的单条或多条数据。

    普通表使用整数 ``rowid``；WITHOUT ROWID 表使用查询结果返回的
    JSON 主键数组作为行键。
    """
    body = await request.json()
    db_path = body.get('path', '')
    table = body.get('table', '')
    rowids = body.get('rowids', [])

    if not db_path or not table or not rowids:
        return error('缺少参数 (path/table/rowids)', status=400)

    if not re.match(r'^[\w]+$', table):
        return error('无效表名', status=400)

    if not isinstance(rowids, list) or not all(
        isinstance(rowid, (int, str)) and not isinstance(rowid, bool)
        for rowid in rowids
    ):
        return error('rowids 必须是整数或 JSON 主键数组', status=400)

    valid, abs_path = _validate_db_path(db_path)
    if not valid:
        return error('无效路径', status=403)

    try:
        deleted = await asyncio.to_thread(_delete_rows_sync, abs_path, table, rowids)
        return ok({'deleted': deleted})
    except LookupError as e:
        return error(str(e), status=404)
    except ValueError as e:
        return error(str(e), status=400)
    except Exception as e:
        log.warning(f'删除数据失败: {e}')
        return error(str(e), status=500)
