"""事件分发 (性能热路径) — PluginManager 的 Mixin"""

from __future__ import annotations

import asyncio
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Coroutine, Iterator
from contextvars import copy_context
from typing import TYPE_CHECKING, Any
from weakref import WeakSet

from core.base.config import cfg
from core.base.logger import FRAMEWORK, PLUGIN, get_logger, report_error
from core.base.tasks import spawn
from core.message._sender_log import ReplyLogCallback
from core.message.event import GROUP_MESSAGE_CREATE, INTERACTION_CREATE, MESSAGE_TYPES, NUDGE_SOURCE_TYPES, is_non_at_group_message
from core.message.sender import MessageSender
from core.plugin.bot_scope import bot_is_visible, plugin_bot_scope

if TYPE_CHECKING:
    from core.message.event import Event

log = get_logger(FRAMEWORK, '插件管理')

_non_at_debug_ts: dict[str, float] = {}  # {appid: last_log_time}
_BLACKLIST_REPLY_COOLDOWN = 60
_HANDLER_TIMEOUT = 300

_Handler = dict[str, Any]
_Match = tuple[_Handler, re.Match[str] | None]
_Candidate = tuple[_Handler, re.Match[str] | None, bool | None]


# ==================== 场景位掩码 ====================

_S_GROUP: int = 1
_S_DIRECT: int = 2
_S_CHANNEL: int = 4


def _scene_mask(h: dict[str, Any]) -> int:
    return (
        (_S_GROUP if h['group_only'] else 0)
        | (_S_DIRECT if h['direct_only'] else 0)
        | (_S_CHANNEL if h['channel_only'] else 0)
    )


def _event_scene(event: Event) -> int:
    return (
        (_S_GROUP if event.is_group else 0)
        | (_S_DIRECT if event.is_direct else 0)
        | (_S_CHANNEL if event.is_channel else 0)
    )


def _strip_leading_bot_name_at(content, bot_name):
    """全量消息中移除所有 @机器人名 文本, 仅用于 handler 匹配。"""
    if not content or not bot_name:
        return content
    name = str(bot_name).strip()
    prefix = f'@{name}'
    if not name or prefix not in content:
        return content
    return content.replace(prefix, '').strip()


# 只索引完整首词或有限的字面量别名，所有候选仍由原正则确认。
# 参数前必须有词边界或必选空白，后缀含 | 时回退以免漏掉另一分支。
_LITERAL_COMMAND = re.compile(
    r'(?:\(\?s\))?\^(?:[/#]\??|\(\?:#\|/\)\?)?'
    r'(?:(\w{1,64})|\(\?:((?:\w{1,64}\|){1,7}\w{1,64})\))'
    r'(?:\$|\\s\*\$|(?:\\b|\\s\+| \+)[^|]*)'
)
_FIRST_WORD = re.compile(r'/?[/#]?(\w{1,64})\b')  # 包含增减一个斜杠的重试


def _command_index(handlers):
    if len(handlers) < 8:
        return None
    common = []
    commands = {}
    for h in handlers:
        pattern = h.get('compiled')
        if (isinstance(pattern, re.Pattern) and pattern.flags in (re.UNICODE, re.UNICODE | re.DOTALL)
                and not callable(h.get('fallback')) and (match := _LITERAL_COMMAND.fullmatch(pattern.pattern))):
            words = (match[1],) if match[1] else dict.fromkeys(match[2].split('|'))
            for word in words:
                commands.setdefault(word, []).append((len(common), h))
        else:
            common.append(h)
    return (common, commands) if len(commands) >= 8 else None


