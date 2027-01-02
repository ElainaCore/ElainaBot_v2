"""消息发送日志与失败处理 Mixin"""

import contextlib
import contextvars
import inspect
import json

from core.base.config import cfg
from core.base.logger import FRAMEWORK, report_error_raw
from core.message._http import MSG_TYPE_MEDIA, _send_log_context, log
from core.message._status import should_skip_error_template
from core.message.keyboard import keyboard_log_labels
from core.message.media_preview import cached_preview, preview_from_media, preview_label
from core.message.response import extract_message_id, extract_reference_id
from core.message.template import tpl
from core.module.hook import get_hook_manager as _get_hooks
from core.network.api_errors import clean_for_log, qq_error_code

# 同一次插件补救共享失败状态，避免递归触发 send_failed。
_failure_ctx = contextvars.ContextVar('_failure_ctx', default=None)


class ReplyLogCallback:
    """插件回复日志，分发时绑定本次处理的插件和日志服务。"""

    __slots__ = ('plugin_name', 'service')

    def __init__(self, plugin_name, service):
        self.plugin_name = plugin_name
        self.service = service

    def __call__(self, text, uid, gid, raw_message='', message_id='', context=None, reference_id=''):
        if not self.service:
            return
        store_raw = cfg.get('settings', 'logging.record_raw_message', True)
        self.service.add_sync(
            'message',
            {
                'message_id': message_id,
                'reference_id': reference_id,
                'user_id': uid,
                'group_id': gid,
                'content': text,
                'plugin_name': self.plugin_name,
                'raw_message': raw_message if store_raw else '',
                'direction': 'send',
                'context': context if context is not None and store_raw else '',
            },
        )


def _write_reply_log(callback, args, reference_id):
    """调用前识别旧版六参数回调，写入失败时不能重复执行。"""
    if isinstance(callback, ReplyLogCallback):
        return callback(*args, reference_id=reference_id)
    try:
        signature = inspect.signature(callback)
    except (TypeError, ValueError):
        # 无法检查签名的可调用对象按现行接口调用。
        signature = None
    if signature is not None:
        try:
            signature.bind(*args, reference_id=reference_id)
        except TypeError:
            signature.bind(*args)
            return callback(*args)
    return callback(*args, reference_id=reference_id)


