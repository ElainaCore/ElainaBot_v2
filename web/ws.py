"""WebSocket 管理 — 实时推送日志/系统状态"""

import asyncio
import contextlib
import json
import logging
import threading
from collections import deque

from aiohttp import WSMsgType, web

import web.auth as auth
from core.base.logger import now_str
from core.base.metrics import counter
from core.base.tasks import spawn

log = logging.getLogger('ElainaBot.web.ws')

_BROADCAST_QUEUE_MAX = 2048
_WS_SEND_TIMEOUT = 5.0


# ==================== WSBroadcast ====================


class WSBroadcast:
    """WebSocket/SSE 广播管理 (封装模块级全局状态)"""

    def __init__(self):
        self._clients: set = set()
        self._sse_queues: set = set()
        self._sse_tasks: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending = deque(maxlen=_BROADCAST_QUEUE_MAX)
        self._lock = threading.Lock()
        self._active = False
        self._drain_task = None

    @property
    def clients(self):
        return self._clients

    @property
    def sse_queues(self):
        return self._sse_queues

    def has_clients(self) -> bool:
        return bool(self._clients or self._sse_queues)

    async def broadcast(self, msg_type: str, data: dict):
        """向所有连接的面板客户端广播消息 (WS + SSE)"""
        if not self.has_clients():
            return
        payload = json.dumps({'type': msg_type, 'data': data}, ensure_ascii=False, default=str)
        # WebSocket
        async def send(ws):
            if ws not in self._clients:
                return
            try:
                async with asyncio.timeout(_WS_SEND_TIMEOUT):
                    await ws.send_str(payload)
            except Exception:
                self._clients.discard(ws)
                # 超时客户端不能继续占用广播队列；关闭也必须有时间上限。
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(_WS_SEND_TIMEOUT):
                        await ws.close()

        await asyncio.gather(*(send(ws) for ws in tuple(self._clients)))
        # SSE
        for q in list(self._sse_queues):
            with contextlib.suppress(Exception):
                q.put_nowait(payload)

    def _start_drain(self):
        if self._loop is asyncio.get_running_loop() and self._drain_task is None:
            self._drain_task = asyncio.create_task(self._drain())
            self._drain_task.add_done_callback(self._drain_finished)

    async def _drain(self):
        while self.has_clients():
            with self._lock:
                if not self._pending:
                    return
                msg_type, data = self._pending.popleft()
            await self.broadcast(msg_type, data)

    def _drain_finished(self, task):
        if not task.cancelled() and (exc := task.exception()) is not None:
            log.error('面板广播失败: %r', exc)
        if task is not self._drain_task:
            return
        self._drain_task = None
        with self._lock:
            if not self.has_clients():
                self._pending.clear()
            self._active = bool(self._pending)
            if self._active:
                self._loop.call_soon(self._start_drain)

    def schedule_broadcast(self, msg_type: str, data: dict):
        """把广播放入单一有界发送队列，避免每条日志创建一个 Task。"""
        if not self.has_clients():
            return
        with self._lock:
            if not self.has_clients():
                return
            if self._loop is None:
                try:
                    self._loop = asyncio.get_running_loop()
                except RuntimeError:
                    return
            if self._loop.is_closed():
                return
            if len(self._pending) == self._pending.maxlen:
                counter('panel_broadcast_dropped')
            self._pending.append((msg_type, data))
            if not self._active:
                self._active = True
                try:
                    self._loop.call_soon_threadsafe(self._start_drain)
                except RuntimeError:
                    self._pending.clear()
                    self._active = False

    def push_log(self, log_type: str, entry: dict):
        """实时推送日志到面板 (进入有界发送队列)"""
        if not self.has_clients():
            return
        if 'timestamp' not in entry:
            entry['timestamp'] = now_str()
        self.schedule_broadcast('new_log', {'log_type': log_type, **entry})

    def push_system_info(self, data: dict):
        """推送系统信息更新"""
        if not self.has_clients():
            return
        self.schedule_broadcast('system_info', data)

    def clear(self):
        """清理所有连接 (用于测试隔离)"""
        if self._drain_task and not self._drain_task.done():
            self._drain_task.cancel()
        self._drain_task = None
        for task in self._sse_tasks:
            task.cancel()
        self._sse_tasks.clear()
        with self._lock:
            self._clients.clear()
            self._sse_queues.clear()
            self._pending.clear()
            self._active = False
            self._loop = None

    def shutdown(self):
        """服务器关闭时主动断开所有面板连接, 避免阻塞 runner.shutdown()"""
        for ws in list(self._clients):
            with contextlib.suppress(Exception, RuntimeError):
                spawn(ws.close(code=1001, message=b'Server shutdown'))
        self.clear()


