#!/usr/bin/env python
"""拓展模块管理器 — 自动发现、依赖安装、启停管理"""

import asyncio
import contextlib
import importlib
import importlib.util
import json
import os
import sys
import tempfile
from weakref import WeakSet

from core.base.context import BaseContext
from core.base.logger import EXTENSION, get_logger, report_error
from core.base.pip_helper import install_requirements as _install_deps
from core.base.python_source import read_dict_assignment
from core.base.tasks import shutdown_thread, wait_for_cleanup
from core.module.hook import get_hook_manager

log = get_logger(EXTENSION, '管理器')
_SHUTDOWN_TIMEOUT = 3


async def _await_if_coro(result):
    """await 协程结果, 否则直接返回"""
    return await result if asyncio.iscoroutine(result) else result


# __module_meta__ 字段默认值
_DEFAULT_MANIFEST = {
    'name': '',
    'description': '',
    'version': '1.0.0',
    'author': '',
    'github': '',
    'releases': '',
}


class ModuleContext(BaseContext):
    """模块上下文 — 继承 BaseContext, 额外提供 Hook 注册"""

    __slots__ = ('_hooks', '_group_subscriptions', '_subscriptions_closed', '_connection_subscriptions')

    def __init__(self, name, module_dir, hook_manager):
        super().__init__(name, module_dir, EXTENSION)
        self._hooks = hook_manager
        self._group_subscriptions = WeakSet()
        self._connection_subscriptions = WeakSet()
        self._subscriptions_closed = False

    @property
    def module_dir(self):
        return self._root_dir

    @property
    def group_lifecycle_api_version(self):
        return self._hooks.group_lifecycle.api_version

    def subscribe_group_lifecycle(self, callback, *, appid=None, timeout=5.0):
        """独立于插件订阅群变化，模块卸载时自动注销。"""
        if self._subscriptions_closed:
            raise RuntimeError('module context is unloaded')
        subscription = self._hooks.group_lifecycle.subscribe(callback, owner=self.name, appid=appid, timeout=timeout)
        self._group_subscriptions.add(subscription)
        return subscription

    @property
    def connection_status_api_version(self):
        return self._hooks.connection_status.api_version

    @property
    def connection_statuses(self):
        return self._hooks.connection_status.statuses

    def get_connection_status(self, appid, *, transport='websocket'):
        return self._hooks.connection_status.get(appid, transport=transport)

    def get_connection_capabilities(self, appid, *, transport='websocket'):
        return self._hooks.connection_status.capabilities(appid, transport=transport)

    def subscribe_connection_status(self, callback, *, appid=None, transport=None, timeout=5.0, replay_current=True):
        """订阅连接事实，回调结果不构成本地恢复完成凭证。"""
        if self._subscriptions_closed:
            raise RuntimeError('module context is unloaded')
        subscription = self._hooks.connection_status.subscribe(
            callback,
            owner=self.name,
            appid=appid,
            transport=transport,
            timeout=timeout,
            replay_current=replay_current,
        )
        self._connection_subscriptions.add(subscription)
        return subscription

    def _close_subscriptions(self):
        self._subscriptions_closed = True
        for subscription in self._group_subscriptions:
            subscription._close('unloaded')
        self._group_subscriptions.clear()
        for subscription in self._connection_subscriptions:
            subscription._close('unloaded')
        self._connection_subscriptions.clear()

    # ---------- Hook ----------

    def hook(self, hook_name, *, priority=100):
        """装饰器注册 hook: @ctx.hook('before_send')"""

        def decorator(func):
            self._hooks.register(hook_name, func, owner=self.name, priority=priority)
            return func

        return decorator

    def register_hook(self, hook_name, callback, *, priority=100):
        """直接注册 hook 回调 (非装饰器方式)"""
        self._hooks.register(hook_name, callback, owner=self.name, priority=priority)

    async def emit(self, hook_name, *args, **kwargs):
        """触发一个 hook (广播模式)"""
        await self._hooks.emit(hook_name, *args, **kwargs)

    async def pipeline(self, hook_name, data):
        """触发一个 hook (管道模式, 可修改/拦截数据)"""
        return await self._hooks.pipeline(hook_name, data)


class ModuleInfo:
    """已发现模块的信息"""

    __slots__ = (
        'name',
        'display_name',
        'description',
        'module_dir',
        'module',
        'version',
        'author',
        'github',
        'releases',
        'instance',
        'ctx',
        'error',
    )

    def __init__(self, name, module_dir):
        self.name = name
        self.module_dir = module_dir
        self.display_name = name
        self.description = ''
        self.version = '1.0.0'
        self.author = ''
        self.github = ''
        self.releases = ''
        self.module = None
        self.instance = None
        self.ctx = None
        self.error = None


