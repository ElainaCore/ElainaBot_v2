"""Webhook 请求处理 — 验证 / 转发 / 交互响应"""

import asyncio
import functools
import json
import logging

from aiohttp import web

from core.base.metrics import counter
from core.base.sign import verify_and_respond, verify_event_signature
from core.base.tasks import spawn
from core.message.event import Event

log = logging.getLogger('ElainaBot.webhook')
_MAX_INFLIGHT = 256  # 每个机器人单独计算，普通消息与交互各用一组名额。
_DRAIN_TIMEOUT = 5


def request_appid(request: web.Request) -> str:
    return request.headers.get('X-Bot-Appid') or request.query.get('appid', '')


def _log_webhook_error(ctx):
    """记录 webhook 解析异常及完整调用栈，避免只看到 NoneType 摘要。"""
    error = ctx.get('error') if isinstance(ctx, dict) else None
    if isinstance(error, BaseException):
        log.error(f'Webhook error: {ctx}', exc_info=(type(error), error, error.__traceback__))
    else:
        log.error(f'Webhook error: {ctx}')


def _finish_interaction(event, task):
    """交互事件分发结束回调: 取出异常 + 若插件未设置 code 则用默认 code 返回。"""
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        exc = None
    if exc is not None:
        log.warning(f'[Webhook] 交互事件分发异常: {exc!r}')
    event.finish_dispatch()


class WebhookHandler:
    """处理 QQ Bot webhook 回调: 注册应答 → 事件构造 → 分发"""

    def __init__(self, bot_registry, on_event, on_error=None, *, on_event_received=None):
        self._bot_registry = bot_registry
        self._on_event = on_event
        self._on_event_received = on_event_received
        self._on_error = on_error or _log_webhook_error
        self._pending = {}
        self._retiring = set()
        self._closing = False

    def _finished(self, key, interaction, task):
        pending = self._pending[key]
        pending.discard(task)
        if not pending:
            del self._pending[key]
        if interaction is not None:
            _finish_interaction(interaction, task)
        elif not task.cancelled() and (err := task.exception()) is not None:
            self._on_error({'appid': key[0], 'source': 'Webhook', 'error': err})

    def owns_task(self, task):
        return any(task in tasks for tasks in self._pending.values())

    async def _deliver(self, event, pending):
        # eager 工厂在 create_task 返回之前执行插件；先登记才能安全地从插件触发热停机。
        pending.add(asyncio.current_task())
        await self._on_event(event)

    def activate(self, appid):
        self._retiring.discard(appid)

    async def drain(self, appid=None, *, retire=False):
        """停服或移除机器人前，先让已接收的回调使用其原有 sender 和存储完成。"""
        pending = {
            task for (aid, _), tasks in self._pending.items()
            if appid is None or aid == appid
            for task in tasks
        }
        if asyncio.current_task() in pending:
            raise RuntimeError('当前 Webhook 回调完成后才能停止其机器人')
        if appid is None:
            self._closing = True
        else:
            self._retiring.add(appid)
        try:
            if not pending:
                return
            _, remaining = await asyncio.wait(pending, timeout=_DRAIN_TIMEOUT)
            if remaining:
                log.warning('停止 %s 时有 %d 个已接收的 Webhook 回调超过宽限期，将取消', appid or '全部机器人', len(remaining))
                counter('webhook_shutdown_cancelled', len(remaining))
                for task in remaining:
                    task.cancel()
                _, unfinished = await asyncio.wait(remaining, timeout=_DRAIN_TIMEOUT)
                if unfinished:
                    raise RuntimeError(f'{len(unfinished)} 个 Webhook 回调尚未退出，保留机器人资源')
        finally:
            if not retire:
                self._retiring.discard(appid)

    async def handle(self, request: web.Request) -> web.Response:
        raw_body = await request.read()

        appid = request_appid(request)
        if not appid:
            return web.json_response({'error': 'missing appid'}, status=400)

        bot = self._bot_registry.get(appid)
        if not bot:
            return web.json_response({'error': f'unknown bot: {appid}'}, status=404)

        try:
            body = json.loads(raw_body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return web.json_response({'error': 'invalid JSON'}, status=400)

        if not isinstance(body, dict):
            return web.json_response({'error': 'JSON object required'}, status=400)

        is_challenge = body.get('op') == 13
        timestamp = request.headers.get('X-Signature-Timestamp')
        signature = request.headers.get('X-Signature-Ed25519')
        # QQ 注册回调地址时可以不带签名头，握手只返回挑战应答。
        unsigned_challenge = is_challenge and timestamp is None and signature is None
        if not unsigned_challenge and not verify_event_signature(bot.secret, timestamp, raw_body, signature):
            return web.json_response({'error': 'invalid signature'}, status=401)

        if is_challenge:
            sig_resp = verify_and_respond(body, bot.secret)
            success = bool(sig_resp)
            log.info(f'[Webhook] 地址验证{"成功" if success else "失败"} appid={appid}')
            return web.Response(text=sig_resp, content_type='application/json') if success else web.json_response({'error': 'invalid validation'}, status=400)

        # 事件构造与分发
        is_interaction = body.get('t') == 'INTERACTION_CREATE'
        key = appid, is_interaction
        if self._closing or appid in self._retiring or len(self._pending.get(key, ())) >= _MAX_INFLIGHT:
            counter('webhook_busy')
            return web.json_response({'error': 'event handlers busy'}, status=503, headers={'Retry-After': '1'})

        try:
            event = Event.from_webhook({**request.headers, 'X-Bot-Appid': appid}, body)
            observe = getattr(bot, 'observe_webhook', None)
            if observe is not None:
                event.connection_context = observe(body.get('s'))
            if self._on_event_received is not None:
                self._on_event_received(event, transport='webhook')
            if is_interaction:
                # 启动 ACK 倒计时, 分发结束后用插件设置的 code 兜底/返回
                event.start_ack_countdown()
            pending = self._pending.setdefault(key, set())
            task = spawn(self._deliver(event, pending))
            pending.add(task)  # 普通工厂在 handle 返回以后才首次执行 _deliver。
            task.add_done_callback(functools.partial(self._finished, key, event if is_interaction else None))
        except Exception as e:
            self._on_error({'appid': appid, 'source': 'Webhook', 'error': e})
            if is_interaction:
                return web.json_response({'op': 12, 'code': 0})
            return web.json_response({'error': 'event dispatch failed'}, status=500)

        # 交互事件: 等待插件设置 code (或分发结束/超时), 随 op12 ACK 返回
        if is_interaction:
            code = await event.wait_ack_code()
            return web.json_response({'op': 12, 'code': code})
        return web.json_response({})
