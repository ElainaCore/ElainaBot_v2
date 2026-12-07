"""框架调用插件时的身份，用于按当前绑定过滤机器人。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.plugin.manager import PluginManager

_current_plugin: ContextVar[tuple[PluginManager, str, str] | None] = ContextVar('current_plugin', default=None)


def resolve_allowed_bots(bindings, plugin_name, file_name='') -> frozenset[str] | None:
    bots = bindings.get(f'{plugin_name}/{file_name}') if file_name else None
    if bots is None:
        bots = bindings.get(plugin_name)
    return frozenset(bots) if bots else None


@contextmanager
def use_plugin_scope(scope):
    token = _current_plugin.set(scope)
    try:
        yield
    finally:
        _current_plugin.reset(token)


def plugin_bot_scope(manager, plugin_name, file_name=''):
    return use_plugin_scope((manager, plugin_name, file_name))


def current_plugin_scope():
    return _current_plugin.get()


def current_allowed_bots() -> frozenset[str] | None:
    scope = current_plugin_scope()
    if scope is None or not scope[1]:
        return None
    manager, plugin_name, file_name = scope
    # 后台任务保留插件身份，每次查询使用面板最新保存的绑定。
    return resolve_allowed_bots(manager._plugin_bots, plugin_name, file_name)


def bot_is_visible(appid) -> bool:
    allowed = current_allowed_bots()
    return allowed is None or str(appid) in allowed


class PluginContextExecutor(ThreadPoolExecutor):
    """让旧插件使用 run_in_executor(None, ...) 时也能继承调用者的身份。"""

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(copy_context().run, fn, *args, **kwargs)