# 模块级单例
_broadcast = WSBroadcast()


def get_broadcast() -> WSBroadcast:
    """获取广播管理器单例"""
    return _broadcast


def reset_broadcast():
    """重置广播管理器 (用于测试)"""
    global _broadcast
    _broadcast.clear()
    _broadcast = WSBroadcast()
    return _broadcast


# ==================== 模块级兼容函数 ====================


async def broadcast(msg_type: str, data: dict):
    """向所有连接的面板客户端广播消息 (WS + SSE)"""
    await _broadcast.broadcast(msg_type, data)


def push_log(log_type: str, entry: dict):
    """实时推送日志到面板"""
    _broadcast.push_log(log_type, entry)


def push_system_info(data: dict):
    """推送系统信息更新"""
    _broadcast.push_system_info(data)


# ==================== WebSocket 处理器 ====================


async def handle_ws(request: web.Request) -> web.WebSocketResponse:
    """WebSocket 端点。"""
    if not auth.validate_token(request) or not auth.is_same_origin(request):
        return web.Response(status=401, text='Unauthorized')  # type: ignore[return-value]  # auth failure before WS upgrade

    # 禁用 permessage-deflate: 部分代理/加速层无法正确转发压缩帧, 会导致浏览器报 Invalid frame header
    ws = web.WebSocketResponse(heartbeat=30, compress=False)
    await ws.prepare(request)

    def disconnect():
        _broadcast.clients.discard(ws)
        spawn(ws.close(code=1008, message=b'Session ended'))

    with auth.watch_session(request, disconnect) as active:
        if not active:
            await ws.close(code=1008)
            return ws
        _broadcast._loop = asyncio.get_running_loop()
        _broadcast.clients.add(ws)
        log.debug(f'面板 WebSocket 已连接 ({len(_broadcast.clients)} clients)')
        try:
            await ws.send_json({'type': 'init', 'data': {}})
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        await _handle_client_msg(ws, data)
                    except json.JSONDecodeError:
                        pass
                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            _broadcast.clients.discard(ws)
            log.debug(f'面板 WebSocket 已断开 ({len(_broadcast.clients)} clients)')

    return ws


async def _handle_client_msg(ws: web.WebSocketResponse, data: dict):
    """处理客户端发来的消息"""
    pass


# ==================== SSE 降级通道 ====================


async def handle_sse(request: web.Request) -> web.StreamResponse:
    """SSE 降级端点。"""
    if not auth.validate_token(request) or not auth.is_same_origin(request):
        return web.Response(status=401, text='Unauthorized')

    resp = web.StreamResponse()
    resp.headers['Content-Type'] = 'text/event-stream'
    resp.headers['Cache-Control'] = 'no-cache'
    resp.headers['X-Accel-Buffering'] = 'no'  # 禁止 Nginx 缓冲
    await resp.prepare(request)

    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=256)
    stream_task = asyncio.current_task()
    assert stream_task is not None

    def disconnect():
        _broadcast.sse_queues.discard(queue)
        # 停止正在等待队列或网络写入的流，随后由 aiohttp 正常结束响应。
        stream_task.cancel()

    async def write(chunk):
        async with asyncio.timeout(_WS_SEND_TIMEOUT):
            await resp.write(chunk)

    with auth.watch_session(request, disconnect) as active:
        if not active:
            return resp
        _broadcast._loop = asyncio.get_running_loop()
        _broadcast.sse_queues.add(queue)
        _broadcast._sse_tasks.add(stream_task)
        log.debug(f'SSE 客户端已连接 (WS:{len(_broadcast.clients)} SSE:{len(_broadcast.sse_queues)})')
        try:
            await write(b'data: {"type":"init","data":{}}\n\n')
            while queue in _broadcast.sse_queues:
                try:
                    async with asyncio.timeout(25):
                        payload = await queue.get()
                except TimeoutError:
                    await write(b': keepalive\n\n')
                else:
                    await write(f'data: {payload}\n\n'.encode())
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.debug(f'SSE 连接异常: {e}')
        finally:
            _broadcast.sse_queues.discard(queue)
            _broadcast._sse_tasks.discard(stream_task)
            log.debug(f'SSE 客户端已断开 (WS:{len(_broadcast.clients)} SSE:{len(_broadcast.sse_queues)})')

    return resp
