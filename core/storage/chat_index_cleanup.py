"""回收源日志已经消失的面板会话索引。"""

import asyncio
import hashlib
import logging
import re
import sqlite3
from contextlib import closing, suppress
from pathlib import Path

log = logging.getLogger('ElainaBot.web.message')


def prune_chat_indexes(directory):
    for index in Path(directory).glob('*.db'):
        if not re.fullmatch(r'[0-9a-f]{24}', index.stem) or index.is_symlink():
            continue
        try:
            with closing(sqlite3.connect(index.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
                row = conn.execute('SELECT source FROM progress WHERE id=1').fetchone()
            if not row:
                continue
            source = row[0].rsplit(':', 2)[0]
            if hashlib.sha256(source.encode()).hexdigest()[:24] != index.stem:
                continue
            try:
                Path(source).stat()
            except FileNotFoundError:
                index.unlink()
                for suffix in ('-wal', '-shm'):
                    Path(str(index) + suffix).unlink(missing_ok=True)
        except (sqlite3.Error, OSError, ValueError):
            # 打开的 Windows 数据库不能删除，下次巡检重试。
            log.debug('跳过正在使用或不可读的会话索引 %s', index, exc_info=True)


async def clean_chat_indexes(directory, stop, run_io):
    while not stop.is_set():
        try:
            await run_io(prune_chat_indexes, directory)
        except OSError as exc:
            log.warning('会话索引目录清理失败: %s', exc)
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=3600)
