"""插件机器人绑定 — PluginManager 的 Mixin"""

import os
import tempfile
from contextlib import suppress
from threading import Lock

from core.base.logger import FRAMEWORK, get_logger
from core.plugin.bot_scope import current_allowed_bots

log = get_logger(FRAMEWORK, '插件管理')


class _PluginBotsMixin:
    """插件机器人绑定的加载/保存/应用"""

    _bindings_lock = Lock()

    def _load_plugin_bots(self):
        import yaml

        path = os.path.join(self._base_dir, 'data', 'plugin_bots.yaml')
        if not os.path.isfile(path):
            self._plugin_bots = {}
            return
        try:
            with open(path, encoding='utf-8') as f:
                data = yaml.safe_load(f) or {}
            self._plugin_bots = {str(k): [str(v) for v in vs] if isinstance(vs, list) else [] for k, vs in data.items()}
        except Exception as e:
            log.warning(f'加载插件机器人绑定失败: {e}')

    def _save_plugin_bots(self, data):
        import yaml

        directory = os.path.join(self._base_dir, 'data')
        os.makedirs(directory, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile('w', dir=directory, encoding='utf-8', delete=False) as f:
                temp_path = f.name
                yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_path, os.path.join(directory, 'plugin_bots.yaml'))
            temp_path = None
        finally:
            if temp_path is not None:
                with suppress(FileNotFoundError):
                    os.unlink(temp_path)

    def get_plugin_bots(self):
        allowed = current_allowed_bots()
        if allowed is None:
            return {key: list(bots) for key, bots in self._plugin_bots.items()}
        return {key: [appid for appid in bots if appid in allowed] for key, bots in self._plugin_bots.items()}

    def set_plugin_bots(self, data):
        with self._bindings_lock:
            if current_allowed_bots() is not None:
                raise PermissionError('已限定可用机器人的插件无法修改机器人绑定')
            updated = {str(k): [str(v) for v in vs] if isinstance(vs, list) else [] for k, vs in data.items()}
            self._save_plugin_bots(updated)
            self._plugin_bots = updated
            self._apply_bot_bindings()

    def reload_plugin_bots(self):
        with self._bindings_lock:
            self._load_plugin_bots()
            self._apply_bot_bindings()
