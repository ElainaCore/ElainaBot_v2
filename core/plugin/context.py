"""插件上下文、数据模型与辅助函数"""

from core.base.context import BaseContext
from core.base.logger import PLUGIN
from core.module.hook import get_hook_manager

# 当前正在加载的插件上下文 (由 PluginManager 在加载期间赋值)
ctx = None


class PluginContext(BaseContext):
    """插件上下文，注册 Hook 时由框架记录当前插件和文件的身份。"""

    __slots__ = ()

    def __init__(self, name, plugin_dir):
        super().__init__(name, plugin_dir, PLUGIN, get_hook_manager())

    @property
    def plugin_dir(self):
        return self._root_dir


class PluginInfo:
    """已加载插件的信息"""

    __slots__ = (
        'name',
        'plugin_dir',
        'module',
        'handlers',
        'on_load_funcs',
        'on_unload_funcs',
        'interceptors',
        'enabled',
        'load_time',
        'error',
        'ctx',
        'is_large',
        'meta',
    )

    def __init__(self, name, plugin_dir):
        self.name = name
        self.plugin_dir = plugin_dir
        self.module = None
        self.handlers = []
        self.on_load_funcs = []
        self.on_unload_funcs = []
        self.interceptors = []
        self.enabled = True
        self.load_time = 0
        self.error = None
        self.ctx = None
        self.is_large = False
        self.meta = {}  # __plugin_meta__ from module


def _make_reply_log_cb(plugin_name, log_service):
    """创建插件回复日志回调 (避免在匹配循环中反复定义闭包)"""

    def cb(text, uid, gid, raw_message='', message_id='', context=None, reference_id=''):
        if log_service:
            # record_raw_message 关闭时不记录原始响应, 大幅减少日志体积
            from core.base.config import cfg
            store_raw = cfg.get('settings', 'logging.record_raw_message', True)
            log_service.add_sync(
                'message',
                {
                    'message_id': message_id,
                    'reference_id': reference_id,
                    'user_id': uid,
                    'group_id': gid,
                    'content': text,
                    'plugin_name': plugin_name,
                    'raw_message': raw_message if store_raw else '',
                    'direction': 'send',
                    'context': context if context is not None and store_raw else '',
                },
            )

    return cb
