"""Webhook 请求处理 — 验证 / 转发 / 交互响应"""

import asyncio
import functools
import json
import logging

from aiohttp import web

from core.base.sign import verify_and_respond, verify_event_signature
from core.base.tasks import spawn
from core.message.event import Event

log = logging.getLogger('ElainaBot.webhook')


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

    async def handle(self, request: web.Request) -> web.Response:
        raw_body = await request.read()

        appid = request.headers.get('X-Bot-Appid', '') or request.query.get('appid', '')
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
                task = spawn(self._on_event(event))
                task.add_done_callback(functools.partial(_finish_interaction, event))
            else:
                spawn(self._on_event(event))
        except Exception as e:
            self._on_error({'appid': appid, 'source': 'Webhook', 'error': e})
            if is_interaction:
                return web.json_response({'op': 12, 'code': 0})
            return web.json_response({})

        # 交互事件: 等待插件设置 code (或分发结束/超时), 随 op12 ACK 返回
        if is_interaction:
            code = await event.wait_ack_code()
            return web.json_response({'op': 12, 'code': code})
        return web.json_response({})
