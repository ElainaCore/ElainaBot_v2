"""插件管理器 — 加载/卸载/分发/热重载"""

import asyncio
import json
import os
from collections import OrderedDict

from core.base.logger import FRAMEWORK, get_logger
from core.plugin._blacklist import _BlacklistMixin
from core.plugin._dispatch import _DispatchMixin
from core.plugin._loader import _LoaderMixin
from core.plugin._plugin_bots import _PluginBotsMixin
from core.plugin._watcher import _WatcherMixin
from core.plugin.bot_scope import resolve_allowed_bots

log = get_logger(FRAMEWORK, '插件管理')


class PluginManager(_LoaderMixin, _WatcherMixin, _DispatchMixin, _BlacklistMixin, _PluginBotsMixin):
    """插件管理器 — 通过 Mixin 组合加载/分发/监视/黑名单/机器人绑定能力"""

    def __init__(self, plugins_dir='plugins', bot_appid=''):
        super().__init__()
        self._dir = os.path.abspath(plugins_dir)
        self._appid = str(bot_appid)
        self._plugins = OrderedDict()
        self._all_handlers = []
        self._all_interceptors = []
        self._blacklist_reply_until = OrderedDict()
        self._handlers_any_et = []
        self._et_merged = {}
        self._plugin_bots = {}
        self._disabled_plugins = set()
        self._lock = asyncio.Lock()
        self._base_dir = os.path.dirname(self._dir)
        # 监视目标和运行实例分开。每次尝试加载都整份替换快照。
        self._watched_sources: dict[str, dict[str, tuple[int, int]]] = {}
        self._watcher_task = None
        self._watcher_running = False
        self._load_plugin_bots()
        self._load_disabled_plugins()

    @property
    def plugins(self):
        return dict(self._plugins)

    @property
    def handler_count(self):
        return len(self._all_handlers)

    # ==================== 索引构建 ====================

    def _rebuild_handler_list(self):
        handlers, intercepts = [], []
        for plugin in self._plugins.values():
            if not plugin.enabled:
                continue
            for h in plugin.handlers:
                h['_plugin'] = plugin.name
                handlers.append(h)
            for ic in plugin.interceptors:
                ic['_plugin'] = plugin.name
                intercepts.append(ic)
        self._all_handlers = sorted(handlers, key=lambda h: -h['priority'])
        self._all_interceptors = sorted(intercepts, key=lambda i: -i['priority'])
        self._apply_bot_bindings()
        self._build_dispatch_index()

    def _apply_bot_bindings(self):
        pb = self._plugin_bots
        for callback in (*self._all_handlers, *self._all_interceptors):
            callback['_allowed_bots'] = resolve_allowed_bots(pb, callback.get('_plugin', ''), callback.get('_file', ''))

    # ==================== 管理接口 ====================

    def enable_plugin(self, name):
        """启用插件: 从禁用列表移除并持久化; 已加载则直接切换状态"""
        changed = name in self._disabled_plugins
        self._disabled_plugins.discard(name)
        if changed:
            self._save_disabled_plugins()
        if name in self._plugins:
            self._plugins[name].enabled = True
            self._rebuild_handler_list()
            return True
        return changed

    def disable_plugin(self, name):
        """禁用插件: 加入禁用列表并持久化; 已加载则切换状态并重建索引"""
        changed = name not in self._disabled_plugins
        self._disabled_plugins.add(name)
        if changed:
            self._save_disabled_plugins()
        if name in self._plugins:
            self._plugins[name].enabled = False
            self._rebuild_handler_list()
            return True
        return changed

    def is_plugin_disabled(self, name):
        """检查插件是否在持久化禁用列表中"""
        return name in self._disabled_plugins

    def get_disabled_plugins(self):
        """获取所有被持久化禁用的插件名列表"""
        return sorted(self._disabled_plugins)

    def get_plugin_list(self):
        return [
            {
                'name': p.name,
                'enabled': p.enabled,
                'disabled_persist': p.name in self._disabled_plugins,
                'handlers': [h['name'] for h in p.handlers],
                'handler_count': len(p.handlers),
                'load_time': round(p.load_time, 3),
                'error': p.error,
                'is_large': p.is_large,
            }
            for p in self._plugins.values()
        ]

    def get_command_list(self):
        return [
            {
                'name': h['name'],
                'pattern': h['pattern'],
                'desc': h['desc'],
                'plugin': h.get('_plugin', ''),
                'owner_only': h['owner_only'],
                'priority': h['priority'],
            }
            for h in self._all_handlers
            if h.get('event_kind') != 'nudge'
        ]

    def get_web_plugin_info(self):
        result = {}
        for p in self._plugins.values():
            cmds, nudges = [], []
            for h in p.handlers:
                entry = {
                    'name': h.get('name', ''),
                    'desc': h.get('desc', ''),
                    'owner_only': h.get('owner_only', False),
                    'group_only': h.get('group_only', False),
                }
                if h.get('event_kind') == 'nudge':
                    nudges.append({**entry, 'direct_only': h['direct_only'], 'self_only': h['nudge_self_only']})
                else:
                    cmds.append({**entry, 'pattern': h.get('pattern', '')})
            desc = ''
            if p.module and getattr(p.module, '__doc__', None):
                desc = p.module.__doc__.strip().split('\n')[0]
            result[p.name] = {'commands': cmds, 'nudge_handlers': nudges, 'description': desc, 'meta': p.meta}
        return result

    # ==================== 禁用插件持久化 ====================

    def _load_disabled_plugins(self):
        path = os.path.join(self._base_dir, 'data', 'plugins_disabled.json')
        if not os.path.isfile(path):
            return
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, list):
                    self._disabled_plugins = set(data)
        except Exception as e:
            log.warning(f'加载禁用插件列表失败: {e}')

    def _save_disabled_plugins(self):
        path = os.path.join(self._base_dir, 'data', 'plugins_disabled.json')
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(sorted(self._disabled_plugins), f, ensure_ascii=False, indent=2)
        except Exception as e:
            log.warning(f'保存禁用插件列表失败: {e}')
