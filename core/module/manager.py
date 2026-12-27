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
    """模块上下文，额外提供群生命周期和连接状态订阅。"""

    __slots__ = ('_group_subscriptions', '_subscriptions_closed', '_connection_subscriptions', '_hook_scope')

    def __init__(self, name, module_dir, hook_manager):
        super().__init__(name, module_dir, EXTENSION, hook_manager)
        self._group_subscriptions = WeakSet()
        self._connection_subscriptions = WeakSet()
        self._subscriptions_closed = False
        self._hook_scope = object()

    @property
    def module_dir(self):
        return self._root_dir

    def register_hook(self, hook_name, callback, *, priority=100):
        """每次 setup 独立拥有其回调，展示名只用于日志和面板。"""
        if self._subscriptions_closed:
            raise RuntimeError('module context is unloaded')
        self._hooks.register(hook_name, callback, owner=self.name, priority=priority, module_scope=self._hook_scope)

    def _unregister_hooks(self):
        self._hooks.unregister_module(self.name, module_scope=self._hook_scope)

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
        'lock',
        'task',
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
        self.lock = asyncio.Lock()
        self.task = None


class ModuleManager:
    """拓展模块管理器"""

    def __init__(self, modules_dir=None, hook_manager=None):
        if modules_dir:
            self._dir = os.path.abspath(modules_dir)
        else:
            self._dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'modules')
        self._hook_manager = hook_manager or get_hook_manager()
        self._modules = {}  # {name: ModuleInfo}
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
        if current and (current.instance is not None or current.lock.locked()):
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
        info = self._modules.get(name)
        if info and info.instance is None and not info.lock.locked():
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
        if self._closing:
            return False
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

    async def _prepare(self, info, skip_deps):
        if self._closing:
            return None
        if not skip_deps and not await _install_deps(info.name, info.module_dir, skip_if_met=True, no_cache=True):
            info.error = '模块依赖未就绪，请查看依赖安装日志'
            return None
        if self._closing:
            return None
        info.ctx = ModuleContext(info.display_name or info.name, info.module_dir, self._hook_manager)
        info.module = self._import_module(info.name, info.module_dir)
        setup = getattr(info.module, 'setup', None)
        result = await _await_if_coro(setup(info.ctx)) if setup else None
        return result if result is not None else True

    async def enable(self, name, _skip_deps=False, _persist=True):
        """同一模块的操作串行，耗时的依赖和初始化不阻塞其他模块。"""
        info = self._modules.get(name)
        if not info:
            log.warning(f'模块不存在: {name}')
            return False
        if self._closing:
            return False
        async with info.lock:
            if self._closing or self._modules.get(name) is not info:
                return False
            if info.instance is not None:
                return True
            # 只取消管理器自己的准备任务，市场安装的调用方仍可回滚文件。
            caller = asyncio.current_task()
            cancelling = caller.cancelling()
            info.task = asyncio.create_task(self._prepare(info, _skip_deps))
            try:
                result = await info.task
                # setup 可能捕获取消并返回。发布实例和保存开关之间不能再挂起。
                if caller.cancelling() > cancelling:
                    raise asyncio.CancelledError
                if result is None or self._closing:
                    return False
                info.instance = result
                info.error = None
                if _persist:
                    self.set_module_enabled_persist(name, True)
                return True
            except asyncio.CancelledError:
                if not self._closing or caller.cancelling() > cancelling:
                    raise
                return False
            except Exception as e:
                info.error = str(e)
                report_error(EXTENSION, name, e)
                return False
            finally:
                info.task = None
                if info.instance is None and info.ctx is not None:
                    await self._close_module(info)

    async def disable(self, name, _persist=True):
        """禁用模块"""
        if self._closing:
            return False
        info = self._modules.get(name)
        if not info:
            if _persist:
                self.set_module_enabled_persist(name, False)
            return False
        async with info.lock:
            if self._closing or self._modules.get(name) is not info:
                return False
            if info.instance is None:
                if _persist:
                    self.set_module_enabled_persist(name, False)
                return False
            info.ctx._close_subscriptions()
            try:
                teardown_fn = getattr(info.module, 'teardown', None)
                if teardown_fn and asyncio.iscoroutine(result := teardown_fn()):
                    info.task = asyncio.create_task(result)
                    await info.task
            except Exception as e:
                report_error(EXTENSION, name, e)
            finally:
                info.task = None
                info.ctx._unregister_hooks()
                info.module = info.instance = info.ctx = None
                self._forget_imports(name)
            if _persist and not self._closing:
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
        if self._closing or self.discover_module(name) is None:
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

    @property
    def closing(self):
        return self._closing

    def begin_shutdown(self):
        """先停止接收启停请求，已运行的模块仍可供排空中的插件使用。"""
        if self._closing:
            return
        self._closing = True
        for info in self._modules.values():
            if info.task is not None and info.instance is None:
                info.task.cancel()

    async def _close_module(self, info):
        """卸载已运行的模块，或回收 setup 被中断时已创建的资源。"""
        display_name = info.display_name or info.name
        info.ctx._close_subscriptions()
        info.ctx._unregister_hooks()
        module = info.module
        info.module = info.instance = info.ctx = None
        try:
            teardown = getattr(module, 'teardown_on_shutdown', None) if self._closing else None
            teardown = teardown or getattr(module, 'teardown', None)
            if teardown:
                await wait_for_cleanup(self._shutdown_hook(teardown), _SHUTDOWN_TIMEOUT)
            return True
        except TimeoutError:
            log.warning('模块 [%s] 清理超时，继续关闭其他模块', display_name)
        except Exception as exc:
            report_error(EXTENSION, info.name, exc)
        finally:
            self._forget_imports(info.name)
        return False

    @staticmethod
    async def _finish_operation(info):
        # 手动停用由原调用方的 finally 收尾，不能再调用一次 teardown。
        task = info.task
        if task is not None and not task.done():
            _, pending = await asyncio.wait((task,), timeout=_SHUTDOWN_TIMEOUT)
            if pending:
                log.warning('模块 [%s] 启停超时，取消未完成的操作', info.name)
                task.cancel()
                _, pending = await asyncio.wait((task,), timeout=_SHUTDOWN_TIMEOUT)
                if pending:
                    raise RuntimeError(f'模块 [{info.name}] 启停任务未退出')
        # 此时仅可能剩下调用方的 finally，清理回调已有独立的超时预算。
        async with info.lock:
            pass

    async def shutdown(self):
        """停机时先清理未被占用的模块，再等待正在收尾的启停操作。"""
        self.begin_shutdown()
        display_names = []
        busy = []
        for info in tuple(self._modules.values()):
            if info.lock.locked():
                busy.append(info)
            elif info.instance is not None and await self._close_module(info):
                display_names.append(info.display_name or info.name)
        if display_names:
            log.info(f'已停止 {len(display_names)} 个模块: {", ".join(display_names)}')
        if busy:
            results = await asyncio.gather(*(self._finish_operation(info) for info in busy), return_exceptions=True)
            failures = [result for result in results if isinstance(result, Exception)]
            if failures:
                raise ExceptionGroup('模块启停未完成', failures)
