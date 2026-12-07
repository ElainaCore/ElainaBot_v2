"""事件分发 (性能热路径) — PluginManager 的 Mixin"""

from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from core.base.config import cfg
from core.base.logger import FRAMEWORK, PLUGIN, get_logger, report_error
from core.base.tasks import spawn
from core.message.event import INTERACTION_CREATE
from core.plugin.bot_scope import bot_is_visible, plugin_bot_scope
from core.plugin.context import _make_reply_log_cb

if TYPE_CHECKING:
    from core.message.event import Event

log = get_logger(FRAMEWORK, '插件管理')

_non_at_debug_ts: dict[str, float] = {}  # {appid: last_log_time}
_BLACKLIST_REPLY_COOLDOWN = 60

# ==================== 场景位掩码 ====================

_S_GROUP: int = 1
_S_DIRECT: int = 2
_S_CHANNEL: int = 4

_FULL_CHECK_TYPES: frozenset[str] = frozenset(
    {
        'GROUP_AT_MESSAGE_CREATE',
        'GROUP_MESSAGE_CREATE',
        'C2C_MESSAGE_CREATE',
        'AT_MESSAGE_CREATE',
        'DIRECT_MESSAGE_CREATE',
        'MESSAGE_CREATE',
    }
)


def _scene_mask(h: dict[str, Any]) -> int:
    return (_S_GROUP if h['group_only'] else 0) | (_S_DIRECT if h['direct_only'] else 0) | (_S_CHANNEL if h['channel_only'] else 0)


def _event_scene(event: Event) -> int:
    return (_S_GROUP if event.is_group else 0) | (_S_DIRECT if event.is_direct else 0) | (_S_CHANNEL if event.is_channel else 0)


def _strip_leading_bot_name_at(content, bot_name):
    """全量消息中移除所有 @机器人名 文本, 仅用于 handler 匹配。"""
    if not content or not bot_name:
        return content
    name = str(bot_name).strip()
    prefix = f'@{name}'
    if not name or prefix not in content:
        return content
    return content.replace(prefix, '').strip()


# ==================== Mixin ====================


