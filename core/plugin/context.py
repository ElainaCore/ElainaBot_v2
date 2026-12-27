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
