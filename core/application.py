"""Application — 顶层编排, 组合所有子系统"""

import asyncio
import contextlib
import gc
import logging
import os
import subprocess
import sys
from collections.abc import Callable

from core.base.config import cfg
from core.base.logger import SYSTEM, get_logger
from core.base.logger import setup as setup_logger
from core.base.restart import stop_child_processes
from core.bot.event import EventHandlerMixin
from core.bot.registry import BotRegistry
from core.message.silk import shutdown_pool
from core.module.hook import HookManager
from core.module.manager import ModuleManager
from core.plugin.bot_scope import PluginContextExecutor
from core.plugin.manager import PluginManager
from core.server.http_server import HttpServer
from core.services.auto_update import AutoUpdateService
from core.services.config_watcher import ConfigWatcherService
from core.services.group_info_refresh import GroupInfoRefreshService
from core.services.health_watch import HealthWatchService
from core.services.media_cleanup import MediaCleanupService
from core.services.scheduler import RestartScheduler
from core.storage._base import PendingLogWritesError
from core.storage.dau import DAUService
from core.storage.log import SharedLogService
from core.storage.statistics import StatisticsService

log = get_logger(SYSTEM, '启动器')


def _tune_gc():
    """调整回收频率，让启动时加载的插件在热重载后也能被回收。"""
    gc.collect()
    # 高峰期会快速产生 Future/Event 等循环引用。取中间阈值，降低长暂停，
    # 同时避免过低阈值造成 GC 过于频繁、推高常态 CPU。
    gc.set_threshold(10000, 15, 15)
    log.info(f'GC 已调优: 阈值 {gc.get_threshold()}')


def _tune_rlimit():
    """提升 fd 软上限至硬上限: 默认 1024 在消息高峰 (连接池+临时文件) 下极易耗尽, 触发 Errno 24"""
    try:
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft < hard:
            resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
            log.info(f'fd 上限已提升: {soft} -> {hard}')
    except (ImportError, ValueError, OSError):
        pass  # Windows / 无权限


def _tune_malloc():
    """调优 glibc malloc: 限制 arena, 降低碎片 (进程级)"""
    try:
        import ctypes

        libc = ctypes.CDLL('libc.so.6')
        libc.mallopt(-8, 2)  # M_ARENA_MAX: 2
        libc.mallopt(-1, 128 * 1024)  # M_TRIM_THRESHOLD: 128KB
        log.info('glibc malloc 已调优 (arena_max=2, trim=128K)')
    except Exception:
        pass  # Windows / musl


_tune_malloc()
_tune_rlimit()

# 全局应用实例 (由 start() 设置)
_app: 'Application | None' = None


def get_app() -> 'Application | None':
    """获取当前运行的 Application 实例 (线程安全)"""
    return _app


def request_restart() -> bool:
    """向当前运行的应用请求优雅重启。未启动或已停止时返回 False。"""
    app = get_app()
    return app is not None and app.request_restart()


def close_console_window():
    """关闭当前 Windows 控制台窗口。"""
    import ctypes

    hwnd = ctypes.windll.kernel32.GetConsoleWindow()
    if hwnd:
        ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)