class _DispatchMixin:
    """高性能事件分发"""

    _cached_app: Any = None

    # 宿主类 (PluginManager) 提供的属性/方法声明
    _appid: str
    _all_handlers: list[dict[str, Any]]
    _all_interceptors: list[dict[str, Any]]
    _check_blacklist: Callable[[Event], tuple[str, str] | None]
    _blacklist_reply_until: OrderedDict[tuple[str, str, str], float]
    _is_owner: Callable[[Event], bool]

    # ---------- 索引构建 (由 _rebuild_handler_list 调用) ----------

    def _build_dispatch_index(self) -> None:
        """按 event_type 预分组 handler, 计算场景掩码, 构建合并列表"""
        by_et: dict[str, list[dict[str, Any]]] = {}
        any_et: list[dict[str, Any]] = []
        for h in self._all_handlers:
            h['_smask'] = _scene_mask(h)
            if h['event_types']:
                for et in h['event_types']:
                    by_et.setdefault(et, []).append(h)
            else:
                any_et.append(h)
        self._handlers_any_et = any_et
        self._et_merged = {
            et: list(_merge_by_priority(any_et, specific))
            for et, specific in by_et.items()
        }

    def _handlers_for(self, et: str, *, explicit_only: bool = False) -> list[dict[str, Any]]:
        """返回该事件类型的 handler 列表 (预合并, O(1) 查找)"""
        handlers = self._et_merged.get(et, self._handlers_any_et)
        if explicit_only:
            return [h for h in handlers if et in (h['event_types'] or ())]
        return handlers

    # ---------- 分发 ----------

    def _reserve_blacklist_reply(self, appid: str, kind: str, target_id: str) -> bool:
        now = time.monotonic()
        cooldowns = self._blacklist_reply_until
        # 冷却时长固定，按到期顺序清理。
        while cooldowns and next(iter(cooldowns.values())) <= now:
            cooldowns.popitem(last=False)
        key = (appid, kind, target_id)
        if key in cooldowns:
            return False
        cooldowns[key] = now + _BLACKLIST_REPLY_COOLDOWN
        return True

    async def dispatch(self, event: Event, sender: Any, *, explicit_only: bool = False) -> bool:
        """分发事件；explicit_only 或机器人回调设置可要求处理器显式声明 event_types。"""
        content: str = event.content or ''
        user_id: str = event.user_id or ''
        appid: str = event.appid or self._appid
        event.appid = appid
        et: str = event.event_type
        event._sender = sender
        is_interaction = et == INTERACTION_CREATE

        # 按机器人配置决定按钮回调是否仅交给显式订阅者，默认沿用通配分发。
        if is_interaction and cfg.get_bot_setting(appid, 'message.interaction_explicit_only', False):
            explicit_only = True

        # 生命周期等通知沿用订阅路径，用户主动触发的按钮与消息共用权限检查。
        if not is_interaction and et not in _FULL_CHECK_TYPES:
            handlers = self._handlers_for(et, explicit_only=explicit_only)
            if not handlers:
                event.finish_dispatch()
                return False
            scene: int = _event_scene(event)
            matched: list[tuple[dict[str, Any], re.Match[str]]] = []
            for h in handlers:
                ab = h['_allowed_bots']
                if ab is not None and appid not in ab:
                    continue
                if h['_smask'] & ~scene:
                    continue
                m: re.Match[str] | None = h['compiled'].search(content)
                if not m:
                    continue
                matched.append((h, m))
                if h.get('block', False):  # 默认放行, block=True 时拦截后续
                    break
            if not matched:
                event.finish_dispatch()
                return False
            spawn(self._run_chain(matched, event, user_id, et, content))
            return True

        _get = cfg.get_bot_setting
        is_group_msg: bool = et == 'GROUP_MESSAGE_CREATE'
        is_at_self: bool = getattr(event, 'is_at_self', False)
        is_non_at: bool = is_group_msg and not is_at_self

        suppress_reply: bool = is_non_at or (is_group_msg and is_at_self and _get(appid, 'non_at_message.quiet_at_self', False))
        if not suppress_reply and getattr(event, 'is_bot', False) and _get(appid, 'message.suppress_bot_system_reply', False):
            suppress_reply = True

        # 仅@其他机器人/用户的全量消息标记待跳过, ignore_at_check=True 的 handler 仍可匹配
        skip_at_other = (
            is_group_msg
            and not is_at_self
            and (
                (getattr(event, 'is_at_other_bot', False) and _get(appid, 'non_at_message.ignore_at_other_bot', False))
                or (getattr(event, 'is_at_other_user', False) and _get(appid, 'non_at_message.ignore_at_other_user', False))
            )
        )

        # 黑名单 (始终拦截，启用回复时按用户或群冷却)
        bl: tuple[str, str] | None = self._check_blacklist(event)
        if bl:
            if is_interaction:
                event.finish_dispatch()
            elif not suppress_reply and _get(appid, 'blacklist.reply', True):
                kind, reason = bl
                target_id = user_id if kind == 'user' else event.group_id
                if self._reserve_blacklist_reply(appid, kind, str(target_id)):
                    tpl: str = 'blacklist' if kind == 'user' else 'group_blacklist'
                    tvars: dict[str, str] = {'user_id': user_id, 'reason': reason}
                    spawn(event.reply(template_name=tpl, template_vars=tvars))
            return True

        # 维护模式
        if _get(appid, 'maintenance.enabled', False) and not self._is_owner(event):
            if is_interaction:
                event.finish_dispatch()
            elif not suppress_reply and _get(appid, 'maintenance.reply', True):
                spawn(event.reply(template_name='maintenance'))
            return True

        if is_interaction:
            # 按钮数据按原文匹配一次，保留订阅、优先级和 block 规则。
            handled = self._match_handlers(
                self._handlers_for(et, explicit_only=explicit_only), content, event, appid,
                is_non_at=False, non_at_ok=False, scene=_event_scene(event),
                user_id=user_id, et=et, content=content,
            )
            if not handled:
                event.finish_dispatch()
            return handled

        # 非AT群消息权限
        non_at_ok: bool = False
        if is_non_at:
            if _get(appid, 'non_at_message.enabled', False):
                non_at_ok = True
            else:
                gid: str = event.group_id or ''
                wl: list[str] = _get(appid, 'non_at_message.group_whitelist', []) or []
                non_at_ok = bool(gid and gid in wl)
                if not non_at_ok and time.time() - _non_at_debug_ts.get(appid, 0) >= 60:
                    _non_at_debug_ts[appid] = time.time()
                    log.debug(f'[{appid}] 收到全量群消息但 non_at_message 未启用 (group={gid})')

        # 拦截器
        for ic in self._all_interceptors:
            allowed = ic.get('_allowed_bots')
            if allowed is not None and appid not in allowed:
                continue
            try:
                with plugin_bot_scope(self, ic.get('_plugin', ''), ic.get('_file', '')):
                    r = await ic['func'](event) if ic['is_coro'] else await asyncio.to_thread(ic['func'], event)
                if r is True:
                    return True
            except Exception as e:
                report_error(PLUGIN, ic.get('_plugin', '?'), e)

        # 普通处理器先完成原文和斜杠兼容匹配，均未命中才进入 fallback。
        scene = _event_scene(event)
        handlers = self._handlers_for(et, explicit_only=explicit_only)
        handler_content = content
        if is_group_msg and _get(appid, 'non_at_message.strip_bot_name_at', False):
            handler_content = _strip_leading_bot_name_at(content, getattr(sender, '_bot_name', '') or '')

        if self._match_handlers(
            handlers, handler_content, event, appid, is_non_at, non_at_ok,
            scene, user_id, et, content, skip_at_other, fallback_stage=False,
        ):
            return True
        alt = handler_content[1:] if handler_content[:1] == '/' else '/' + handler_content
        if self._match_handlers(
            handlers, alt, event, appid, is_non_at, non_at_ok,
            scene, user_id, et, content, skip_at_other, fallback_stage=False,
        ):
            return True

        if self._match_handlers(
            handlers, handler_content, event, appid, is_non_at, non_at_ok,
            scene, user_id, et, content, skip_at_other, fallback_stage=True,
        ):
            return True

        # 无匹配 → 默认回复
        should_default: bool = not suppress_reply and (et in ('GROUP_AT_MESSAGE_CREATE', 'C2C_MESSAGE_CREATE') or (is_group_msg and is_at_self))
        if should_default and _get(appid, 'message.send_default_response', True):
            excluded: list[str] = _get(appid, 'message.default_response_excluded_regex', []) or []
            if not any(re.search(p, content) for p in excluded if p):
                spawn(event.reply(template_name='default', template_vars={'user_id': user_id}))
        return False

    def _match_handlers(
        self,
        handlers: list[dict[str, Any]],
        try_content: str,
        event: Event,
        appid: str,
        is_non_at: bool,
        non_at_ok: bool,
        scene: int,
        user_id: str,
        et: str,
        content: str,
        skip_at_other: bool = False,
        fallback_stage: bool | None = None,
    ) -> bool:
        """内循环: 收集命中的 handler, 遇到 block=True 即停止, 随后顺序执行"""
        matched: list[tuple[dict[str, Any], re.Match[str]]] = []
        for h in handlers:
            # 先过滤机器人，避免动态 fallback 读取其他机器人的事件。
            ab = h['_allowed_bots']
            if ab is not None and appid not in ab:
                continue
            if fallback_stage is not None and _fallback_enabled(self, h, event) != fallback_stage:
                continue
            # 仅@其他机器人/用户的消息: 没有 ignore_at_check 的 handler 跳过
            if skip_at_other and not h.get('ignore_at_check', False):
                continue
            # 非AT群消息过滤
            if is_non_at and not h.get('ignore_at_check', False) and not non_at_ok:
                continue
            # 场景先过滤，避免为不适用的插件执行正则。
            if h['_smask'] & ~scene:
                continue
            m: re.Match[str] | None = h['compiled'].search(try_content)
            if not m:
                continue
            # 权限
            if h['owner_only'] and not self._is_owner(event):
                self._fire_chain(matched, event, user_id, et, content)
                if et == INTERACTION_CREATE:
                    if not matched:
                        event.finish_dispatch()
                elif not is_non_at:
                    spawn(
                        event.reply(
                            template_name='owner_only',
                            template_vars={'user_id': user_id},
                        )
                    )
                return True
            matched.append((h, m))
            if h.get('block', False):  # 默认放行, block=True 时拦截后续
                break
        if not matched:
            return False
        self._fire_chain(matched, event, user_id, et, content)
        return True

    def _fire_chain(
        self,
        matched: list[tuple[dict[str, Any], re.Match[str]]],
        event: Event,
        user_id: str,
        et: str,
        content: str,
    ) -> None:
        """调度命中的 handler 链顺序执行 (空则跳过)"""
        if matched:
            spawn(self._run_chain(matched, event, user_id, et, content))

    async def _run_chain(
        self,
        matched: list[tuple[dict[str, Any], re.Match[str]]],
        event: Event,
        user_id: str,
        et: str,
        content: str,
    ) -> None:
        """顺序执行 handler 链: 逐个绑定日志上下文, 结束后清理 event 引用"""
        try:
            for h, match in matched:
                plugin_name: str = h['name'] or h.get('_plugin', '')
                log_service = self._get_log_service(event)
                event._reply_log_cb = _make_reply_log_cb(plugin_name, log_service)
                event._reply_plugin_name = plugin_name or ''
                await self._exec_handler(h, event, match, plugin_name, user_id, et, content)
        finally:
            event.raw = event._reply_log_cb = None

    async def _exec_handler(
        self,
        h: dict[str, Any],
        event: Event,
        match: re.Match[str],
        plugin_name: str,
        user_id: str,
        et: str,
        content: str,
    ) -> None:
        timeout_ctx = None
        ctx: dict[str, str] = {
            'handler': h['name'],
            'user_id': user_id,
            'group_id': event.group_id or '',
            'event_type': et,
            'content': content[:200],
        }
        try:
            fn = h['func']
            timeout_ctx = asyncio.timeout(300)
            with plugin_bot_scope(self, h.get('_plugin', ''), h.get('_file', '')):
                # 排队期间可能已重新绑定机器人。
                if not bot_is_visible(event.appid):
                    return
                async with timeout_ctx:
                    await fn(event, match) if h['is_coro'] else await asyncio.to_thread(fn, event, match)
        except TimeoutError as e:
            # 区分处理器整体超时与 handler 内部抛出的 TimeoutError (如渲染/网络超时)
            err = f'处理器 [{h["name"]}] 超时(300s)' if timeout_ctx is not None and timeout_ctx.expired() else e
            report_error(PLUGIN, plugin_name or '?', err, context=ctx)
        except Exception as e:
            report_error(PLUGIN, plugin_name or '?', e, context=ctx)
        finally:
            event.raw = event._reply_log_cb = None

    # ---------- 日志服务 ----------

    def _get_log_service(self, event: Event) -> Any:
        app = _DispatchMixin._cached_app
        if app is None:
            try:
                from core.application import get_app

                app = get_app()
            except Exception:
                return None
            if app is None:
                return None
            _DispatchMixin._cached_app = app
        bot = app.get_bot(event.appid)
        return bot.log_service if bot else None


def _fallback_enabled(manager, h: dict[str, Any], event: Event) -> bool:
    """Resolve a static fallback flag or a per-event configuration predicate."""
    value = h.get('fallback', False)
    if not callable(value):
        return bool(value)
    try:
        with plugin_bot_scope(manager, h.get('_plugin', ''), h.get('_file', '')):
            return bool(value(event))
    except Exception as error:
        report_error(PLUGIN, h.get('_plugin', '?'), error)
        return True


def _merge_by_priority(
    a: list[dict[str, Any]],
    b: list[dict[str, Any]],
) -> Iterator[dict[str, Any]]:
    """归并两个按 priority 降序的列表, 生成器, 零分配"""
    ia: int = 0
    ib: int = 0
    la: int = len(a)
    lb: int = len(b)
    while ia < la and ib < lb:
        if a[ia]['priority'] >= b[ib]['priority']:
            yield a[ia]
            ia += 1
        else:
            yield b[ib]
            ib += 1
    while ia < la:
        yield a[ia]
        ia += 1
    while ib < lb:
        yield b[ib]
        ib += 1