def _command_candidates(index, text):
    common, commands = index
    word = _FIRST_WORD.match(text)
    matches = commands.get(word[1]) if word else None
    if not matches:
        return common
    # 在原顺序的通用规则之间插回命令，保持相同优先级、block 和兜底语义。
    if len(matches) == 1:
        offset, handler = matches[0]
        result = common.copy()
        result.insert(offset, handler)
        return result
    result = []
    start = 0
    for offset, handler in matches:
        result.extend(common[start:offset])
        result.append(handler)
        start = offset
    result.extend(common[start:])
    return result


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
    def __init__(self):
        super().__init__()
        self._detached_sync: dict[int, tuple[str, asyncio.Future]] = {}
        self._dispatch_calls: dict[str, dict[asyncio.Future, asyncio.Task | None]] = {}
        self._command_indexes: dict[int, Any] = {}
        self._explicit_handlers: dict[str, list[_Handler]] = {}
        self._group_bypass: dict[bool, list[_Handler]] = {False: [], True: []}
        self._nudge_handlers: dict[tuple[str, bool], list[_Handler]] = {}
        self._retiring_bots: set[str] = set()
        self._retired_senders: WeakSet[MessageSender] = WeakSet()

    def retire_dispatch(self, appid, sender):
        self._retiring_bots.add(appid)
        if isinstance(sender, MessageSender):
            self._retired_senders.add(sender)

    def activate_dispatch(self, appid, sender):
        self._retiring_bots.discard(appid)
        if isinstance(sender, MessageSender):
            self._retired_senders.discard(sender)

    def owns_dispatch_task(self, task):
        return any(task in calls.values() for calls in self._dispatch_calls.values())

    def _begin_dispatch(self, appid):
        calls = self._dispatch_calls.setdefault(appid, {})
        done = asyncio.get_running_loop().create_future()
        calls[done] = asyncio.current_task()
        return done

    def _end_dispatch(self, appid, done):
        calls = self._dispatch_calls[appid]
        del calls[done]
        if not calls:
            del self._dispatch_calls[appid]
        done.set_result(None)

    async def _run_dispatch_work(self, appid: str, work: Coroutine[Any, Any, Any], wait: bool) -> None:
        if wait:
            await work
            return
        # 在首次调度前取得名额，外部适配器可在 dispatch 返回后立即停用机器人。
        done = self._begin_dispatch(appid)

        async def run():
            self._dispatch_calls[appid][done] = asyncio.current_task()
            await work

        def finished(_):
            work.close()  # 首次运行前取消时也释放内部协程。
            self._end_dispatch(appid, done)

        runner = run()
        try:
            spawn(runner).add_done_callback(finished)
        except BaseException:
            runner.close()
            finished(None)
            raise

    async def _run_sync_handler(self, fn, event, *args):
        """排队中的线程可取消，已开始的线程脱离分发后仍由所属机器人跟踪。"""
        state_lock = threading.Lock()
        appid = event.appid
        started = cancelled = False

        def invoke():
            nonlocal started
            with state_lock:
                if cancelled:
                    return None
                started = True
            return fn(event, *args)

        def finished(task):
            self._detached_sync.pop(id(event), None)
            event._reply_log_cb = None
            event._reply_plugin_name = ''
            event.raw = None
            if not task.cancelled() and (exc := task.exception()) is not None:
                log.warning('[%s] 超时或取消后的同步插件退出时发生错误: %r', event.appid, exc)

        # executor Future 对应实际线程。事件循环退出时取消剩余 Task 不会让它提前完成。
        worker = asyncio.get_running_loop().run_in_executor(None, copy_context().run, invoke)
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            with state_lock:
                cancelled = True
                if not started:
                    worker.cancel()
                    raise
            self._detached_sync[id(event)] = appid, worker
            worker.add_done_callback(finished)
            raise

    async def wait_for_sync_handlers(self, appid, timeout=5):
        deadline = None if timeout is None else asyncio.get_running_loop().time() + timeout
        while True:
            # 已准入的分发在挂起后仍可生成后台处理链，也可能在取消后留下实际线程。
            workers = set(self._dispatch_calls.get(appid, ()))
            workers.update(task for owner, task in self._detached_sync.values() if owner == appid and not task.done())
            if not workers:
                return
            remaining = None if deadline is None else max(0, deadline - asyncio.get_running_loop().time())
            _, pending = await asyncio.wait(workers, timeout=remaining)
            if pending:
                raise RuntimeError(f'{appid} 仍有 {len(pending)} 项插件工作正在使用机器人资源')

    # ---------- 索引构建 (由 _rebuild_handler_list 调用) ----------

    def _build_dispatch_index(self) -> None:
        """按 event_type 预分组 handler, 计算场景掩码, 构建合并列表"""
        by_et: dict[str, list[dict[str, Any]]] = {}
        any_et: list[dict[str, Any]] = []
        nudges: dict[tuple[str, bool], list[_Handler]] = {}
        for h in self._all_handlers:
            h['_smask'] = _scene_mask(h)
            # 按来源和是否戳自己分开，戳其他成员时无需扫描默认的 self_only 处理器。
            if h.get('event_kind') == 'nudge':
                for et in h['event_types'] or NUDGE_SOURCE_TYPES:
                    nudges.setdefault((et, True), []).append(h)
                    if not h['nudge_self_only']:
                        nudges.setdefault((et, False), []).append(h)
                continue
            if h['event_types']:
                for et in h['event_types']:
                    by_et.setdefault(et, []).append(h)
            else:
                any_et.append(h)
        self._nudge_handlers = nudges
        self._explicit_handlers = by_et
        self._handlers_any_et = any_et
        self._et_merged = {
            et: list(_merge_by_priority(any_et, specific)) if any_et else specific
            for et, specific in by_et.items()
        }
        # 全量群受限时只有明确绕过 @ 检查的处理器有资格参与匹配。
        # 仍引用原处理器，机器人绑定和动态 fallback 在事件到达时判断。
        self._group_bypass = {
            explicit: [h for h in self._handlers_for(GROUP_MESSAGE_CREATE, explicit_only=explicit) if h.get('ignore_at_check')]
            for explicit in (False, True)
        }
        routes = [any_et, *self._et_merged.values(), *self._group_bypass.values()]
        if any_et:
            routes.extend(by_et.values())
        self._command_indexes = {
            id(handlers): index for handlers in routes
            if (index := _command_index(handlers)) is not None
        }

    def _handlers_for(self, et: str, *, explicit_only: bool = False) -> list[dict[str, Any]]:
        """返回该事件类型的 handler 列表 (预合并, O(1) 查找)"""
        if explicit_only:
            return self._explicit_handlers.get(et) or []
        return self._et_merged.get(et, self._handlers_any_et)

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

    async def dispatch(self, event: Event, sender: Any, *, explicit_only: bool = False, wait_handlers: bool = False) -> bool:
        """分发事件。内置传输等待整条处理链，外部调用默认仍在普通处理器调度后返回。"""
        is_interaction = event.event_type == INTERACTION_CREATE
        appid = str(event.appid or self._appid)
        if appid in self._retiring_bots or (isinstance(sender, MessageSender) and sender in self._retired_senders):
            if is_interaction:
                event.finish_dispatch()
            return False
        done = self._begin_dispatch(appid)
        event.appid = appid
        try:
            return await self._dispatch_event(event, sender, explicit_only=explicit_only, wait_handlers=wait_handlers or is_interaction)
        finally:
            self._end_dispatch(appid, done)
            if is_interaction:
                event.finish_dispatch()

    async def _dispatch_event(self, event: Event, sender: Any, *, explicit_only: bool, wait_handlers: bool = False) -> bool:
        content: str = event.content or ''
        user_id: str = event.user_id or ''
        appid: str = event.appid
        et: str = event.event_type
        event._sender = sender
        is_interaction = et == INTERACTION_CREATE

        # 按机器人配置决定按钮回调是否仅交给显式订阅者，默认沿用通配分发。
        if is_interaction and cfg.get_bot_setting(appid, 'message.interaction_explicit_only', False):
            explicit_only = True

        _get = cfg.get_bot_setting
        is_nudge = getattr(event, 'is_nudge', False)
        is_message = et in MESSAGE_TYPES
        is_notification = not is_message and not is_interaction
        is_group_msg: bool = et == GROUP_MESSAGE_CREATE
        is_non_at: bool = is_non_at_group_message(event)

        suppress_reply: bool = is_non_at or (is_group_msg and _get(appid, 'non_at_message.quiet_at_self', False))
        if not suppress_reply and getattr(event, 'is_bot', False) and _get(appid, 'message.suppress_bot_system_reply', False):
            suppress_reply = True

        # 仅@其他机器人/用户的全量消息标记待跳过, ignore_at_check=True 的 handler 仍可匹配
        skip_at_other = (
            is_non_at
            and (
                (getattr(event, 'is_at_other_bot', False) and _get(appid, 'non_at_message.ignore_at_other_bot', False))
                or (getattr(event, 'is_at_other_user', False) and _get(appid, 'non_at_message.ignore_at_other_user', False))
            )
        )

        # 黑名单 (始终拦截，启用回复时按用户或群冷却)
        bl: tuple[str, str] | None = self._check_blacklist(event)
        if bl and not is_notification:
            if is_message and not suppress_reply and _get(appid, 'blacklist.reply', True):
                kind, reason = bl
                target_id = user_id if kind == 'user' else event.group_id
                if self._reserve_blacklist_reply(appid, kind, str(target_id)):
                    tpl: str = 'blacklist' if kind == 'user' else 'group_blacklist'
                    tvars: dict[str, str] = {'user_id': user_id, 'reason': reason}
                    await self._run_dispatch_work(appid, event.reply(template_name=tpl, template_vars=tvars), wait_handlers)
            return True

        # 维护模式
        maintenance = _get(appid, 'maintenance.enabled', False) and not self._is_owner(event)
        if maintenance and not is_notification:
            if is_message and not suppress_reply and _get(appid, 'maintenance.reply', True):
                await self._run_dispatch_work(appid, event.reply(template_name='maintenance'), wait_handlers)
            return True

        if not is_message:
            # 维护与黑名单限制用户命令；明确订阅平台通知的观察器仍可处理入退群等状态。
            if is_notification and (bl or maintenance):
                explicit_only = True
            handlers = self._handlers_for(et, explicit_only=explicit_only)
            if not handlers:
                return False
            return await self._match_handlers(
                handlers, content, event, appid,
                is_non_at=False, non_at_ok=False, scene=_event_scene(event),
                user_id=user_id, et=et, content=content, wait_handlers=wait_handlers,
            )

        if is_nudge:
            nudges = self._nudge_handlers.get((et, getattr(event, 'is_nudge_self', False)))
            if not nudges and suppress_reply:
                return False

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

        ignore_at_only = skip_at_other or (is_non_at and not non_at_ok)
        if is_nudge:
            if nudges:
                matches = self._iter_nudges(nudges, event, appid, content, ignore_at_only)
                if await self._dispatch_matches(matches, event, appid, is_non_at, user_id, et, content, wait_handlers):
                    return True
        else:
            if self._all_interceptors and await self._intercept_message(event, appid):
                return True
            if ignore_at_only:
                handlers = self._group_bypass[explicit_only]
                if not handlers:
                    return False
            else:
                handlers = self._handlers_for(et, explicit_only=explicit_only)
            handler_content = content
            if is_group_msg and _get(appid, 'non_at_message.strip_bot_name_at', False):
                handler_content = _strip_leading_bot_name_at(content, getattr(sender, '_bot_name', '') or '')
            if await self._match_handlers(
                handlers, handler_content, event, appid, is_non_at, non_at_ok,
                _event_scene(event), user_id, et, content, skip_at_other, fallback_stage=False, wait_handlers=wait_handlers,
            ):
                return True

        # 无匹配 → 默认回复
        should_default: bool = (
            not suppress_reply
            and (et in ('GROUP_AT_MESSAGE_CREATE', 'C2C_MESSAGE_CREATE') or is_group_msg)
            and (not is_nudge or _get(appid, 'message.default_response_on_nudge', False))
        )
        if should_default and _get(appid, 'message.send_default_response', True):
            excluded: list[str] = _get(appid, 'message.default_response_excluded_regex', []) or []
            if not any(re.search(p, content) for p in excluded if p):
                await self._run_dispatch_work(appid, event.reply(template_name='default', template_vars={'user_id': user_id}), wait_handlers)
        return False

    async def _intercept_message(self, event: Event, appid: str) -> bool:
        for ic in self._all_interceptors:
            allowed = ic.get('_allowed_bots')
            if allowed is not None and appid not in allowed:
                continue
            try:
                with plugin_bot_scope(self, ic.get('_plugin', ''), ic.get('_file', '')):
                    if ic['is_coro']:
                        r = await ic['func'](event)
                    else:
                        async with asyncio.timeout(_HANDLER_TIMEOUT):
                            r = await self._run_sync_handler(ic['func'], event)
                if r is True:
                    return True
            except Exception as e:
                report_error(PLUGIN, ic.get('_plugin', '?'), e)
                if id(event) in self._detached_sync:
                    return True

        return False

    def _iter_nudges(
        self, handlers: list[_Handler], event: Event, appid: str, content: str, ignore_at_only: bool,
    ) -> Iterator[_Candidate]:
        """专属处理器优先于戳一戳兜底。仅旧版处理器对原文做一次正则匹配。"""
        scene = _event_scene(event)
        fallbacks: list[_Candidate] = []
        found = False
        for h in handlers:
            allowed = h['_allowed_bots']
            if allowed is not None and appid not in allowed:
                continue
            if h['_smask'] & ~scene or (ignore_at_only and not h.get('ignore_at_check', False)):
                continue
            match = None
            if h['compiled'] is not None:
                match = h['compiled'].search(content)
                if match is None:
                    continue
            fallback = h.get('fallback', False)
            if callable(fallback):
                fallback = _evaluate_fallback(self, h, event, fallback)
            if fallback:
                if not found:
                    fallbacks.append((h, match, None))
            else:
                found = True
                yield h, match, None
        if not found:
            yield from fallbacks

    def _iter_matches(
        self, handlers: list[dict[str, Any]], text: str, event: Event, appid: str,
        scene: int, ignore_at_only: bool, fallback_stage: bool | None,
    ) -> Iterator[tuple[dict[str, Any], re.Match[str], bool | None]]:
        """一次筛选。按需继续斜杠兼容和兜底匹配，block 命中后不再调用后续插件。"""
        retry = []
        fallbacks = []
        found = False
        for h in handlers:
            allowed = h['_allowed_bots']
            if allowed is not None and appid not in allowed:
                continue
            if h['_smask'] & ~scene or (ignore_at_only and not h.get('ignore_at_check', False)):
                continue
            if fallback_stage is not None:
                fallback = h.get('fallback', False)
                if callable(fallback):
                    fallback = _evaluate_fallback(self, h, event, fallback)
                if bool(fallback) != fallback_stage:
                    if not found:
                        fallbacks.append(h)
                    continue
            if match := h['compiled'].search(text):
                found = True
                yield h, match, fallback_stage
            elif not found and fallback_stage is False:
                retry.append(h)
        if found or fallback_stage is not False:
            return
        if retry:
            alt = text[1:] if text.startswith('/') else '/' + text
            for h in retry:
                if match := h['compiled'].search(alt):
                    found = True
                    yield h, match, False
        if not found:
            for h in fallbacks:
                if match := h['compiled'].search(text):
                    yield h, match, True

    async def _match_handlers(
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
        wait_handlers: bool = False,
    ) -> bool:
        """按指令索引筛选正则处理器。"""
        ignore_at_only = skip_at_other or (is_non_at and not non_at_ok)
        if self._command_indexes and (index := self._command_indexes.get(id(handlers))):
            handlers = _command_candidates(index, try_content)
        if not handlers:
            return False
        matches = self._iter_matches(handlers, try_content, event, appid, scene, ignore_at_only, fallback_stage)
        return await self._dispatch_matches(matches, event, appid, is_non_at, user_id, et, content, wait_handlers)

    async def _dispatch_matches(
        self, matches: Iterator[_Candidate], event: Event, appid: str, is_non_at: bool,
        user_id: str, et: str, content: str, wait_handlers: bool,
    ) -> bool:
        """各分发路径共用权限、阻断和顺序执行逻辑。"""
        matched: list[_Match] = []
        for h, m, stage in matches:
            # 权限
            if h['owner_only'] and not self._is_owner(event):
                if et not in MESSAGE_TYPES and et != INTERACTION_CREATE:
                    # 被过滤的观察器不影响其他插件接收同一条平台通知。
                    continue
                await self._fire_chain(matched, event, user_id, et, content, wait_handlers, stage)
                if et in MESSAGE_TYPES and not is_non_at:
                    await self._run_dispatch_work(
                        appid, event.reply(template_name='owner_only', template_vars={'user_id': user_id}),
                        wait_handlers,
                    )
                return True
            matched.append((h, m))
            if h.get('block', False):  # 默认放行, block=True 时拦截后续
                break
        if not matched:
            return False
        await self._fire_chain(matched, event, user_id, et, content, wait_handlers, stage)
        return True

    async def _fire_chain(
        self,
        matched: list[_Match],
        event: Event,
        user_id: str,
        et: str,
        content: str,
        wait_handlers: bool = False,
        fallback_stage: bool | None = None,
    ) -> None:
        """调度命中的 handler 链顺序执行 (空则跳过)"""
        if matched:
            chain = self._run_chain(matched, event, user_id, et, content)
            if fallback_stage is False and (record := getattr(event, '_record_command', None)) is not None:
                event._record_command = None
                pending = record(matched[0][0]['name'])
                if asyncio.iscoroutine(pending):
                    async with asyncio.TaskGroup() as tasks:
                        tasks.create_task(pending)
                        await self._run_dispatch_work(event.appid, chain, wait_handlers or et == INTERACTION_CREATE)
                    return
            await self._run_dispatch_work(event.appid, chain, wait_handlers or et == INTERACTION_CREATE)

    async def _run_chain(
        self,
        matched: list[_Match],
        event: Event,
        user_id: str,
        et: str,
        content: str,
    ) -> None:
        """顺序执行 handler 链: 逐个绑定日志上下文, 结束后清理 event 引用"""
        try:
            log_service = self._get_log_service(event)
            for h, match in matched:
                plugin_name: str = h['name'] or h.get('_plugin', '')
                event._reply_log_cb = ReplyLogCallback(plugin_name, log_service)
                event._reply_plugin_name = plugin_name or ''
                await self._exec_handler(h, event, match, plugin_name, user_id, et, content)
                if id(event) in self._detached_sync:
                    break  # 线程仍持有本事件，不能交给下一个处理器同时修改。
        finally:
            if id(event) not in self._detached_sync:
                event.raw = None

    async def _exec_handler(
        self,
        h: dict[str, Any],
        event: Event,
        match: re.Match[str] | None,
        plugin_name: str,
        user_id: str,
        et: str,
        content: str,
    ) -> None:
        timeout_ctx = None
        group_id = event.group_id
        try:
            fn = h['func']
            timeout_ctx = asyncio.timeout(_HANDLER_TIMEOUT)
            with plugin_bot_scope(self, h.get('_plugin', ''), h.get('_file', '')):
                # 排队期间可能已重新绑定机器人。
                if not bot_is_visible(event.appid):
                    return
                async with timeout_ctx:
                    if h['is_coro']:
                        if match is None:
                            await fn(event)
                        else:
                            await fn(event, match)
                    else:
                        args = () if match is None else (match,)
                        await self._run_sync_handler(fn, event, *args)
        except Exception as e:
            # 区分处理器整体超时与 handler 内部抛出的 TimeoutError (如渲染/网络超时)
            expired = isinstance(e, TimeoutError) and timeout_ctx is not None and timeout_ctx.expired()
            err = f'处理器 [{h["name"]}] 超时({_HANDLER_TIMEOUT}s)' if expired else e
            ctx = {
                'handler': h['name'],
                'user_id': user_id,
                'group_id': group_id or '',
                'event_type': et,
                'content': content[:200],
            }
            report_error(PLUGIN, plugin_name or '?', err, context=ctx)
        finally:
            if id(event) not in self._detached_sync:
                event._reply_log_cb = None
                event._reply_plugin_name = ''

    # ---------- 日志服务 ----------

    def _get_log_service(self, event: Event) -> Any:
        sender = getattr(event, '_sender', None)
        if isinstance(sender, MessageSender) and sender._appid == event.appid and sender._log_service is not None:
            return sender._log_service
        app = _DispatchMixin._cached_app
        if app is None:
            try:
                from core.application import get_app

                app = get_app()
            except Exception:
                return None
            if app is None:
                return None
        bot = app.get_bot(event.appid)
        return bot.log_service if bot else None


def _evaluate_fallback(manager, h: dict[str, Any], event: Event, predicate) -> bool:
    """仅动态兜底条件需要切换插件身份。"""
    try:
        with plugin_bot_scope(manager, h.get('_plugin', ''), h.get('_file', '')):
            return bool(predicate(event))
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