def relaunch():
    """停止全部子进程后重新拉起框架。"""
    children = stop_child_processes()
    if children:
        log.info(f'重启前已停止子进程: {children}')
    if sys.platform == 'win32':
        subprocess.Popen(
            [sys.executable] + sys.argv,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        close_console_window()
        os._exit(0)
    os.execv(sys.executable, [sys.executable] + sys.argv)


class Application(EventHandlerMixin):
    """ElainaBot 应用入口 — 组合 BotRegistry, Plugin/Module Manager, 服务"""

    def __init__(self):
        super().__init__()
        self._base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

        # 核心组件
        self._bot_registry = None
        self._bot_config_callback = None
        self._plugin_manager: PluginManager | None = None
        self._module_manager: ModuleManager | None = None
        self._hook_manager = HookManager()
        self._shared_log: SharedLogService | None = None
        self._dau_service: DAUService | None = None
        self._statistics_service = None
        self._http_server: HttpServer | None = None

        # 服务
        self._config_watcher: ConfigWatcherService | None = None
        self._media_cleanup: MediaCleanupService | None = None
        self._auto_update: AutoUpdateService | None = None
        self._restart_scheduler: RestartScheduler | None = None
        self._health_watch: HealthWatchService | None = None
        self._group_info_refresh: GroupInfoRefreshService | None = None

        # 状态
        self._web_log_cb: Callable[[str, dict], None] | None = None
        self._log_base = ''
        self._media_dir = ''
        self._main_loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._restart_requested = False
        self._wait_for_plugin_threads = False
        self._shutdown_job: asyncio.Future[None] | None = None
        self._storage_failure: asyncio.Future[str] | None = None

        # 日志回调 (替代模块级全局列表)
        self._error_callbacks: list[Callable[[dict], None]] = []
        self._framework_callbacks: list[Callable[[dict], None]] = []

        self._init_event_state()

    # ===== 属性 =====

    @property
    def dau_service(self):
        return self._dau_service

    @property
    def statistics_service(self):
        return self._statistics_service

    @property
    def module_manager(self):
        return self._module_manager

    @property
    def web_app(self):
        """aiohttp.web.Application 实例"""
        return self._http_server.app if self._http_server else None

    @property
    def _app(self):
        return self.web_app

    @property
    def router(self):
        app = self.web_app
        return app.router if app else None

    @property
    def plugin_manager(self):
        return self._plugin_manager

    @property
    def _bots(self):
        return self._bot_registry.bots if self._bot_registry is not None else {}

    def get_bot(self, appid):
        return self._bot_registry.get(appid) if self._bot_registry is not None else None

    def _path(self, *parts):
        return os.path.join(self._base_dir, *parts)

    # ===== 启动 =====

    async def start(self):
        global _app
        if self._main_loop is not None or (self._shutdown_job is not None and not self._shutdown_job.done()):
            raise RuntimeError('应用已经启动或正在关闭')
        if self._shutdown_job is not None:
            # 嵌入方可以重用已正常关闭的 Application，新一轮需重新接收追踪任务。
            self._shutdown_job = None
            self._init_event_state()
        loop = asyncio.get_running_loop()
        loop.set_default_executor(PluginContextExecutor(thread_name_prefix='asyncio'))
        cfg.init(self._path('config'))

        from core.bot import manager

        self._main_loop = loop
        self._stop_event = stop = asyncio.Event()
        self._restart_requested = False
        _app = manager._bot_manager_ref = self
        try:
            await self._start_services()
            self._install_signal_handlers()
            with contextlib.suppress(KeyboardInterrupt, asyncio.CancelledError):
                await stop.wait()
        finally:
            stop.set()
            try:
                await self.shutdown(retry_storage=True)
            finally:
                self._stop_event = None
                self._main_loop = None
        return self._restart_requested

    async def _start_services(self):
        from core.plugin._blacklist import migrate_blacklist_config

        migrate_blacklist_config()

        fw_name = cfg.get('settings', 'web.framework_name', 'ElainaBot')
        log_level_str = cfg.get('settings', 'logging.level', 'INFO').upper()
        log_level = getattr(logging, log_level_str, logging.INFO)
        setup_logger(framework_name=fw_name, level=log_level)
        log.info(f'{"=" * 5} {fw_name} 启动中 {"=" * 5}')
        log.info(f'日志等级: {log_level_str}')

        bot_configs = cfg.get_bot_configs()
        valid_bots = [b for b in bot_configs if b.get('appid') and b.get('secret')]
        enabled_bots = [b for b in valid_bots if b.get('enabled', True)]
        disabled_bots = [b for b in valid_bots if not b.get('enabled', True)]
        if not valid_bots:
            log.warning('未配置有效的机器人, 仅启动 Web 面板')
            # 输出诊断信息: 哪个 bot 配置缺失了哪些字段
            for b in bot_configs:
                missing = []
                if not b.get('appid'):
                    missing.append('appid')
                if not b.get('secret'):
                    missing.append('secret (请通过 Web 面板配置)')
                if missing:
                    log.warning(f'  bot 配置不完整: {b.get("appid", "?")} — 缺失 {", ".join(missing)}')
        for b in disabled_bots:
            log.info(f'机器人 {b.get("appid", "?")} 已关闭, 跳过启动')

        # 2) HTTP 应用
        self._http_server = HttpServer(self, self._base_dir)
        self._http_server.init_app()

        # 3) Module 管理器
        self._module_manager = ModuleManager(self._path('modules'), self._hook_manager)
        self._module_manager.discover()
        await self._module_manager.start_enabled()

        # 4) Plugin 管理器
        self._plugin_manager = PluginManager(self._path('plugins'))
        await self._plugin_manager.load_all()
        self._plugin_manager.start_watcher()

        # 5) 日志服务
        log_base = self._path('data', cfg.get('settings', 'logging.dir', 'log'))
        log_cfg = cfg.get('settings', 'logging') or {}
        self._shared_log = SharedLogService(
            base_dir=log_base,
            chat_index_dir=self._path('data', 'web', 'message_chats'),
            wal_mode=log_cfg.get('wal_mode', True),
            insert_interval=log_cfg.get('insert_interval', 2),
            retention_days=log_cfg.get('retention_days', 5),
        )
        await self._shared_log.start()

        self._log_base = log_base
        self._media_dir = self._path('data', 'media')
        os.makedirs(self._media_dir, exist_ok=True)

        # 6) Bot 注册表
        self._bot_registry = BotRegistry(
            log_base=log_base,
            on_event=self._on_event,
            on_event_received=self._prepare_event,
            recover_tracking=self._recover_bot_tracking,
            finish_tracking=self._finish_bot_work,
            plugin_manager=self._plugin_manager,
            connection_status=self._hook_manager.connection_status,
            push_web_log=self._push_web_log,
            media_dir=self._media_dir,
        )
        self._bot_registry._loop = asyncio.get_running_loop()
        if enabled_bots:
            await self._bot_registry.start_all()
        self._group_info_refresh = GroupInfoRefreshService(self, self._path('data', 'web', 'group_info_refresh.json'))
        await self._group_info_refresh.start()

        self._bot_config_callback = self._bot_registry.on_config_change
        cfg.on_change('bot', self._bot_config_callback)

        # 7) DAU 统计
        self._dau_service = DAUService(log_base)
        await self._dau_service.start()

        # 7b) 累加统计 (用户/群, 每日定时聚合到 statistics.db)
        stats_hour = cfg.get('settings', 'statistics.schedule_hour', 4)
        stats_minute = cfg.get('settings', 'statistics.schedule_minute', 0)
        self._statistics_service = StatisticsService(log_base, stats_hour, stats_minute, wal_mode=log_cfg.get('wal_mode', True))
        await self._statistics_service.start()

        # 8) 挂载 Web 面板 (bot_registry 就绪后, 才能正确绑定 sender 回调)
        self._http_server.mount_web_panel()

        # 9) HTTP 服务器
        await self._http_server.start()

        # 10) 后台服务
        self._config_watcher = ConfigWatcherService(interval=5.0)
        self._media_cleanup = MediaCleanupService(media_dir=self._media_dir, max_age_days=3, interval=3600)
        self._auto_update = AutoUpdateService(self._base_dir, self)
        self._restart_scheduler = RestartScheduler(on_restart=self.request_restart)
        self._health_watch = HealthWatchService(self)

        for svc in (self._config_watcher, self._media_cleanup, self._auto_update,
                    self._restart_scheduler, self._health_watch):
            svc.start()

        _tune_gc()

        msg = f'✅ 启动完成: {len(self._bot_registry)} 个机器人, {self._plugin_manager.handler_count} 个命令处理器'
        log.info(msg)
        self._push_web_log('framework', {'source': '启动器', 'content': msg})

    def request_restart(self) -> bool:
        """所有入口都在应用所在事件循环提交重启请求，工作线程无需等待停机。"""
        loop, stop = self._main_loop, self._stop_event
        if loop is None or stop is None or stop.is_set() or self._shutdown_job is not None:
            return False

        def restart():
            # 回调可能晚于关停或下一轮启动。只操作发起请求时的那次运行。
            if stop is self._stop_event and not stop.is_set() and self._shutdown_job is None:
                self._restart_requested = True
                stop.set()

        try:
            loop.call_soon_threadsafe(restart)
        except RuntimeError:  # 应用所属的事件循环已经关闭
            return False
        return True

    def _install_signal_handlers(self):
        """注册 SIGTERM/SIGINT 信号处理器"""
        import signal

        loop = asyncio.get_running_loop()

        def _handle(signame):
            log.info(f'收到 {signame} 信号, 触发优雅关闭')
            if self._stop_event is not None:
                self._stop_event.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                # POSIX: async-safe 注册
                loop.add_signal_handler(sig, _handle, sig.name)
            except (NotImplementedError, RuntimeError):
                # Windows 不支持 add_signal_handler, 用 signal.signal 兜底
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(sig, lambda s, f: loop.call_soon_threadsafe(_handle, signal.Signals(s).name))

    # ===== 关闭 =====

    async def shutdown(self, *, retry_storage=False):
        """同一实例只有一个停机流程。等待者取消不影响发起者，失败后可重试。"""
        job = self._shutdown_job
        if job is not None:
            failure = self._storage_failure
            if not retry_storage and failure is not None and not job.done():
                # 主流程可以继续退避重试，不要求一次性关闭的调用者无限等待。
                await asyncio.wait((job, failure), return_when=asyncio.FIRST_COMPLETED)
                if not job.done():
                    raise ExceptionGroup('关闭未完成', [PendingLogWritesError(failure.result())])
            try:
                return await asyncio.shield(job)
            except ExceptionGroup as exc:
                if not retry_storage or failure is not None or exc.split(PendingLogWritesError)[1] is not None:
                    raise
                # 原调用只尝试了一次，要求可靠退出的调用者接管剩余写入。
                return await self.shutdown(retry_storage=True)

        loop = asyncio.get_running_loop()
        self._shutdown_job = job = loop.create_future()
        self._storage_failure = loop.create_future() if retry_storage else None
        try:
            await self._shutdown_once(retry_storage)
        except BaseException as exc:
            self._shutdown_job = None
            if isinstance(exc, asyncio.CancelledError):
                job.cancel()
            else:
                job.set_exception(exc)
                job.exception()  # 没有并发等待者时，发起者仍直接接收原异常。
            raise
        else:
            job.set_result(None)
        finally:
            self._storage_failure = None

    async def _shutdown_once(self, retry_storage):
        global _app
        log.info('正在关闭...')
        self._wait_for_plugin_threads = retry_storage
        self._track_closing.set()
        if isinstance(self._module_manager, ModuleManager):
            # 先中止启用，让正在退出的 HTTP 安装请求有机会恢复旧文件。
            self._module_manager.begin_shutdown()

        if self._bot_config_callback is not None:
            cfg.off_change('bot', self._bot_config_callback)
            self._bot_config_callback = None
        if self._plugin_manager:
            self._plugin_manager.stop_watcher()

        # 停止后台服务
        for svc in (self._config_watcher, self._media_cleanup, self._auto_update,
                    self._restart_scheduler, self._health_watch):
            if svc:
                svc.stop()
        if self._group_info_refresh:
            await self._group_info_refresh.stop()

        # 先关 HTTP 服务器尽早释放监听端口, 避免重启后新进程绑定失败
        failures = []
        if self._http_server:
            try:
                await self._http_server.stop()
            except Exception as exc:
                failures.append(exc)
        if isinstance(self._bot_registry, BotRegistry):
            try:
                await self._bot_registry.stop_receiving()
            except Exception as exc:
                # 后续按机器人分别重试排空，仍未退出的入口会在停机结果中上报。
                log.warning('部分事件入口未退出，将在关闭各机器人时重试: %s', exc)
        # 已接收的事件和追踪先排空。即使没有插件，后台 worker 也应在刷盘重试前退出。
        # 只有资源关闭进入持久化重试，重试期间不重复执行卸载回调。
        has_plugins = self._plugin_manager and self._plugin_manager.plugins
        unload = self._drain_and_unload if has_plugins or self._track_queue is not None else None
        shutdown_modules = self._module_manager and self._module_manager.shutdown
        cleanup = (
            (self._dau_service and self._dau_service.stop, False),
            (self._statistics_service and self._statistics_service.stop, False),
            (unload, False),
            (self._shutdown_bots, True),
            (shutdown_modules, False),
            (self._shared_log and self._shared_log.shutdown, True),
        )
        storage_tasks = []
        for close, persistent in cleanup:
            if close is None:
                continue
            try:
                if close in (unload, shutdown_modules):
                    # 每个卸载回调单独计时，不能在插件仍使用依赖时关闭模块。
                    await close()
                elif persistent:
                    # 保留正在刷盘的任务。单个库被占用时，其他组件仍能按序开始关闭。
                    first = asyncio.create_task(close())
                    storage_tasks.append((close, first))
                    if not self._track_stopped:
                        await asyncio.wait({first}, timeout=3)
                else:
                    await asyncio.wait_for(close(), timeout=3)
            except TimeoutError as exc:
                if close in (unload, shutdown_modules):
                    failures.append(exc)
                else:
                    log.warning(f'关闭超时(3s), 跳过: {close}')
            except Exception as exc:
                failures.append(exc)

        shutdown_pool()
        results = await asyncio.gather(*(
            self._finish_persistent_shutdown(close, retry_storage, first)
            for close, first in storage_tasks
        ), return_exceptions=True)
        failures.extend(result for result in results if isinstance(result, Exception))
        for result in results:
            if isinstance(result, asyncio.CancelledError):
                raise result
        if failures:
            raise ExceptionGroup('关闭未完成', failures)
        if self._stop_event is not None:
            self._stop_event.set()
        if _app is self:
            from core.bot import manager

            _app = None
            if manager._bot_manager_ref is self:
                manager._bot_manager_ref = None
        log.info('已关闭')

    async def _finish_persistent_shutdown(self, close, retry, first):
        delay = 2
        attempt = first
        while True:
            try:
                await attempt
                return
            except PendingLogWritesError as exc:
                if not retry:
                    raise
                failure = self._storage_failure
                if failure is not None and not failure.done():
                    failure.set_result(str(exc))
                log.error(f'关闭未完成: {exc}；请检查存储与服务状态，{delay} 秒后重试')
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
            attempt = close()

    async def _finish_bot_work(self, bot):
        if self._plugin_manager:
            await self._plugin_manager.wait_for_sync_handlers(bot.appid, timeout=None if self._wait_for_plugin_threads else 5)
        return await self._finish_bot_tracking(bot)

    async def _drain_and_unload(self):
        if isinstance(self._bot_registry, BotRegistry):
            # 将原本在机器人关闭时的最后一次排空提前，成功后仍按顺序卸载插件。
            try:
                await self._bot_registry.drain_work()
            except (RuntimeError, TimeoutError) as exc:
                log.warning('部分机器人仍有事件未退出，卸载插件前重试: %s', exc)
                await self._bot_registry.drain_work()
        await self._drain_track_queue()
        if self._plugin_manager and self._plugin_manager.plugins:
            await self._plugin_manager.unload_all()

    async def _shutdown_bots(self):
        if isinstance(self._bot_registry, BotRegistry) and self._plugin_manager and self._plugin_manager.plugins:
            # 排空仍失败。仅刷写已移交的实例，保留活动入口和插件供下次停机重试。
            await self._bot_registry.shutdown(drained_only=True)
            return
        if self._bot_registry is not None:
            await self._bot_registry.shutdown()
        if not self._track_stopped:
            await self._drain_track_queue()

    async def _drain_track_queue(self):
        """所有入口排空后停止公共追踪 worker。"""
        queue = self._track_queue
        self._track_stopped = True
        if queue is not None:
            await queue.join()
            for worker in self._track_workers:
                worker.cancel()
            await asyncio.gather(*self._track_workers, return_exceptions=True)
            self._track_workers.clear()
            self._track_queue = None
        self._dedup.clear()
        self._known_users.clear()
        self._track_recent.clear()
        self._full_access_cache.clear()

    # ===== Webhook / Health (桥接到 manager 兼容) =====

    async def _handle_webhook(self, request):
        return await self._bot_registry.webhook.handle(request)

    async def _handle_health(self, request):
        from aiohttp import web

        return web.json_response(
            {
                'status': 'ok',
                'bots': len(self._bot_registry) if self._bot_registry is not None else 0,
                'plugins': self._plugin_manager.handler_count if self._plugin_manager else 0,
            }
        )

    # ===== 辅助 =====

    def _push_web_log(self, log_type: str, entry: dict):
        if self._web_log_cb:
            with contextlib.suppress(Exception):
                self._web_log_cb(log_type, entry)

    @property
    def bot_registry(self):
        return self._bot_registry

    @property
    def hook_manager(self):
        return self._hook_manager

    # ===== 日志回调 =====

    def on_error(self, callback):
        """注册错误回调"""
        self._error_callbacks.append(callback)

    def on_framework_log(self, callback):
        """注册框架日志回调"""
        self._framework_callbacks.append(callback)

    def _fire_error_callbacks(self, data):
        for cb in self._error_callbacks:
            with contextlib.suppress(Exception):
                cb(data)

    def _fire_framework_callbacks(self, data):
        for cb in self._framework_callbacks:
            with contextlib.suppress(Exception):
                cb(data)
