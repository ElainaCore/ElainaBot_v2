"""文件监视 (代码变更自动热重载) — PluginManager 的 Mixin"""

import asyncio
import contextlib
import os

from core.base.logger import FRAMEWORK, PLUGIN, get_logger, report_error

log = get_logger(FRAMEWORK, '插件管理')


class _WatcherMixin:
    """文件变更监视 + 自动热重载"""

    def _iter_py_mtimes(self, pdir):
        """单次 scandir 遍历, 直接复用目录项的 stat, 减少磁盘系统调用"""
        try:
            with os.scandir(pdir) as it:
                entries = list(it)
        except (FileNotFoundError, NotADirectoryError):
            return
        for e in entries:
            with contextlib.suppress(FileNotFoundError, NotADirectoryError):
                if e.is_dir(follow_symlinks=False):
                    yield from self._iter_py_mtimes(e.path)
                elif e.name.endswith('.py') and not e.name.startswith('_'):
                    stat = e.stat()
                    yield e.path, (stat.st_mtime_ns, stat.st_size)

    def _source_snapshot(self, pdir):
        return dict(self._iter_py_mtimes(pdir))

    def _detect_changed_plugins(self):
        """后台线程只读快照。加载器持锁后再校验目标是否仍受监视。"""
        changed = {}
        for name, previous in self._watched_sources.copy().items():
            try:
                if self._source_snapshot(os.path.join(self._dir, name)) != previous:
                    changed[name] = previous
            except OSError as exc:
                log.debug(f'插件 [{name}] 源文件扫描失败: {exc}')
        return changed

    async def _reload_changed_plugins(self):
        changed = await asyncio.to_thread(self._detect_changed_plugins)
        for name, previous in changed.items():
            try:
                await self.reload(name, _observed=previous)
            except Exception as e:
                report_error(PLUGIN, name, e)

    async def _watcher_loop(self):
        while self._watcher_running:
            try:
                await asyncio.sleep(2)
                await self._reload_changed_plugins()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.debug(f'插件监视异常: {e}')

    def start_watcher(self):
        if self._watcher_task and not self._watcher_task.done():
            return
        self._watcher_running = True
        self._watcher_task = asyncio.ensure_future(self._watcher_loop())
        log.info('📡 插件文件监视已启动')

    def stop_watcher(self):
        self._watcher_running = False
        if self._watcher_task and not self._watcher_task.done():
            self._watcher_task.cancel()
            self._watcher_task = None
