"""插件加载/卸载/导入 — PluginManager 的 Mixin"""

import asyncio
import importlib
import importlib.machinery
import importlib.util
import os
import sys
import time

import core.plugin.context as _ctx_mod
from core.base.logger import FRAMEWORK, PLUGIN, get_logger, report_error
from core.base.pip_helper import install_requirements as _install_deps
from core.base.tasks import finish_in_thread, shutdown_thread, wait_for_cleanup
from core.plugin.bot_scope import plugin_bot_scope
from core.plugin.context import PluginContext, PluginInfo
from core.plugin.decorators import (
    _pending_handlers,
    _pending_interceptors,
    _pending_on_load,
    _pending_on_unload,
)

log = get_logger(FRAMEWORK, '插件管理')

_ENTRY_NAMES = frozenset({'index.py', 'app.py', 'main.py'})
_SOURCE_SETTLE_DELAY = 0.25
_SHUTDOWN_HOOK_TIMEOUT = 3


def _clear_pending():
    _pending_handlers.clear()
    _pending_on_load.clear()
    _pending_on_unload.clear()
    _pending_interceptors.clear()


def _collect_pending(file_name=''):
    for callback in (*_pending_handlers, *_pending_interceptors):
        callback['_file'] = file_name
    return (
        list(_pending_handlers),
        [(func, is_coro, file_name) for func, is_coro in _pending_on_load],
        [(func, is_coro, file_name) for func, is_coro in _pending_on_unload],
        list(_pending_interceptors),
    )


async def _run_hooks(manager, funcs, name, *, strict=False, strict_hooks=None, shutdown=False):
    for hook in funcs:
        # 兼容旧版 SDK 模块直接注册的 (callback, is_coro)。
        func, is_coro, file_name = (*hook, '') if len(hook) == 2 else hook
        try:
            with plugin_bot_scope(manager, name, file_name):
                if shutdown:
                    work = func() if is_coro else shutdown_thread(func)
                    await wait_for_cleanup(work, _SHUTDOWN_HOOK_TIMEOUT)
                elif is_coro:
                    await func()
                else:
                    await finish_in_thread(func)
        except Exception as e:
            report_error(PLUGIN, name, e)
            if strict and (strict_hooks is None or func in strict_hooks):
                raise


async def _run_load_hooks(manager, plugin, strict, strict_hooks=None):
    try:
        await _run_hooks(manager, plugin.on_load_funcs, plugin.name, strict=strict, strict_hooks=strict_hooks)
    except BaseException:
        await _run_hooks(manager, plugin.on_unload_funcs, plugin.name)
        raise


def _read_plugin_meta(module):
    if module is None:
        return {}
    raw = getattr(module, '__plugin_meta__', None)
    if not isinstance(raw, dict):
        return {}
    allowed = {
        'name',
        'author',
        'description',
        'version',
        'github',
        'homepage',
        'license',
    }
    return {k: str(v) for k, v in raw.items() if k in allowed and v}


