"""插件装饰器: handler / on_nudge / on_load / on_unload / interceptor"""

import asyncio
import re

# 临时注册表 (加载插件时收集, 由 PluginManager.load 消费)
_pending_handlers: list = []
_pending_on_load: list = []
_pending_on_unload: list = []
_pending_interceptors: list = []


def _register_handler(*, name, event_types, **options):
    def decorator(func):
        _pending_handlers.append({
            'func': func,
            'is_coro': asyncio.iscoroutinefunction(func),
            'name': name or func.__name__,
            'event_types': frozenset(event_types) if event_types else None,
            **options,
        })
        return func

    return decorator


def handler(
    pattern,
    *,
    name='',
    desc='',
    priority=0,
    owner_only=False,
    group_only=False,
    direct_only=False,
    channel_only=False,
    nudge_self_only=False,
    event_types=None,
    cooldown=0,
    ignore_at_check=False,
    block=False,
    fallback=False,
):
    """注册正则处理器。旧版 nudge_self_only=True 仅参加戳一戳分发。"""
    return _register_handler(
        name=name, desc=desc, priority=priority, event_types=event_types,
        pattern=pattern, compiled=re.compile(pattern, re.DOTALL),
        owner_only=owner_only, group_only=group_only, direct_only=direct_only, channel_only=channel_only,
        event_kind='nudge' if nudge_self_only else None, nudge_self_only=nudge_self_only,
        cooldown=cooldown, ignore_at_check=ignore_at_check, block=block, fallback=fallback,
    )


def on_nudge(
    *,
    name='',
    desc='',
    priority=0,
    owner_only=False,
    group_only=False,
    direct_only=False,
    self_only=True,
    event_types=None,
    ignore_at_check=False,
    block=False,
    fallback=False,
):
    """注册只接收 event 的戳一戳处理器，默认只响应戳当前机器人的事件。"""
    return _register_handler(
        name=name, desc=desc, priority=priority, event_types=event_types,
        pattern='', compiled=None,
        owner_only=owner_only, group_only=group_only, direct_only=direct_only, channel_only=False,
        event_kind='nudge', nudge_self_only=self_only,
        ignore_at_check=ignore_at_check, block=block, fallback=fallback,
    )


def on_load(func):
    """插件加载时执行 (支持 async/sync)"""
    _pending_on_load.append((func, asyncio.iscoroutinefunction(func)))
    return func


def on_unload(func):
    """插件卸载时执行 (支持 async/sync)"""
    _pending_on_unload.append((func, asyncio.iscoroutinefunction(func)))
    return func


def interceptor(priority=100):
    """消息拦截器: 返回 True 则阻止后续处理"""

    def decorator(func):
        _pending_interceptors.append(
            {
                'func': func,
                'is_coro': asyncio.iscoroutinefunction(func),
                'priority': priority,
            }
        )
        return func

    return decorator