class ModuleManager:
    """拓展模块管理器"""

    def __init__(self, modules_dir=None, hook_manager=None):
        if modules_dir:
            self._dir = os.path.abspath(modules_dir)
        else:
            self._dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'modules')
        self._hook_manager = hook_manager or get_hook_manager()
        self._modules = {}  # {name: ModuleInfo}
        self._lock = asyncio.Lock()
        self._closing = False
        self._enabled_file = os.path.join(self._dir, 'modules_enabled.json')
        self._enabled_map = self._load_enabled_map()  # {name: bool}

    # ==================== 发现 ====================

    def discover(self):
        """扫描 modules/ 下所有模块目录"""
        if not os.path.isdir(self._dir):
            os.makedirs(self._dir, exist_ok=True)
            return
        for name in sorted(os.listdir(self._dir)):
            self.discover_module(name)
        log.info(f'发现 {len(self._modules)} 个模块: {", ".join(f"{n}@{m.version}" for n, m in self._modules.items())}')

    def discover_module(self, name):
        """发现或刷新单个未运行模块，供安装后立即启用。"""
        if not name or name.startswith('_'):
            return None
        mod_dir = os.path.join(self._dir, name)
        if not os.path.isdir(mod_dir):
            return None

        current = self._modules.get(name)
        if current and current.instance is not None:
            return current

        info = ModuleInfo(name, mod_dir)
        try:
            meta = self.inspect_directory(mod_dir)
        except (OSError, SyntaxError, ValueError) as exc:
            log.warning(f'无效模块入口 [{name}]: {exc}')
            return None
        if meta is None:
            return None
        info.display_name = meta.get('name') or name
        for key in ('description', 'version', 'author', 'github', 'releases'):
            val = meta.get(key)
            if val is not None:
                setattr(info, key, str(val))
        self._modules[name] = info
        return info

    def forget_stopped(self, name):
        """安装回滚后丢弃已停用版本的发现信息。"""
        if not self.is_enabled(name):
            self._modules.pop(name, None)

    @staticmethod
    def _forget_imports(name):
        package = f'modules.{name}'
        for key in tuple(sys.modules):
            if key == package or key.startswith(package + '.'):
                sys.modules.pop(key, None)

    # ==================== 持久化开关 ====================

    def _load_enabled_map(self):
        """读取 modules_enabled.json, 不存在则返回空 dict"""
        if not os.path.isfile(self._enabled_file):
            return {}
        try:
            with open(self._enabled_file, encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def is_module_enabled_persist(self, name):
        """查询模块是否在持久化配置中标记为启用 (默认 False)"""
        return self._enabled_map.get(name, False)

    def set_module_enabled_persist(self, name, enabled):
        """设置模块持久化开关状态"""
        enabled = bool(enabled)
        if self._enabled_map.get(name) is enabled:
            return True
        updated = {**self._enabled_map, name: enabled}
        temp_path = None
        try:
            os.makedirs(self._dir, exist_ok=True)
            with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=self._dir, delete=False) as file:
                temp_path = file.name
                json.dump(updated, file, ensure_ascii=False, indent=2)
            os.replace(temp_path, self._enabled_file)
            self._enabled_map = updated
            return True
        except OSError as exc:
            log.warning(f'保存模块开关状态失败: {exc}')
            return False
        finally:
            if temp_path:
                with contextlib.suppress(OSError):
                    os.unlink(temp_path)

    # ==================== 自动启动 ====================

    async def start_enabled(self):
        """启动持久化配置中标记为启用的模块"""
        to_start = [n for n in self._modules if self.is_module_enabled_persist(n)]
        if not to_start:
            log.info('无已启用模块, 跳过启动')
            return
        for name in to_start:
            try:
                await self.enable(name)
            except Exception as e:
                report_error(EXTENSION, name, e)

    # ==================== 启用/禁用 ====================

    async def enable(self, name, _skip_deps=False, _persist=True):
        """启用模块"""
        async with self._lock:
            if self._closing:
                return False
            info = self._modules.get(name)
            if not info:
                log.warning(f'模块不存在: {name}')
                return False
            if info.instance is not None:
                return True
            try:
                if not _skip_deps and not await _install_deps(name, info.module_dir, skip_if_met=True, no_cache=True):
                    info.error = '模块依赖未就绪，请查看依赖安装日志'
                    return False
                ctx = ModuleContext(info.display_name or name, info.module_dir, self._hook_manager)
                info.ctx = ctx
                module = self._import_module(name, info.module_dir)
                info.module = module
                setup_fn = getattr(module, 'setup', None)
                result = await _await_if_coro(setup_fn(ctx)) if setup_fn else None
                info.instance = result if result is not None else True
                info.error = None
                if _persist:
                    self.set_module_enabled_persist(name, True)
                return True
            except BaseException as e:
                if info.ctx:
                    info.ctx._close_subscriptions()
                    self._hook_manager.unregister_owner(info.display_name or name)
                self._forget_imports(name)
                info.module = info.ctx = None
                if not isinstance(e, Exception):
                    raise
                info.error = str(e)
                report_error(EXTENSION, name, e)
                return False

    async def disable(self, name, _persist=True):
        """禁用模块"""
        async with self._lock:
            info = self._modules.get(name)
            is_running = info and info.instance is not None
            if not is_running:
                if _persist:
                    self.set_module_enabled_persist(name, False)
                return False
            info.ctx._close_subscriptions()
            try:
                teardown_fn = getattr(info.module, 'teardown', None)
                if teardown_fn:
                    await _await_if_coro(teardown_fn())
            except Exception as e:
                report_error(EXTENSION, name, e)
            finally:
                self._hook_manager.unregister_owner(info.display_name or name)
                info.module = info.instance = info.ctx = None
                self._forget_imports(name)
            if _persist:
                self.set_module_enabled_persist(name, False)
                log.info(f'模块 [{info.display_name or name}] 已禁用')
            return True

    async def reload(self, name):
        """重载模块 (teardown → 重新 import + setup), 不改变持久化状态"""
        info = self._modules.get(name)
        if not info:
            return False
        was_enabled = info.instance is not None
        if was_enabled:
            await self.disable(name, _persist=False)
        return await self.enable(name, _persist=False)

    async def refresh_and_enable(self, name):
        """刷新已安装模块并启用，统一市场安装和更新的生命周期。"""
        if self.is_enabled(name):
            await self.disable(name, _persist=False)
        if self.discover_module(name) is None:
            return False

        # 启动失败时仍保留启用意图，环境修复后可在下次启动重试。
        self.set_module_enabled_persist(name, True)
        return await self.enable(name, _persist=False)

    # ==================== 查询 ====================

    def get(self, name):
        """获取已启用模块实例 (setup 返回值)"""
        info = self._modules.get(name)
        return info.instance if info and info.instance is not None else None

    def get_context(self, name):
        """获取模块上下文"""
        info = self._modules.get(name)
        return info.ctx if info else None

    def get_module(self, name):
        """获取模块 Python 对象"""
        info = self._modules.get(name)
        return info.module if info else None

    def is_enabled(self, name):
        info = self._modules.get(name)
        return info.instance is not None if info else False

    def list_modules(self):
        """获取所有模块状态"""
        return [
            {
                'name': i.name,
                'display_name': i.display_name,
                'description': i.description,
                'version': i.version,
                'author': i.author,
                'github': i.github,
                'releases': i.releases,
                'enabled': i.instance is not None,
                'persist_enabled': self.is_module_enabled_persist(i.name),
                'error': i.error,
            }
            for i in self._modules.values()
        ]

    # ==================== 内部 ====================

    @staticmethod
    def inspect_directory(mod_dir):
        """静态校验运行入口，并读取元数据；setup 和元数据均为可选。"""
        entry = ModuleManager._find_entry(mod_dir)
        if entry is None:
            return None
        with open(entry, 'rb') as source:
            compile(source.read(), entry, 'exec', dont_inherit=True)
        return ModuleManager._read_manifest(mod_dir)

    @staticmethod
    def _find_entry(mod_dir):
        """main.py 存在则返回路径"""
        path = os.path.join(mod_dir, 'main.py')
        return path if os.path.isfile(path) else None

    @staticmethod
    def _import_module(name, mod_dir):
        """动态导入模块"""
        entry = os.path.join(mod_dir, 'main.py')
        if not os.path.isfile(entry):
            raise FileNotFoundError(f'模块入口不存在: {mod_dir} (需要 main.py)')

        mod_name = f'modules.{name}'
        spec = importlib.util.spec_from_file_location(mod_name, entry, submodule_search_locations=[mod_dir])
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _read_manifest(mod_dir):
        """从 main.py 的 __module_meta__ 读取模块元数据"""
        entry = os.path.join(mod_dir, 'main.py')
        return read_dict_assignment(entry, '__module_meta__') or dict(_DEFAULT_MANIFEST)

    @staticmethod
    async def _shutdown_hook(teardown):
        if asyncio.iscoroutinefunction(teardown):
            await teardown()
        else:
            await _await_if_coro(await shutdown_thread(teardown))

    async def shutdown(self):
        """在锁内摘除模块，逐个在锁外执行清理。保留持久化的启用状态。"""
        self._closing = True
        display_names = []
        for name in tuple(self._modules):
            # 等待已经开始的手动启停。锁超时应上报，不能把仍启用的模块当作已停止。
            async with asyncio.timeout(_SHUTDOWN_TIMEOUT), self._lock:
                info = self._modules.get(name)
                if not info or info.instance is None:
                    continue
                display_name = info.display_name or name
                info.ctx._close_subscriptions()
                self._hook_manager.unregister_owner(display_name)
                module = info.module
                info.module = info.instance = info.ctx = None
            try:
                # 支持进程退出时立即释放连接池。热重载、手动停用仍调用原 teardown。
                teardown = getattr(module, 'teardown_on_shutdown', None) or getattr(module, 'teardown', None)
                if teardown:
                    await wait_for_cleanup(self._shutdown_hook(teardown), _SHUTDOWN_TIMEOUT)
                display_names.append(display_name)
            except TimeoutError:
                log.warning('模块 [%s] 停机超时，继续关闭其他模块', display_name)
            except Exception as exc:
                report_error(EXTENSION, name, exc)
            finally:
                self._forget_imports(name)
        if display_names:
            log.info(f'已停止 {len(display_names)} 个模块: {", ".join(display_names)}')