class _LoaderMixin:
    """插件加载/卸载/导入逻辑"""

    def is_load_disabled(self, name):
        entry = self._find_large_entry(os.path.join(self._dir, name))
        return name in self._disabled_plugins or bool(entry and f'{name}/{os.path.basename(entry)[:-3]}' in self._disabled_plugins)

    def is_callback_disabled(self, name, callback, file_name=''):
        """普通插件按文件判断，包式插件还需识别入口导入的子模块。"""
        if not self._disabled_plugins:
            return False
        if name in self._disabled_plugins:
            return True
        if not file_name:
            module = getattr(callback, '__module__', '') or ''
            prefix = f'plugins.{name}.'
            if not module.startswith(prefix):
                return False
            file_name = module[len(prefix):].replace('.', '/')
        return f'{name}/{file_name}' in self._disabled_plugins

    async def load_all(self):
        if not os.path.isdir(self._dir):
            os.makedirs(self._dir, exist_ok=True)
            log.warning(f'插件目录为空: {self._dir}')
            return
        dirs = sorted(d for d in os.listdir(self._dir) if os.path.isdir(os.path.join(self._dir, d)) and not d.startswith(('_', '.')))
        loaded = skipped = large = 0
        for name in dirs:
            try:
                entry = self._find_large_entry(os.path.join(self._dir, name))
                # 禁用检查: 目录级 or 入口文件级
                if self.is_load_disabled(name):
                    log.info(f'插件 [{name}] 已禁用, 跳过')
                    skipped += 1
                    continue
                if await self.load(name):
                    large += bool(entry)
                    loaded += 1
            except Exception as e:
                report_error(PLUGIN, name, e)
        self._rebuild_handler_list()
        self._snapshot_all_mtimes()
        log.info(f'插件加载完成: {loaded}/{len(dirs)} 个 (大型 {large}, 跳过 {skipped}), 共 {self.handler_count} 个处理器')

    async def load(self, name, *, strict=False, strict_files=None):
        plugin_dir = os.path.join(self._dir, name)
        async with self._lock:
            entry, py_files = self._find_sources(plugin_dir)
            if not entry and not py_files and name in self._plugins:
                # 编辑器或安装器替换文件/目录时可能短暂缺失，复核后才卸载。
                await asyncio.sleep(_SOURCE_SETTLE_DELAY)
                entry, py_files = self._find_sources(plugin_dir)
            if not entry and not py_files:
                if name in self._plugins:
                    self._missing_sources.add(name)
                await self._unload_plugin(name)
                self._rebuild_handler_list()
                if strict:
                    raise FileNotFoundError(f'插件 [{name}] 缺少源文件: {plugin_dir}')
                return False
            py_files = [p for p in py_files if f'{name}/{os.path.basename(p)[:-3]}' not in self._disabled_plugins]
            if self.is_load_disabled(name) or not (entry or py_files):
                self._missing_sources.discard(name)
                await self._unload_plugin(name)
                self._rebuild_handler_list()
                return False
            if not await _install_deps(name, plugin_dir, skip_if_met=True):
                raise RuntimeError(f'插件 [{name}] 依赖未就绪，请查看依赖安装日志')
            if name in self._plugins:
                await self._unload_plugin(name)
            if self.is_load_disabled(name):
                # 依赖安装和旧插件的卸载钩子均可挂起，停用后不再导入新代码。
                self._rebuild_handler_list()
                return False
            try:
                if entry:
                    await self._load_large(name, plugin_dir, entry, strict=strict)
                else:
                    await self._load_files(name, plugin_dir, py_files, strict=strict, strict_files=strict_files)
            except BaseException:
                self._clear_imports(name)
                self._rebuild_handler_list()
                raise
            finally:
                _ctx_mod.ctx = None
                _clear_pending()
            # 启动钩子运行期间收到的停用也要在发布处理器前生效。
            if self.is_load_disabled(name):
                await self._unload_plugin(name)
                self._rebuild_handler_list()
                return False
            self._missing_sources.discard(name)
            return True

    async def _load_files(self, name, plugin_dir, py_files, *, strict, strict_files):
        plugin_ctx = PluginContext(name, plugin_dir)
        _ctx_mod.ctx = plugin_ctx
        start = time.time()
        all_h, all_load, all_unload, all_ic = [], [], [], []
        strict_hooks = set() if strict_files is not None else None
        first_module = None
        for py_path in py_files:
            _clear_pending()
            fname = os.path.basename(py_path)[:-3]
            mod_name = f'plugins.{name}.{fname}'
            try:
                spec = importlib.util.spec_from_file_location(mod_name, py_path, submodule_search_locations=[plugin_dir])
                module = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = module
                with plugin_bot_scope(self, name, fname):
                    spec.loader.exec_module(module)
                if first_module is None:
                    first_module = module
                h, lo, ul, ic = _collect_pending(fname)
                if strict_hooks is not None and fname in strict_files:
                    strict_hooks.update(func for func, _, _ in lo)
                all_h.extend(h)
                all_load.extend(lo)
                all_unload.extend(ul)
                all_ic.extend(ic)
            except Exception as e:
                self._clear_registrations(name, fname)
                sys.modules.pop(mod_name, None)
                report_error(PLUGIN, f'{name}/{fname}', e)
                if strict and (strict_files is None or fname in strict_files):
                    _clear_pending()
                    raise
        # 只注册 Hook 的插件没有消息处理器，按文件是否成功导入判断加载结果。
        error = '未成功导入任何插件文件' if first_module is None and py_files else ''
        plugin = _finalize_plugin(
            name,
            plugin_dir,
            first_module,
            plugin_ctx,
            all_h,
            all_load,
            all_unload,
            all_ic,
            start,
            error=error,
        )
        await _run_load_hooks(self, plugin, strict, strict_hooks)
        self._plugins[name] = plugin
        get_logger(PLUGIN, name).info(f'加载完成 ({len(py_files)} 个文件, {len(plugin.handlers)} 个处理器, {plugin.load_time:.2f}s)')

    async def _load_large(self, name, plugin_dir, entry, *, strict):
        _clear_pending()
        plugin_ctx = PluginContext(name, plugin_dir)
        _ctx_mod.ctx = plugin_ctx
        start = time.time()
        with plugin_bot_scope(self, name):
            module = self._import_plugin(name, plugin_dir, entry)
        h, lo, ul, ic = _collect_pending()
        # 过滤禁用子模块
        h = [x for x in h if not self.is_callback_disabled(name, x['func'])]
        ic = [x for x in ic if not self.is_callback_disabled(name, x['func'])]
        plugin = _finalize_plugin(name, plugin_dir, module, plugin_ctx, h, lo, ul, ic, start, is_large=True)
        await _run_load_hooks(self, plugin, strict)
        self._plugins[name] = plugin
        get_logger(PLUGIN, name).info(f'大型插件加载完成 ({len(h)} 个处理器, {plugin.load_time:.2f}s)')

    async def reload(self, name, *, strict=False, strict_files=None):
        loaded = await self.load(name, strict=strict, strict_files=strict_files)
        if not loaded:
            return False
        self._rebuild_handler_list()
        pdir = os.path.join(self._dir, name)
        if os.path.isdir(pdir):
            self._scan_plugin_mtimes(pdir)
        info = self._plugins.get(name)
        log.info(f'🔄 插件热重载: {name} ({len(info.handlers) if info else 0} 个处理器, {info.load_time:.2f}s)' if info else f'🔄 插件热重载: {name}')
        return True

    async def unload(self, name):
        async with self._lock:
            self._missing_sources.discard(name)
            if name not in self._plugins:
                return False
            await self._unload_plugin(name)
            self._rebuild_handler_list()
            return True

    async def unload_all(self):
        """所有机器人排空后按加载的逆序卸载，最后统一清理分发索引。"""
        async with self._lock:
            try:
                for name in reversed(tuple(self._plugins)):
                    await self._unload_plugin(name, shutdown=True)
            finally:
                self._rebuild_handler_list()

    async def _unload_plugin(self, name, *, shutdown=False):
        plugin = self._plugins.pop(name, None)
        if not plugin:
            return
        try:
            await _run_hooks(self, plugin.on_unload_funcs, name, shutdown=shutdown)
        finally:
            self._clear_imports(name)

    def _clear_registrations(self, name, file_name=None):
        from core.base.config import cfg
        from core.module.hook import get_hook_manager
        from core.plugin.web_pages import clear_plugin_registrations

        def owns(scope):
            return scope is not None and scope[0] is self and scope[1] == name and (file_name is None or scope[2] == file_name)

        cfg.remove_plugin_callbacks(owns)
        get_hook_manager().unregister_plugin(owns)
        clear_plugin_registrations(owns)

    def _clear_imports(self, name):
        self._clear_registrations(name)
        prefix = f'plugins.{name}'
        parent = sys.modules.get('plugins')
        module = sys.modules.get(prefix)
        if parent is not None and module is not None and vars(parent).get(name) is module:
            delattr(parent, name)
        for k in [k for k in sys.modules if k == prefix or k.startswith(prefix + '.')]:
            sys.modules.pop(k, None)

    # ==================== 发现与导入 ====================

    def _find_sources(self, plugin_dir):
        entry = self._find_large_entry(plugin_dir)
        if entry:
            return entry, []
        try:
            return None, self._list_py_files(plugin_dir)
        except (FileNotFoundError, NotADirectoryError):
            return None, []

    @staticmethod
    def _list_py_files(plugin_dir):
        return sorted(os.path.join(plugin_dir, f) for f in os.listdir(plugin_dir) if f.endswith('.py') and not f.startswith('_') and f not in _ENTRY_NAMES)

    @staticmethod
    def _find_large_entry(plugin_dir):
        for c in ('index.py', 'app.py', 'main.py'):
            p = os.path.join(plugin_dir, c)
            if os.path.isfile(p):
                return p
        return None

    @staticmethod
    def _register_pkg(mod_name, path):
        if mod_name in sys.modules:
            return sys.modules[mod_name]
        spec = importlib.machinery.ModuleSpec(mod_name, None, is_package=True)
        spec.submodule_search_locations = [path]
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        return mod

    @classmethod
    def _import_plugin(cls, name, plugin_dir, entry_path):
        mod_name = f'plugins.{name}'
        parent = cls._register_pkg('plugins', os.path.dirname(plugin_dir))
        pkg = cls._register_pkg(mod_name, plugin_dir)
        subs = []
        with os.scandir(plugin_dir) as it:
            for e in it:
                if e.is_dir() and not e.name.startswith(('_', '.')):
                    sub = cls._register_pkg(f'{mod_name}.{e.name}', e.path)
                    setattr(pkg, e.name, sub)
                    subs.append((e.name, sub))
        spec = importlib.util.spec_from_file_location(mod_name, entry_path, submodule_search_locations=[plugin_dir])
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        setattr(parent, name, module)
        for s, sub in subs:
            setattr(module, s, sub)
        spec.loader.exec_module(module)
        return module


def _finalize_plugin(
    name,
    plugin_dir,
    module,
    ctx,
    handlers,
    on_load,
    on_unload,
    interceptors,
    start,
    *,
    is_large=False,
    error='',
):
    plugin = PluginInfo(name, plugin_dir)
    plugin.module, plugin.ctx = module, ctx
    plugin.handlers, plugin.on_load_funcs = handlers, on_load
    plugin.on_unload_funcs, plugin.interceptors = on_unload, interceptors
    plugin.is_large, plugin.load_time = is_large, time.time() - start
    plugin.meta = _read_plugin_meta(module)
    if error:
        plugin.error = error
    _ctx_mod.ctx = None
    return plugin
