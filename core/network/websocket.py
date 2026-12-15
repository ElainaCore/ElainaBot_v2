#!/usr/bin/env python
"""WebSocket 客户端 — 异步, 每个机器人独立 WS 连接接收事件"""

import asyncio
import inspect
import json
import platform as _platform
import ssl as _ssl_mod
from collections import deque
from urllib.parse import urlsplit
from uuid import uuid4

import websockets

from core.base.logger import SERVICE, get_logger
from core.base.metrics import counter
from core.base.tasks import spawn
from core.message.event import Event
from core.module.connection_status import ConnectionCapabilities, ConnectionStatusManager
from core.network._ws_overflow import WSOverflow
from core.network.api_errors import read_qq_json

log = get_logger(SERVICE, 'WebSocket')

_OP_DISPATCH = 0
_OP_HEARTBEAT = 1
_OP_IDENTIFY = 2
_OP_RESUME = 6
_OP_RECONNECT = 7
_OP_INVALID_SESSION = 9
_OP_HELLO = 10
_OP_HEARTBEAT_ACK = 11

# 事件并发上限, 避免高频事件下 create_task 堆积致 OOM
_MAX_INFLIGHT_EVENTS = 256
_DRAIN_TIMEOUT = 5

# WS 握手 UA 末段 {名称}/{版本} 即 QQ 前端展示的客户端 (缺省 UA 显示「未知 ws 连接」)
_UA_PLUGIN_TAG = 'QQBotPlugin/1.7.2'
_CLIENT_VERSION = '9.9.9'
_UA_RUNTIME = f'Python/{_platform.python_version()}; {_platform.system().lower()}'

# intents 位掩码 (订阅的事件类型)
# 频道相关 intents 默认关闭，通过 bot.yaml websocket.subscribe_channel_events 开启。
# 公域机器人可订阅的频道事件: GUILD_MEMBERS(1)、GUILD_MESSAGE_REACTIONS(10)、
#       AUDIO_ACTION(29)、PUBLIC_GUILD_MESSAGES(30)。
# GUILD_MESSAGES(9) 与 FORUMS_EVENT(28) 仅私域机器人可申请，不能随开关发送，
# 否则网关会在 IDENTIFY 后返回 INVALID_SESSION。
# 其余当前使用的 intents 按群聊/单聊及交互事件处理。
_BASE_INTENTS = (1 << 0) | (1 << 12) | (1 << 24) | (1 << 25) | (1 << 26) | (1 << 27)
_CHANNEL_INTENTS = (1 << 1) | (1 << 10) | (1 << 29) | (1 << 30)


def build_user_agent(client_name=''):
    """构建 WS 握手 User-Agent, QQ 前端据末段 {名称}/{版本} 显示连接客户端。"""
    name = str(client_name).strip() or 'ElainaBot'
    return f'{_UA_PLUGIN_TAG} ({_UA_RUNTIME}; {name}/{_CLIENT_VERSION})'


def websocket_options(config):
    identify = config.get('identify') or {}
    return {
        'custom_url': (config.get('custom_url') or '').strip(),
        'reconnect_interval': config.get('reconnect_interval', 5),
        'max_reconnects': config.get('max_reconnects', -1),
        'client_name': str(identify.get('name') or '').strip() or 'ElainaBot',
        'subscribe_channel_events': bool(config.get('subscribe_channel_events', False)),
    }


