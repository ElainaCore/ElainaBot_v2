"""从开放平台导出的 CSV 或 ZIP 导入群和用户 OpenID。"""

import csv
import io
import logging
import sqlite3
import tempfile
import zipfile
import zlib
from contextlib import ExitStack, closing, contextmanager, nullcontext
from lzma import LZMAError
from pathlib import Path, PurePosixPath

from aiohttp import BodyPartReader, ClientPayloadError, web

from core.base.config import cfg
from core.base.tasks import finish_in_thread
from core.storage.log import LogService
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
            raise ValueError('CSV 表头需要包含 group_openid、openid 或 user_openid 中的一列')
        target, column = matches[0]
        yield target, _csv_openids(reader, columns.index(column), len(columns), target)


@contextmanager
def _csv_files(filename, upload, size):
    if filename.lower().endswith('.csv'):
        yield ((filename, size, nullcontext(upload)),)
        return

    try:
        with zipfile.ZipFile(upload) as archive:
            members = []
            for member in archive.infolist():
                path = PurePosixPath(member.filename)
                if not member.is_dir() and path.suffix.lower() == '.csv' and '__MACOSX' not in path.parts and not path.name.startswith('._'):
                    members.append(member)
            if not members:
                raise ValueError(f'{filename} 中没有可导入的 CSV 文件')
            yield ((f'{filename}/{member.filename}', member.file_size, archive.open(member)) for member in members)
    except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, LZMAError, zlib.error) as exc:
        raise ValueError(f'{filename}：ZIP 无法读取，文件可能损坏、已加密或使用了不支持的压缩方式') from exc


def _stage_openids(conn, uploads):
    targets = set()
    csv_count = total_size = 0
    for filename, upload, size in uploads:
        with _csv_files(filename, upload, size) as files:
            for csv_name, csv_size, source in files:
                with source as csv_upload:
                    csv_count += 1
                    total_size += csv_size
                    if csv_count > _MAX_FILE_COUNT:
                        raise ValueError(f'一次最多可导入 {_MAX_FILE_COUNT} 个 CSV 文件（含 ZIP 内的文件）')
                    if total_size > _MAX_UPLOAD:
                        raise ValueError('CSV 文件总大小不能超过 128 MB（按 ZIP 解压后计算）')
                    try:
                        with _read_openids(csv_upload) as (target, values):
                            targets.add(target)
                            conn.executemany('INSERT OR IGNORE INTO csv_openids VALUES (?, ?)', values)
                    except UnicodeDecodeError as exc:
                        raise ValueError(f'{csv_name} 必须使用 UTF-8 编码') from exc
                    except (ValueError, csv.Error) as exc:
                        raise ValueError(f'{csv_name}：{exc}') from exc
    return targets


def _import_openids(path, overwrite, uploads):
    uri = Path(path).as_uri() + '?mode=rw'
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
        conn.execute('CREATE TEMP TABLE csv_openids (target TEXT, openid TEXT, PRIMARY KEY (target, openid)) WITHOUT ROWID')
        targets = _stage_openids(conn, uploads)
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
        if not filename.lower().endswith(('.csv', '.zip')):
            raise ValueError('仅支持上传 CSV 或 ZIP 文件')
        if len(uploads) >= _MAX_FILE_COUNT:
            raise ValueError(f'一次最多可上传 {_MAX_FILE_COUNT} 个文件')
        upload = cleanup.enter_context(_temporary_upload())
        while chunk := await field.read_chunk(_CHUNK_SIZE):
            size += len(chunk)
            if size > _MAX_UPLOAD:
                raise web.HTTPRequestEntityTooLarge(max_size=_MAX_UPLOAD, actual_size=size)
            upload.write(chunk)
        uploaded_size = upload.tell()
        upload.seek(0)
        uploads.append((filename, upload, uploaded_size))
    return params, uploads


@contextmanager
def _temporary_upload():
    with tempfile.TemporaryFile(mode='w+b') as upload:
        yield upload


async def handle_import_csv(request: web.Request):
    """上传 CSV 或 ZIP，在同一个事务中合并 OpenID。"""
    with ExitStack() as cleanup:
        try:
            params, uploads = await _read_upload(request, cleanup)
            overwrite = params.get('overwrite', 'false')
            appid = params.get('appid', '')
            if not appid or not uploads:
                return error('请选择机器人并上传 CSV 或 ZIP 文件')
            if overwrite not in {'true', 'false'}:
                return error('覆盖导入选项无效')
            app = message_state._bot_manager
            bot = app.get_bot(appid) if app else None
            configured = cfg.get_bot_config(appid)
            if not bot and not (configured and configured.get('secret')):
                return error('所选机器人不存在', status=404)
            log_dir = Path(getattr(app, '_log_base', '') or database_browser._log_base_dir()).resolve()
            data_path = bot.log_service._resolve_db_path('data') if bot else log_dir / appid / 'data.db'
            path = Path(data_path).resolve()
            if path.parent.parent != log_dir or path.parent.name != appid or path.name != 'data.db':
                return error('机器人数据库路径无效', status=403)
            refresh = getattr(app, '_group_info_refresh', None)
            lock = refresh.group_update_lock if refresh else nullcontext()
            async with lock:
                if not path.exists():
                    if bot:
                        await bot.log_service.db_execute('SELECT 1')
                    else:
                        service = LogService(log_dir, appid, wal_mode=cfg.get('settings', 'logging.wal_mode', True))
                        try:
                            await service.db_execute('SELECT 1')
                        finally:
                            await service.shutdown()
                result = await finish_in_thread(_import_openids, path, overwrite == 'true', uploads)
        except (AssertionError, ConnectionError, ClientPayloadError, ValueError) as exc:
            return error(str(exc) or '上传表单无效')
        except web.HTTPRequestEntityTooLarge:
            return error('上传文件总大小不能超过 128 MB', status=413)
        except (OSError, sqlite3.Error) as exc:
            log.warning('导入 OpenID 失败: %s', exc)
            return error('无法写入目标数据库，请检查数据库是否可写', status=500)
    if 'group' in result:
        message_state._invalidate_full_access_cache()
    return ok(result)
