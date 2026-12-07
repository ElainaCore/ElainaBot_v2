"""WS 事件拥塞时使用的临时磁盘 FIFO，连接停用时释放。"""

import asyncio
import marshal
import sqlite3
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from core.base.logger import SERVICE, get_logger
from core.base.metrics import counter
from core.message.event import Event

# 原生帧字段均为 JSON 值。仅进程内的屏障、回调和连接上下文随索引保存。
_DATA_FIELDS = tuple(name for name in Event.__slots__ if not name.startswith('_')
                     and name not in {'connection_context', 'group_lifecycle_delivery'})
_LOCAL_FIELDS = tuple(name for name in Event.__slots__ if name not in _DATA_FIELDS)
_MAX_RECORDS = 4096
_MAX_BYTES = 64 * 1024 * 1024
_STAGING_RECORDS = 32
_STAGING_BYTES = 4 * 1024 * 1024
log = get_logger(SERVICE, 'WebSocket')


class WSOverflow:
    def __init__(self):
        self.pending = deque()
        self._bytes = 0
        self._staging = deque()
        self._staged_bytes = 0
        self.capacity_changed = asyncio.Event()
        self._writer = None
        self._db = None
        # 同步插件可能占满默认线程池，落盘仍需及时返回收包循环。
        self._executor = ThreadPoolExecutor(1, thread_name_prefix='ws-overflow')

    def _write(self, contents):
        if self._db is None:
            # 空文件名创建 SQLite 临时库，进程退出也会回收，不污染机器人日志目录。
            db = sqlite3.connect('', isolation_level=None)
            try:
                db.execute('PRAGMA journal_mode=OFF')
                db.execute('PRAGMA cache_size=-256')
                db.execute('CREATE TABLE events(body BLOB NOT NULL)')
            except BaseException:
                db.close()
                raise
            self._db = db
        row = self._db.execute('INSERT INTO events(body) VALUES (?)', (contents,))
        return row.lastrowid

    def put(self, event, prepare):
        if len(self.pending) >= _MAX_RECORDS or len(self._staging) >= _STAGING_RECORDS:
            return False
        available = min(_MAX_BYTES - self._bytes, _STAGING_BYTES - self._staged_bytes)
        contents = marshal.dumps(tuple(getattr(event, name) for name in _DATA_FIELDS))
        if len(contents) > available:
            return False
        # 取得写前容量后才登记生命周期，后续帧可立即登记各自的屏障。
        prepare(event)
        contents = marshal.dumps(tuple(getattr(event, name) for name in _DATA_FIELDS))
        size = len(contents)
        if size > available:
            raise ValueError('WS 接收回调修改后的事件超过暂存预算')
        ready = asyncio.get_running_loop().create_future()
        self.pending.append((ready, size, tuple(getattr(event, name) for name in _LOCAL_FIELDS)))
        self._staging.append((contents, ready))
        self._staged_bytes += size
        self._bytes += size
        if self._writer is None or self._writer.done():
            self._writer = asyncio.create_task(self._flush_staging())
        return True

    async def _flush_staging(self):
        delay = 1
        while self._staging:
            contents, ready = self._staging[0]
            try:
                number = await asyncio.get_running_loop().run_in_executor(self._executor, self._write, contents)
            except (OSError, sqlite3.Error) as exc:
                counter('ws_overflow_write_errors')
                log.warning('WS 暂存写入失败，保留已接收帧，%d 秒后重试: %s', delay, exc)
                await asyncio.sleep(delay)
                delay = min(60, delay * 2)
                continue
            self._staging.popleft()
            self._staged_bytes -= len(contents)
            self.capacity_changed.set()
            ready.set_result(number)
            delay = 1
            del contents

    def _discard(self, number):
        self._db.execute('DELETE FROM events WHERE rowid=?', (number,))

    def _read(self, number):
        row = self._db.execute('SELECT body FROM events WHERE rowid=?', (number,)).fetchone()
        values = marshal.loads(row[0])
        self._discard(number)
        return values

    async def take(self):
        ready, size, local = self.pending[0]
        number = await asyncio.shield(ready)
        values = await asyncio.get_running_loop().run_in_executor(self._executor, self._read, number)
        self.pending.popleft()
        self._bytes -= size
        self.capacity_changed.set()
        event = Event()
        for name, value in zip(_DATA_FIELDS, values, strict=True):
            setattr(event, name, value)
        for name, value in zip(_LOCAL_FIELDS, local, strict=True):
            setattr(event, name, value)
        return event

    async def close(self):
        if self._writer is not None:
            self._writer.cancel()
            await asyncio.gather(self._writer, return_exceptions=True)
        def cleanup():
            if self._db is not None:
                self._db.close()
                self._db = None
        try:
            await asyncio.get_running_loop().run_in_executor(self._executor, cleanup)
        finally:
            self._executor.shutdown(wait=False)
            self.pending.clear()
            self._staging.clear()