class _SenderLogMixin:
    """发送日志记录 / 错误上报 / 失败补救 (由 MessageSender 继承)"""

    __slots__ = ()

    def _store_raw(self):
        """record_raw_message 关闭时不记录原始响应, 大幅减少日志体积"""
        return cfg.get('settings', 'logging.record_raw_message', True)

    def _report_send_error(self, content, data=None, payload=None):
        """本地媒体处理失败时保留原始上传错误，便于排查回退失败原因。"""
        report_error_raw(
            FRAMEWORK, '消息发送', content=content,
            tb=json.dumps(clean_for_log(data), ensure_ascii=False, default=str) if data else '',
            context=clean_for_log(payload) if payload else '', appid=self._appid,
        )

    def _log_push(self, endpoint, payload, content, resp_data=None):
        """主动推送成功后的日志记录"""
        parts = endpoint.strip('/').split('/')
        group_id = user_id = ''
        if len(parts) >= 3:
            if parts[1] == 'groups':
                group_id = parts[2]
            elif parts[1] == 'users':
                user_id = parts[2]
        text = self._extract_log_text(payload, content)
        raw_msg = json.dumps(payload, ensure_ascii=False, default=str) if self._store_raw() else ''
        msg_id = extract_message_id(resp_data)
        ref_id = extract_reference_id(resp_data)
        self._emit_log(
            text,
            user_id,
            group_id,
            raw_msg,
            'proactive',
            message_id=msg_id,
            reference_id=ref_id,
            context=resp_data if resp_data is not None and self._store_raw() else '',
        )

    def _extract_log_text(self, payload, content, media_label=''):
        """从 payload 提取日志显示文本"""
        md = payload.get('markdown')
        text = (
            (md.get('content', '') if md else None)
            or content
            or payload.get('content', '')
            or payload.get('content_raw', '')
            or ''
        )
        if payload.get('msg_type') == MSG_TYPE_MEDIA:
            media = payload.get('media')
            if not media_label and isinstance(media, dict):
                kind, url = cached_preview(self._appid, media.get('file_info')) or preview_from_media(media)
                if kind:
                    media_label = preview_label(kind, url)
            label = media_label or '[media]'
            text = f'{label} {text}'.rstrip() if text else label
        if labels := keyboard_log_labels(payload.get('keyboard')):
            text += '\n[keyboard] ' + labels
        return text

    def _emit_log(
        self,
        text,
        user_id,
        group_id,
        raw_msg,
        log_type='proactive',
        plugin_name='',
        message_id='',
        reference_id='',
        context=None,
    ):
        """推送到 Web 面板 + 持久化到数据库"""
        if self._web_log_cb:
            with contextlib.suppress(Exception):
                self._web_log_cb(
                    'message',
                    {
                        'appid': self._appid,
                        'bot_name': self._bot_name or self._appid,
                        'bot_qq': self._bot_qq or '',
                        'user_id': user_id,
                        'group_id': group_id,
                        'content': text,
                        'is_bot': True,
                        'direction': 'send',
                        'message_id': message_id,
                        'reference_id': reference_id,
                        'raw_message': raw_msg,
                        'plugin_name': plugin_name or log_type,
                    },
                )
        if self._log_service:
            with contextlib.suppress(Exception):
                self._log_service.add_sync(
                    'message',
                    {
                        'message_id': message_id,
                        'reference_id': reference_id,
                        'user_id': user_id,
                        'group_id': group_id,
                        'content': text,
                        'raw_message': raw_msg,
                        'direction': 'send',
                        'plugin_name': plugin_name or log_type,
                        'context': context if context is not None else '',
                    },
                )

    async def _send_with_error_handling(self, endpoint, payload, event, content=None, *, media_label=''):
        # before_send hook (管道模式, 可修改/拦截)
        hooks = _get_hooks()
        if hooks.has('before_send'):
            hook_data = {
                'endpoint': endpoint,
                'payload': payload,
                'event': event,
                'content': content,
                'appid': self._appid,
            }
            hook_data = await hooks.pipeline('before_send', hook_data)
            if hook_data is None:
                return False, None
            payload = hook_data.get('payload', payload)
            content = hook_data.get('content', content)

        source = getattr(event, 'raw', None) or getattr(event, 'content', '')
        with _send_log_context('消息发送', payload, source):
            success, data = await self.post_json(endpoint, payload)
        if not success:
            await self._handle_send_failure(endpoint, data, event)
            return False, data

        self._log_sent(payload, event, content, media_label, data)

        # after_send hook (广播)
        if hooks.has('after_send'):
            await hooks.emit(
                'after_send',
                {
                    'success': True,
                    'data': data,
                    'payload': payload,
                    'event': event,
                    'appid': self._appid,
                },
            )
        return True, data

    async def _handle_send_failure(self, endpoint, data, event=None):
        """先让 send_failed 钩子补救，再判断是否发送 api_error 模板。返回插件补救是否成功。"""
        code = qq_error_code(data)
        target = (self._appid, endpoint)
        skip_template = should_skip_error_template(endpoint, code)
        ctx = _failure_ctx.get()
        if ctx is not None:
            ctx['failed'] = True
            # 补救时才发现禁言等限制，也应停止向原会话发送模板。
            if skip_template and ctx['target'] == target:
                ctx['skip_template'] = True
            return False
        message = data.get('message', '') if isinstance(data, dict) else str(data)
        ctx = {'failed': False, 'target': target, 'skip_template': skip_template}
        token = _failure_ctx.set(ctx)
        try:
            hooks = _get_hooks()
            if hooks.has('send_failed'):
                handled = await hooks.pipeline('send_failed', {
                    'endpoint': endpoint, 'data': data, 'event': event,
                    'appid': self._appid, 'code': code, 'message': message,
                }) is None
                if handled and not ctx['failed']:
                    return True  # 插件已处理且补救成功, 不发模板
            if ctx['skip_template'] or not cfg.get_bot_setting(self._appid, 'message.send_error_response', True):
                return False
            if tpl.get_raw('api_error', self._appid) is None:
                return False
            content, buttons = tpl.render_error(
                error_code=code, error_message=message, appid=self._appid,
                user_id=getattr(event, 'user_id', '') or '',
                group_id=getattr(event, 'group_id', '') or '',
            )
            if not content:
                return False
            payload = self._build_payload(event, content, buttons, None, None) if event is not None else self._build_core_payload(content, buttons, None, None)
            with contextlib.suppress(Exception):
                await self.post_json(endpoint, payload)
            return False  # api_error 模板只是提示, 不算补救成功
        finally:
            _failure_ctx.reset(token)

    def _log_sent(self, payload, event, content, media_label='', resp_data=None):
        """发送成功后的日志记录 (Web面板 + 持久化)"""
        reply_log_cb = getattr(event, '_reply_log_cb', None) or self._reply_log_cb
        plugin_name = getattr(event, '_reply_plugin_name', '') or self._reply_plugin_name
        text = self._extract_log_text(payload, content, media_label)
        user_id = getattr(event, 'user_id', '') or ''
        group_id = getattr(event, 'group_id', '') or ''
        raw_msg = json.dumps(payload, ensure_ascii=False, default=str) if self._store_raw() else ''
        msg_id = extract_message_id(resp_data)
        ref_id = extract_reference_id(resp_data)
        if reply_log_cb:
            args = (text, user_id, group_id, raw_msg, msg_id, resp_data if resp_data is not None else '')
            try:
                _write_reply_log(reply_log_cb, args, ref_id)
            except Exception:
                log.exception(f'[{self._appid}] 回复日志写入失败 plugin={plugin_name} message_id={msg_id}')
        # 无论是否有 reply_log_cb, 都推送到 Web 面板实时日志
        if reply_log_cb and self._web_log_cb:
            with contextlib.suppress(Exception):
                self._web_log_cb(
                    'message',
                    {
                        'appid': self._appid,
                        'bot_name': self._bot_name or self._appid,
                        'bot_qq': self._bot_qq or '',
                        'user_id': user_id,
                        'group_id': group_id,
                        'content': text,
                        'is_bot': True,
                        'direction': 'send',
                        'message_id': msg_id,
                        'reference_id': ref_id,
                        'raw_message': raw_msg,
                        'plugin_name': plugin_name or 'framework',
                    },
                )
        elif not reply_log_cb:
            self._emit_log(
                text,
                user_id,
                group_id,
                raw_msg,
                'template',
                plugin_name or 'framework',
                message_id=msg_id,
                reference_id=ref_id,
                context=resp_data if resp_data is not None and self._store_raw() else '',
            )
