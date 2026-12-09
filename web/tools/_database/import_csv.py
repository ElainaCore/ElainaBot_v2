"""从开放平台导出的 CSV 导入群和用户 OpenID。"""

import csv
import io
import logging
import sqlite3
import tempfile
from contextlib import ExitStack, closing, contextmanager, nullcontext
from pathlib import Path

from aiohttp import BodyPartReader, ClientPayloadError, web

from core.base.config import cfg
from core.base.tasks import finish_in_thread
from web.response import error, ok
from web.tools._database import browser as database_browser
from web.tools._message import shared as message_state

log = logging.getLogger('ElainaBot.web.database')

_TARGETS = {
    'group': ('groups_users', 'group_id', ('group_openid',)),
    'user': ('members', 'user_id', ('openid', 'user_openid')),
}
_MAX_UPLOAD = 128 * 1024 * 1024
_MAX_FILE_COUNT = 64
_CHUNK_SIZE = 128 * 1024


def _csv_openids(reader, index, column_count, target):
    for row in reader:
        if not row:
            continue
        if len(row) != column_count:
            raise ValueError(f'第 {reader.line_num} 行的列数与表头不一致')
        openid = row[index].strip()
        if not openid or len(openid) > 256 or any(char.isspace() or not char.isprintable() for char in openid):
            raise ValueError(f'第 {reader.line_num} 行的 OpenID 无效')
        yield target, openid


@contextmanager
def _read_openids(upload):
    with io.TextIOWrapper(upload, encoding='utf-8-sig', newline='') as text:
        reader = csv.reader(text, strict=True)
        columns = [column.strip() for column in next(reader, [])]
        matches = [
            (target, name)
            for target, (_, _, headers) in _TARGETS.items()
            for name in headers
            if name in columns
        ]
        if len(matches) != 1 or columns.count(matches[0][1]) != 1:
            raise ValueError('CSV 表头需要包含 group_openid 或 openid，且只能属于一种数据类型')
        target, column = matches[0]
        yield target, _csv_openids(reader, columns.index(column), len(columns), target)


def _import_openids(path, overwrite, uploads):
    uri = Path(path).as_uri() + '?mode=rw'
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
        conn.execute('CREATE TEMP TABLE csv_openids (target TEXT, openid TEXT, PRIMARY KEY (target, openid)) WITHOUT ROWID')
        targets = set()
        for filename, upload in uploads:
            try:
                with _read_openids(upload) as (target, values):
                    targets.add(target)
                    conn.executemany('INSERT OR IGNORE INTO csv_openids VALUES (?, ?)', values)
            except UnicodeDecodeError as exc:
                raise ValueError(f'{filename} 必须使用 UTF-8 编码') from exc
            except (ValueError, csv.Error) as exc:
                raise ValueError(f'{filename}：{exc}') from exc
        counts = dict(conn.execute('SELECT target, COUNT(*) FROM csv_openids GROUP BY target'))
        if not counts or targets != counts.keys():
            raise ValueError('群或好友 CSV 中没有可导入的 OpenID')
        conn.commit()

        results = {}
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            for target, unique in counts.items():
                table, column, _ = _TARGETS[target]
                if not conn.execute(
                    "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone() or column not in {row[1] for row in conn.execute(f'PRAGMA main.table_info({table})')}:
                    raise ValueError(f'机器人数据库缺少 {table}.{column}')
                added = conn.execute(
                    f'INSERT INTO main.{table} ({column}) '
                    f'SELECT openid FROM csv_openids WHERE target=? AND NOT EXISTS ('
                    f'SELECT 1 FROM main.{table} WHERE {column}=openid)', (target,),
                ).rowcount
                deleted = 0
                if overwrite:
                    deleted = conn.execute(
                        f'DELETE FROM main.{table} WHERE NOT EXISTS ('
                        f'SELECT 1 FROM csv_openids WHERE target=? AND openid=main.{table}.{column})', (target,),
                    ).rowcount
                results[target] = {'added': added, 'kept': unique - added, 'deleted': deleted}
    return results


async def _read_upload(request, cleanup):
    reader = await request.clone(client_max_size=_MAX_UPLOAD + 1024 * 1024).multipart()
    params = {}
    uploads = []
    size = 0
    async for field in reader:
        if not isinstance(field, BodyPartReader):
            raise ValueError('上传表单无效')
        if field.name != 'file':
            if field.name not in {'appid', 'overwrite'} or field.name in params:
                raise ValueError('上传表单字段无效')
            value = await field.read_chunk(_CHUNK_SIZE)
            if len(value) > 4096 or not field.at_eof():
                raise ValueError('上传表单字段过长')
            params[field.name] = value.decode('utf-8')
            continue
        filename = field.filename or ''
        if not filename.lower().endswith('.csv'):
            raise ValueError('仅支持上传 CSV 文件')
        if len(uploads) >= _MAX_FILE_COUNT:
            raise ValueError(f'一次最多可上传 {_MAX_FILE_COUNT} 个 CSV 文件')
        upload = cleanup.enter_context(_temporary_upload())
        while chunk := await field.read_chunk(_CHUNK_SIZE):
            size += len(chunk)
            if size > _MAX_UPLOAD:
                raise ValueError('CSV 文件总大小不能超过 128 MB')
            upload.write(chunk)
        upload.seek(0)
        uploads.append((filename, upload))
    return params, uploads


@contextmanager
def _temporary_upload():
    with tempfile.TemporaryFile(mode='w+b') as upload:
        yield upload


async def handle_import_csv(request: web.Request):
    """上传一个或多个 CSV，在同一个事务中合并 OpenID。"""
    with ExitStack() as cleanup:
        try:
            params, uploads = await _read_upload(request, cleanup)
            overwrite = params.get('overwrite', 'false')
            if overwrite not in {'true', 'false'} or not uploads:
                return error('请选择机器人并上传 CSV 文件')
            appid = params.get('appid', '')
            app = message_state._bot_manager
            bot = app.get_bot(appid) if app and appid else None
            configured = cfg.get_bot_config(appid) if appid else None
            if not bot and not (configured and configured.get('secret')):
                return error('所选机器人不存在', status=404)
            log_dir = Path(getattr(app, '_log_base', '') or database_browser._log_base_dir()).resolve()
            data_path = bot.log_service._resolve_db_path('data') if bot else log_dir / appid / 'data.db'
            path = Path(data_path).resolve()
            if path.parent.parent != log_dir or path.parent.name != appid or path.name != 'data.db':
                return error('机器人数据库路径无效', status=403)
            if bot and not path.is_file():
                await bot.log_service.db_execute('SELECT 1')
            if not path.is_file():
                return error('所选机器人没有可用的 data.db', status=404)
            refresh = getattr(app, '_group_info_refresh', None)
            lock = refresh.group_update_lock if refresh else nullcontext()
            async with lock:
                result = await finish_in_thread(_import_openids, path, overwrite == 'true', uploads)
        except (AssertionError, ConnectionError, ClientPayloadError, ValueError) as exc:
            return error(str(exc) or '上传表单无效')
        except web.HTTPRequestEntityTooLarge:
            return error('CSV 文件总大小不能超过 128 MB', status=413)
        except (OSError, sqlite3.Error) as exc:
            log.warning('导入 OpenID 失败: %s', exc)
            return error('无法写入目标数据库，请检查数据库是否可写', status=500)
    if 'group' in result:
        message_state._invalidate_full_access_cache()
    return ok(result)