class WSClient:
    """单个机器人的 WebSocket 客户端"""

    def __init__(
        self,
        appid,
        token_manager,
        on_event,
        *,
        ack_interaction,
        on_event_received=None,
        connection_status=None,
        bot_generation=None,
        reconnect_interval=5,
        max_reconnects=-1,
        custom_url='',
        client_name='ElainaBot',
        subscribe_channel_events=False,
    ):
        self._appid = str(appid)
        self.connection_status = connection_status if connection_status is not None else ConnectionStatusManager()
        self._status = self.connection_status._register(self._appid, 'websocket', bot_generation=bot_generation)
        self._login_kind = None
        self._auth_mode = None
        self._ready_seen = False
        self._resumed_seen = False
        self._receive_index = 0
        self._resume_pending = False
        self._resume_from_sequence = None
        self._resume_provable = False
        self._resume_max_sequence = None
        self._connect_task = None
        self._stop_generation = 0
        self._tm = token_manager
        self._on_event = on_event
        self._on_event_received = on_event_received
        self._ack_interaction = ack_interaction
        self._reconnect_interval = reconnect_interval
        self._max_reconnects = max_reconnects
        self._custom_url = custom_url.strip() if custom_url else ''
        self._client_name = str(client_name).strip() or 'ElainaBot'
        self._subscribe_channel_events = bool(subscribe_channel_events)
        self._intents = _BASE_INTENTS | (_CHANNEL_INTENTS if self._subscribe_channel_events else 0)

        self._ws = None
        self._session_id = None
        self._seq = None
        self._heartbeat_interval = 45
        self._heartbeat_task = None
        self._receive_task = None
        self._closed = False
        self._quiescing = False
        self._reconnect_count = 0
        self._gateway_url = None
        # 固定 worker 消化事件，避免每条事件创建一个等待信号量的 Task。
        # 每条普通事件占用一个名额，贯穿排队、等待群屏障及实际插件执行。
        capacity = 4 * _MAX_INFLIGHT_EVENTS
        self._event_slots = asyncio.BoundedSemaphore(capacity)
        self._event_queue = asyncio.Queue(maxsize=capacity)
        self._event_workers = []
        self._closing_tasks = set()
        self._overflow = None
        self._overflow_task = None
        self._running_events = {}  # 事件任务 → 等待其完成的 worker
        self._deferred_events = {}
        self._deferred_tasks = set()
        self._interaction_tasks = {}
        self._ready_acks = set()
        self._ack_senders = asyncio.Semaphore(_MAX_INFLIGHT_EVENTS)
        self._interaction_overflow = None
        self._interaction_overflow_task = None
        self._event_sem = asyncio.BoundedSemaphore(_MAX_INFLIGHT_EVENTS)

    def uses_options(self, options):
        """比较连接的实际参数，配置缓存可能已被面板原地修改。"""
        return not (self._closed or self._quiescing) and all(getattr(self, f'_{key}') == value for key, value in options.items())

    def connect(self):
        """返回连接协程；close 使此前创建但尚未执行的连接请求失效。"""
        return self._connect(self._stop_generation)

    async def _connect(self, stop_generation):
        if stop_generation != self._stop_generation:
            return
        if self._connect_task is not None:
            raise RuntimeError('WebSocket client is already connecting')
        if any(not task.done() for task in self._closing_tasks):
            raise RuntimeError('上一连接仍有事件回调尚未退出')
        if not self._status.reactivate():
            return
        self._quiescing = False
        if self._session_id is None:
            self._status.update_context(session_id=None, session_generation=None, resume_attempt_id=None)
        self._closed = False
        self._ensure_event_workers()
        # close 只取消客户端拥有的连接循环，不取消 await connect() 的调用者。
        connecting = self._connect_task = asyncio.create_task(self._run_connection())
        try:
            await connecting
        except asyncio.CancelledError:
            # 主动关闭允许调用者正常继续；调用者自身的取消仍须向外传播。
            if stop_generation == self._stop_generation:
                # 连接循环尚未开始就被取消时，其 finally 不会运行。
                if self._connect_task is connecting:
                    await self.close(reason='connect_cancelled')
                raise
            if asyncio.current_task().cancelling():
                raise

    async def _run_connection(self):
        try:
            # 先让创建方登记任务，兼容 eager 工厂在 create_task 内立即执行协程。
            await asyncio.sleep(0)
            while not self._closed and not self._quiescing:
                opened, failed = False, False
                reason = 'socket_eof'
                self._status.update_context(connection_generation=uuid4().hex, resume_attempt_id=None)
                self._status.publish('connecting', reason='connect_attempt')
                try:
                    url = await self._get_gateway_url()
                    parsed = urlsplit(url)
                    official = (
                        not self._custom_url
                        and self._tm.api_base in {'https://api.bot.qq.com', 'https://api.sgroup.qq.com'}
                        and parsed.scheme == 'wss'
                        and parsed.hostname in {'api.bot.qq.com', 'api.sgroup.qq.com'}
                        and parsed.port in (None, 443)
                        and parsed.username is None
                    )
                    self._status.capabilities = ConnectionCapabilities(True, official, official, 'qq_official_ws' if official else 'unverified_gateway')
                    log.info(f'[{self._appid}] 正在连接 WebSocket: {url}')
                    _ssl = _ssl_mod.create_default_context() if url.startswith('wss://') else None
                    ua = build_user_agent(self._client_name)
                    # 新实现和 10.4 起的旧实现都有专用 UA 参数，更早版本使用 extra_headers。
                    if 'user_agent_header' in inspect.signature(websockets.connect).parameters:
                        kw = {'ssl': _ssl, 'user_agent_header': ua}
                    else:
                        kw = {'ssl': _ssl, 'extra_headers': {'User-Agent': ua}}
                    async with websockets.connect(url, **kw) as ws:
                        self._ws = ws
                        opened = True
                        self._auth_mode = None
                        self._ready_seen = False
                        self._resumed_seen = False
                        self._status.publish('connected', reason='socket_open')
                        self._reconnect_count = 0
                        reason = await self._handle_connection()
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    if self._closed:
                        break
                    failed = True
                    reason = 'connection_error'
                    self._reconnect_count += 1
                    log.warning(f'[{self._appid}] 连接断开: {e}, {self._reconnect_interval}s 后重连 ({self._reconnect_count})')
                finally:
                    self._ws = None
                    if self._heartbeat_task and not self._heartbeat_task.done():
                        self._heartbeat_task.cancel()
                if self._closed or self._quiescing:
                    break
                if self._resume_pending:
                    self._status.publish('resume_failed', reason=reason)
                    self._resume_pending = False
                self._status.publish('disconnected' if opened else 'unknown', reason=reason)
                if failed and 0 < self._max_reconnects <= self._reconnect_count:
                    log.error(f'[{self._appid}] 达到最大重连次数 {self._max_reconnects}')
                    self._status.publish('stopped', reason='reconnect_exhausted')
                    break
                self._status.publish('reconnecting', reason=reason)
                if failed:
                    await asyncio.sleep(self._reconnect_interval)
        except asyncio.CancelledError:
            if not self._closed:
                await self.close(reason='connect_cancelled')
            raise
        finally:
            self._connect_task = None

    async def drain_and_close(self, *, reason='local_stop'):
        """停止接收后给已准入的事件留出宽限期，再取消尚存的回调。"""
        self._quiescing = True
        try:
            async with asyncio.timeout(_DRAIN_TIMEOUT):
                if self._ws is not None:
                    await self._ws.close()
                    if self._connect_task is not None:
                        await asyncio.shield(self._connect_task)
                for task in (self._overflow_task, self._interaction_overflow_task):
                    if task is not None:
                        await asyncio.shield(task)
                await self._event_queue.join()
                if self._interaction_tasks:
                    await asyncio.wait(tuple(self._interaction_tasks))
        except TimeoutError:
            counter('ws_drain_timeout')
            log.warning('[%s] WS 停机宽限期已到，将取消剩余回调', self._appid)
        finally:
            await self.close(reason=reason)

    async def close(self, *, reason='local_stop'):
        self._stop_generation += 1
        self._closed = True
        self._status.publish('stopped', reason=reason)
        connecting = self._connect_task
        if connecting is not None and connecting is not asyncio.current_task():
            connecting.cancel()
        self._session_id = None
        self._seq = None
        self._resume_pending = False
        if self._heartbeat_task and not self._heartbeat_task.done():
            self._heartbeat_task.cancel()
        current = asyncio.current_task()
        caller_worker = self._running_events.get(current)
        workers = [task for task in self._event_workers if task is not current and task is not caller_worker]
        self._event_workers = []
        for worker in workers:
            worker.cancel()
        deferred = tuple(self._deferred_tasks)
        for task in deferred:
            task.cancel()
        for task in (self._overflow_task, self._interaction_overflow_task):
            if task is not None:
                task.cancel()
                deferred += (task,)
        # 首次等待前取消全部任务，避免普通回调清理期间放行等待中的按钮。
        interactions = tuple(task for task in self._interaction_tasks if task is not current)
        for task in interactions:
            self._interaction_tasks[task].finish_dispatch()
            task.cancel()
        self._closing_tasks.update((*workers, *deferred, *interactions))
        outstanding = self._closing_tasks - {current, caller_worker}
        if outstanding:
            done, _ = await asyncio.wait(outstanding, timeout=_DRAIN_TIMEOUT)
            self._closing_tasks.difference_update(done)
            for task in done:
                if not task.cancelled():
                    task.exception()
        # 恢复任务可能在首次运行前就被取消，需兜底清理未执行 finally 的暂存。
        for waiting in self._deferred_events.values():
            while waiting:
                waiting.popleft()
                self._finish_event()
        self._deferred_events.clear()
        while not self._event_queue.empty():
            self._event_queue.get_nowait()
            self._finish_event()
        if self._ws:
            await self._ws.close()
        if connecting is not None and connecting is not asyncio.current_task():
            await asyncio.gather(connecting, return_exceptions=True)
            if self._connect_task is connecting:
                self._connect_task = None
        for overflow in (self._overflow, self._interaction_overflow):
            if overflow is not None:
                if overflow.pending:
                    counter('ws_overflow_cancelled', len(overflow.pending))
                await overflow.close()
        self._overflow = self._interaction_overflow = None
        self._overflow_task = self._interaction_overflow_task = None
        unfinished = sum(not task.done() for task in outstanding)
        if unfinished:
            raise RuntimeError(f'{unfinished} 个 WS 事件回调尚未退出，保留机器人资源')

    def _ensure_event_workers(self):
        if self._event_workers and (not self._event_workers[0].done() or any(not worker.done() for worker in self._event_workers)):
            return
        self._event_workers = [asyncio.create_task(self._event_worker()) for _ in range(_MAX_INFLIGHT_EVENTS)]

    def owns_dispatch_task(self, task):
        return task in self._interaction_tasks or task in self._running_events

    async def _event_worker(self):
        generation = self._stop_generation
        worker = asyncio.current_task()
        while not self._closed and generation == self._stop_generation:
            event = await self._event_queue.get()
            deferred = False
            try:
                deferred = self._defer_event(event)
                if not deferred:
                    await asyncio.create_task(self._run_event(event, worker))
            except asyncio.CancelledError:
                if worker.cancelling():
                    raise
                # 插件可取消自己的事件；后续消息仍由本 worker 消费。
            except Exception as e:
                log.error(f'[{self._appid}] 事件回调异常: {e}')
            finally:
                if not deferred:
                    self._finish_event()
                # 空闲 worker 等下一条消息时释放本次的原始载荷。
                del event

    async def _run_event(self, event, worker):
        # 独立任务隔离插件 ContextVar 与取消状态，worker 持有在途名额直至回调结束。
        task = asyncio.current_task()
        self._running_events[task] = worker
        try:
            await self._on_event(event)
        finally:
            del self._running_events[task]

    def _finish_event(self):
        self._event_queue.task_done()
        self._event_slots.release()

    async def _resume_overflow(self, overflow, *, interaction=False):
        slots = self._event_sem if interaction else self._event_slots
        delay = 1
        while overflow.pending and not self._closed:
            await slots.acquire()
            try:
                event = await overflow.take()
                self._deliver_reserved(event, interaction)
                delay = 1
                del event
            except asyncio.CancelledError:
                slots.release()
                raise
            except Exception:
                slots.release()
                counter('ws_overflow_read_errors')
                log.exception('[%s] 恢复暂存的 WS 事件失败，%d 秒后重试', self._appid, delay)
                await asyncio.sleep(delay)
                delay = min(60, delay * 2)

    def _defer_event(self, event):
        # 等待群屏障的事件不能占满固定 worker。
        barriers = tuple(task for task in event._group_lifecycle_barriers if not task.done())
        if not barriers:
            return False
        scope = event._group_lifecycle_scope
        waiting = self._deferred_events.get(scope)
        if waiting is None:
            # eager 工厂可能立即开始排空，创建任务前先保存首条事件。
            waiting = self._deferred_events[scope] = deque([event])
            task = spawn(self._resume_deferred(scope, waiting))
            self._deferred_tasks.add(task)
            task.add_done_callback(self._deferred_tasks.discard)
        else:
            waiting.append(event)
        return True

    async def _resume_deferred(self, scope, waiting):
        try:
            while waiting:
                event = waiting[0]
                for barrier in event._group_lifecycle_barriers:
                    await asyncio.shield(barrier)
                waiting.popleft()
                self._event_queue.put_nowait(event)
                self._event_queue.task_done()  # 重排仍使用原有名额
        finally:
            # 配平暂存前的队列计数；连接关闭取消时同样清理。
            for _ in waiting:
                self._finish_event()
            self._deferred_events.pop(scope, None)

    async def _handle_connection(self):
        """处理 WS 消息循环"""
        ws = self._ws
        async for message in ws:
            if self._closed or self._ws is not ws:
                return 'stale_connection'
            try:
                payload = json.loads(message)
            except json.JSONDecodeError:
                self._resume_provable = False
                self._status.publish('unknown', reason='invalid_payload')
                continue
            if not isinstance(payload, dict):
                self._resume_provable = False
                self._status.publish('unknown', reason='invalid_payload')
                continue
            self._receive_index += 1
            sequence = payload.get('s')
            self._status.update_context(receive_index=self._receive_index, sequence=sequence if type(sequence) is int else None)
            op = payload.get('op')
            if op != _OP_DISPATCH and sequence is not None:
                self._seq = sequence
            if type(op) is not int:
                self._status.publish('unknown', reason='invalid_opcode')
                continue
            if self._resume_pending and op == _OP_DISPATCH:
                if type(sequence) is not int or sequence < self._resume_max_sequence:
                    self._resume_provable = False
                else:
                    self._resume_max_sequence = sequence
            if op == _OP_HELLO:
                await self._on_hello(payload)
            elif op == _OP_DISPATCH:
                await self._on_dispatch(payload)
                # 心跳和 Resume 只确认已经完成本地准入的事件。
                if sequence is not None and not self._closed and not self._quiescing:
                    self._seq = sequence
            elif op == _OP_HEARTBEAT_ACK:
                pass
            elif op == _OP_RECONNECT:
                log.info(f'[{self._appid}] 收到重连请求')
                return 'server_reconnect'
            elif op == _OP_INVALID_SESSION:
                self._status.publish('resume_failed' if self._auth_mode == 'resume' else 'unknown', reason='invalid_session')
                self._resume_pending = False
                resumable = payload.get('d', False) and self._session_id
                if not resumable:
                    log.warning(f'[{self._appid}] 会话无效, 重新鉴权')
                    self._session_id = None
                    self._seq = None
                else:
                    log.warning(f'[{self._appid}] 会话无效但可恢复')
                self._gateway_url = None
                await asyncio.sleep(3)
                return 'invalid_session'
            else:
                self._status.publish('unknown', reason='unknown_opcode')
            del message, payload
        return 'socket_eof'

    async def _on_hello(self, payload):
        """Hello → 启动心跳 + 鉴权/恢复"""
        if self._auth_mode is not None:
            self._resume_provable = False
            self._status.publish('unknown', reason='unexpected_hello')
            return
        self._heartbeat_interval = payload.get('d', {}).get('heartbeat_interval', 45000) / 1000
        if self._heartbeat_task and not self._heartbeat_task.done():
            self._heartbeat_task.cancel()
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        if self._session_id and self._seq is not None:
            await self._send_resume()
        else:
            self._auth_mode = 'identify'
            self._status.update_context(session_id=None, session_generation=None, resume_attempt_id=None)
            self._status.publish('identifying', reason='identify')
            await self._send_identify()

    async def _on_dispatch(self, payload):
        """事件分发 → 构造 Event 并回调"""
        if self._closed or self._quiescing:
            return
        event_type = payload.get('t', '')
        if event_type == 'READY':
            if self._ready_seen:
                return
            if self._auth_mode != 'identify':
                self._resume_pending = False
                self._status.publish('unknown', reason='unexpected_ready')
                return
            data = payload.get('d')
            session_id = data.get('session_id') if isinstance(data, dict) else None
            if not isinstance(session_id, str) or not session_id:
                self._status.publish('unknown', reason='invalid_ready')
                return
            self._ready_seen = True
            self._session_id = session_id
            self._login_kind = self._status.new_session(session_id)
            self._status.publish('ready', reason='ready', login_kind=self._login_kind)
            log.info(f'[{self._appid}] WebSocket 已就绪 (session={self._session_id})')
            return
        if event_type == 'RESUMED':
            if self._resumed_seen:
                return
            self._resumed_seen = True
            if not self._resume_pending or self._auth_mode != 'resume':
                self._status.publish('unknown', reason='unexpected_resumed')
                return
            self._resume_pending = False
            sequence = payload.get('s')
            if not self._resume_provable or type(sequence) is not int or sequence < self._resume_from_sequence:
                self._status.publish('unknown', reason='unproven_resumed', login_kind='resume')
                return
            self._status.publish(
                'replay_complete',
                reason='resumed',
                continuity='resumed',
                login_kind='resume',
                resume_from_sequence=self._resume_from_sequence,
                replay_end_sequence=sequence,
                replay_end_receive_index=self._receive_index,
            )
            log.info(f'[{self._appid}] 会话已恢复')
            return
        event = Event.from_websocket(self._appid, payload)
        event.connection_context = self._status.context
        if event_type != 'INTERACTION_CREATE':
            await self._queue_event(event)
            return

        # 等待插件选择 code 的按钮已计入分发容量。只有实际 HTTP 发送积压才对 ACK 入口施加背压。
        event.start_ack_countdown()
        try:
            while len(self._ready_acks) >= 2 * _MAX_INFLIGHT_EVENTS:
                await asyncio.wait(tuple(self._ready_acks), return_when=asyncio.FIRST_COMPLETED)
            if self._closed:
                event.finish_dispatch()
                return
            self._start_interaction_task(self._ack_interaction_when_ready(event), event)
            await self._queue_event(event, interaction=True)
        except BaseException:
            event.finish_dispatch()
            raise

    async def _queue_event(self, event, *, interaction=False):
        slots = self._event_sem if interaction else self._event_slots
        overflow = self._interaction_overflow if interaction else self._overflow
        if slots.locked() or (overflow and overflow.pending):
            counter('ws_event_backpressure')
            if overflow is None:
                overflow = WSOverflow()
                if interaction:
                    self._interaction_overflow = overflow
                else:
                    self._overflow = overflow
            while slots.locked() or overflow.pending:
                if overflow.put(event, self._prepare_received):
                    task = self._interaction_overflow_task if interaction else self._overflow_task
                    if task is None or task.done():
                        task = asyncio.create_task(self._resume_overflow(overflow, interaction=interaction))
                        if interaction:
                            self._interaction_overflow_task = task
                        else:
                            self._overflow_task = task
                    await asyncio.sleep(0)
                    return
                if not overflow.pending:
                    break  # 单帧超过暂存预算，直接等待内存名额。
                # 只保留当前帧。写前缓冲或磁盘队列腾出容量时重试，维持 FIFO。
                overflow.capacity_changed.clear()
                await overflow.capacity_changed.wait()
        await slots.acquire()
        try:
            self._prepare_received(event)
            self._deliver_reserved(event, interaction)
        except BaseException:
            slots.release()
            raise

    def _deliver_reserved(self, event, interaction):
        if interaction:
            task = self._start_interaction_task(self._dispatch_with_backpressure(event), event)
            def finished(_):
                event.finish_dispatch()
                self._event_sem.release()
            task.add_done_callback(finished)
        else:
            self._ensure_event_workers()
            self._event_queue.put_nowait(event)

    def _prepare_received(self, event):
        if self._on_event_received is not None:
            self._on_event_received(event, transport='websocket', session_id=self._session_id)
        log.debug('[%s] WS事件: %s', self._appid, event)

    def _start_interaction_task(self, coro, event):
        task = spawn(coro)
        self._interaction_tasks[task] = event
        task.add_done_callback(lambda finished: self._interaction_tasks.pop(finished, None))
        return task

    async def _ack_interaction_when_ready(self, event):
        """等待插件设置 code (或分发结束/超时) 后通过 HTTP PUT /interactions 回复 (与 WH 链路一致)。"""
        code = await event.wait_ack_code()
        task = asyncio.current_task()
        self._ready_acks.add(task)
        try:
            async with self._ack_senders:
                await self._ack_interaction(event, code)
        except Exception as e:
            log.warning(f'[{self._appid}] 交互回调 ACK 异常: {e}')
        finally:
            self._ready_acks.discard(task)

    async def _dispatch_with_backpressure(self, event):
        """执行已取得名额的按钮回调，并遵守接收时登记的群事件顺序。"""
        # eager 工厂先由创建方登记分发与 ACK 任务，插件才可发起停机。
        await asyncio.sleep(0)
        for barrier in event._group_lifecycle_barriers:
            await asyncio.shield(barrier)
        if self._closed:
            return
        try:
            await self._on_event(event)
        except Exception as e:
            log.error(f'[{self._appid}] 事件回调异常: {e}')

    async def _send_op(self, op, data, label=''):
        """发送 WS 操作帧"""
        await self._ws.send(json.dumps({'op': op, 'd': data}))
        if label:
            log.info(f'[{self._appid}] {label}')

    async def _send_identify(self):
        token = await self._tm.get_token()
        payload = {
            'token': f'QQBot {token}',
            'intents': self._intents,
            'shard': [0, 1],
        }
        await self._send_op(_OP_IDENTIFY, payload, '已发送鉴权')

    async def _send_resume(self):
        token = await self._tm.get_token()
        self._auth_mode = 'resume'
        self._resume_pending = True
        self._resume_from_sequence = self._seq if type(self._seq) is int else None
        self._resume_provable = (
            self._status.capabilities.replay_boundary and self._status.context.session_generation is not None and type(self._seq) is int and self._seq >= 0
        )
        self._resume_max_sequence = self._seq if type(self._seq) is int else -1
        self._status.update_context(resume_attempt_id=uuid4().hex)
        self._status.publish(
            'resuming',
            reason='resume',
            continuity='pending' if self._resume_provable else 'unknown',
            login_kind='resume',
            resume_from_sequence=self._resume_from_sequence,
        )
        await self._send_op(
            _OP_RESUME,
            {
                'token': f'QQBot {token}',
                'session_id': self._session_id,
                'seq': self._seq,
            },
            f'已发送恢复 (seq={self._seq})',
        )

    async def _heartbeat_loop(self):
        while not self._closed:
            try:
                await asyncio.sleep(self._heartbeat_interval)
                if self._ws and not self._closed:
                    await self._ws.send(json.dumps({'op': _OP_HEARTBEAT, 'd': self._seq}))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.debug(f'[{self._appid}] 心跳发送失败, 退出心跳循环: {e}')
                break

    async def _get_gateway_url(self):
        """获取 WS 网关地址"""
        if self._gateway_url:
            return self._gateway_url

        # 优先使用自定义 WS 地址
        if self._custom_url:
            self._gateway_url = self._custom_url
            log.info(f'[{self._appid}] 使用自定义 WS 地址: {self._custom_url}')
            return self._gateway_url

        url = f'{self._tm.api_base}/gateway/bot'
        token = await self._tm.get_token()
        client = await self._tm.get_client()
        resp = await client.get(url, headers={'Authorization': f'QQBot {token}'})
        data = read_qq_json(resp, 'GET', url, self._appid, required='url')
        self._gateway_url = data.get('url', '')
        if not self._gateway_url:
            raise RuntimeError(f'获取网关失败: {data}')
        return self._gateway_url
