"""多机器人注册表 — 实例管理 / 启动 / 同步 / 热重载"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from core.base.config import cfg
from core.base.logger import SYSTEM, report_error
from core.base.tasks import spawn
from core.bot.instance import BotInstance, check_stop_results
from core.module.connection_status import ConnectionStatusManager
from core.network.access import DEFAULT_API_VERSION
from core.network.websocket import WSClient, websocket_options
from core.plugin.bot_scope import bot_is_visible, current_allowed_bots
from core.server.webhook import WebhookHandler

log = logging.getLogger('ElainaBot.registry')
_HOT_STOP_WORK_TIMEOUT = 5


class BotRegistry:
    """管理多个 BotInstance 的生命周期和配置热重载"""

    def __init__(self, log_base: str, on_event=None, push_web_log=None, media_dir='', *, on_event_received=None, connection_status=None,
                 recover_tracking=None, finish_tracking=None, plugin_manager=None):
        self._bots: dict[str, BotInstance] = {}
        self._stopping: dict[str, BotInstance] = {}  # 尚未完成停止的实例，保留其刷盘队列以便重试。
        # 已排空的机器人仍需在关闭日志服务之前提交的追踪任务。
        self._tracking_flushes: dict[str, Callable[[], Awaitable[None]]] = {}
        self._lifecycle_lock = asyncio.Lock()
        self._closing = False
        self._log_base = log_base
        self._on_event = on_event
        self._on_event_received = on_event_received
        self._recover_tracking = recover_tracking
        self._finish_tracking = finish_tracking
        self._plugin_manager = plugin_manager
        self.webhook = WebhookHandler(self, on_event, on_event_received=on_event_received)
        self._connection_status = connection_status if connection_status is not None else ConnectionStatusManager()
        self._push_web_log = push_web_log or (lambda t, e: None)
        self._media_dir = media_dir
        self._loop = None
        self._sender_log_cb = None

    @property
    def bots(self):
        allowed = current_allowed_bots()
        if allowed is None:
            return self._bots.copy()
        return {appid: bot for appid, bot in self._bots.items() if appid in allowed}

    def get(self, appid):
        appid = str(appid)
        if not bot_is_visible(appid):
            return None
        return self._bots.get(appid)

    def __iter__(self):
        allowed = current_allowed_bots()
        if allowed is None:
            return iter(self._bots.values())
        return (bot for appid, bot in self._bots.items() if appid in allowed)

    def __len__(self):
        allowed = current_allowed_bots()
        return len(self._bots) if allowed is None else len(self._bots.keys() & allowed)

    # ---------- 启动 ----------

    async def start_all(self):
        """启动所有有效且启用的机器人"""
        self._loop = asyncio.get_running_loop()
        async with self._lifecycle_lock:
            if not self._closing:
                await self._start_all_locked()

    async def _start_all_locked(self):
        bot_configs = cfg.get_bot_configs()
        valid = {str(b['appid']): b for b in bot_configs if b.get('appid') and b.get('secret')}
        if not valid:
            log.warning('未配置有效的机器人')
            return
        enabled = [b for b in valid.values() if b.get('enabled', True)]
        disabled = [b for b in valid.values() if not b.get('enabled', True)]
        for b in disabled:
            log.info(f'机器人 {b["appid"]} 已关闭, 跳过启动')
        if not enabled:
            log.warning('所有机器人均已关闭')
            return
        running = self._bots.keys() | self._stopping.keys()
        tasks = [self._start_one(bc) for bc in enabled if str(bc['appid']) not in running]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        count = sum(1 for r in results if r is not None and not isinstance(r, Exception))
        log.info(f'已启动 {count} 个机器人')

    async def _start_one(self, bot_cfg):
        appid = str(bot_cfg['appid'])
        instance = None
        try:
            if self._loop is None:
                self._loop = asyncio.get_running_loop()
            instance = BotInstance(bot_cfg, self._log_base, connection_status=self._connection_status)
            await instance.start(self._on_event, on_event_received=self._on_event_received)
            if self._recover_tracking:
                await self._recover_tracking(instance)
            if self._media_dir:
                instance.sender.bind_instance(media_dir=self._media_dir)
            if self._sender_log_cb:
                instance.sender._web_log_cb = self._sender_log_cb
            self._bots[appid] = instance
            self.webhook.activate(appid)
            if self._plugin_manager is not None:
                self._plugin_manager.activate_dispatch(appid, instance.sender)
            if instance.ws_client:
                spawn(instance.ws_client.connect())
            return instance
        except (Exception, asyncio.CancelledError) as e:
            if isinstance(e, Exception):
                report_error(SYSTEM, '启动器', e, context={'appid': appid})
            if instance is not None:
                self._bots.pop(appid, None)
                self._stopping[appid] = instance
                await instance.stop(reason='start_failed')
                self._stopping.pop(appid)
            if isinstance(e, asyncio.CancelledError):
                raise
            return None

    def _create_ws_client(self, appid, bot, options):
        return WSClient(
            appid=appid,
            token_manager=bot.token_manager,
            on_event=self._on_event,
            on_event_received=self._on_event_received,
            connection_status=self._connection_status,
            bot_generation=getattr(bot, 'bot_generation', None),
            ack_interaction=bot.sender.ack_interaction,
            **options,
        )

    # ---------- 热重载 ----------

    def on_config_change(self, data):
        """bot.yaml 变更回调"""
        loop = self._loop
        if loop is not None and loop.is_running() and not self._closing:
            loop.call_soon_threadsafe(lambda: spawn(self._sync_background()))

    async def _sync_background(self):
        try:
            await self._sync()
        except Exception as exc:
            log.error(f'同步机器人配置失败: {exc}')

    async def _sync(self, *, report_appid=None):
        """同步 bot 配置与实际运行状态"""
        task = asyncio.current_task()
        if self.webhook.owns_task(task) or (self._plugin_manager is not None and self._plugin_manager.owns_dispatch_task(task)) or any(
            client.owns_dispatch_task(task) for bot in self._bots.values()
            if isinstance(client := getattr(bot, 'ws_client', None), WSClient)
        ):
            # 回调不能等待自身被排空。新的管理任务将按相同配置同步，并保留关停宽限期。
            spawn(self._sync_background())
            if report_appid is not None:
                raise RuntimeError('机器人配置已排入后台同步，当前事件回调结束后可查看状态')
            return
        async with self._lifecycle_lock:
            if self._closing:
                if report_appid is not None:
                    raise RuntimeError('框架正在关闭')
                return
            failures = await self._sync_locked()
            if report_appid is not None:
                if report_appid in failures:
                    raise RuntimeError(f'{report_appid}: {failures[report_appid]}')
            elif failures:
                raise RuntimeError('；'.join(f'{appid}: {error}' for appid, error in failures.items()))

    async def _drain_one(self, appid):
        """完成事件、插件调用与追踪后移交实例，尚未关闭数据库。"""
        if appid not in self._stopping:
            await self.webhook.drain(appid, retire=True)
            bot = self._bots[appid]
            if bot.ws_client:
                await bot.ws_client.drain_and_close()
                bot.ws_client = None
            if self._plugin_manager is not None:
                self._plugin_manager.retire_dispatch(appid, bot.sender)
            if self._finish_tracking:
                # 热停用不能一直占用注册表锁；超时后保留实例和追踪队列，供后续同步重试。
                deadline = asyncio.timeout(None if self._closing else _HOT_STOP_WORK_TIMEOUT)
                try:
                    async with deadline:
                        flush = await self._finish_tracking(bot)
                        if flush is not None:
                            self._tracking_flushes[appid] = flush
                except TimeoutError as exc:
                    if not deadline.expired():
                        raise
                    raise RuntimeError(f'{appid} 后台任务尚未排空，已保留机器人资源，可重试停用') from exc
            elif self._plugin_manager is not None:
                await self._plugin_manager.wait_for_sync_handlers(appid)
            self._stopping[appid] = self._bots.pop(appid)

    async def _stop_one(self, appid):
        await self._drain_one(appid)
        flush = self._tracking_flushes.get(appid)
        if flush is not None:
            await flush()
            del self._tracking_flushes[appid]
        await self._stopping[appid].stop()
        self._stopping.pop(appid)

    async def _sync_locked(self):
        failures = {}
        for appid in tuple(self._stopping):
            try:
                await self._stop_one(appid)
            except Exception as exc:
                failures[appid] = str(exc)
        valid = {str(b['appid']): b for b in cfg.get_bot_configs() if b.get('appid') and b.get('secret')}
        current = set(self._bots)
        target = {aid for aid, b in valid.items() if b.get('enabled', True)}

        log.debug(f'_sync: to_add={target - current}, to_remove={current - target}')

        # 移除
        for appid in current - target:
            try:
                bot = self._bots[appid]
                await self._stop_one(appid)
                bc = valid.get(appid)
                if bc and not bc.get('enabled', True):
                    self._push_web_log('framework', {'content': f'热重载: {bot.name} ({appid}) 已关闭'})
                else:
                    self._push_web_log('framework', {'content': f'热重载: {bot.name} ({appid}) 已移除'})
            except Exception as e:
                log.error(f'停止机器人 {appid} 失败: {e}')
                failures[appid] = str(e)

        # 新增
        for appid in target - current - self._stopping.keys():
            try:
                inst = await self._start_one(valid[appid])
                if inst:
                    self._push_web_log('framework', {'content': f'热重载: {inst.name} ({appid}) 已启动'})
                else:
                    failures[appid] = '启动失败'
                    log.warning(f'启动机器人 {appid} 返回 None')
                    self._push_web_log('framework', {'content': f'热重载: {appid} 启动失败'})
            except Exception as e:
                failures[appid] = str(e)
                log.error(f'启动机器人 {appid} 异常: {e}')
                self._push_web_log('framework', {'content': f'热重载: {appid} 启动异常: {e}'})

        # 更新
        for appid in current & target:
            try:
                await self._update_one(appid, valid[appid])
            except Exception as exc:
                failures[appid] = str(exc)
                log.error(f'更新机器人 {appid} 失败: {exc}')
        return failures

    async def _update_one(self, appid, new_cfg):
        bot = self._bots[appid]
        new_secret = str(new_cfg.get('secret', ''))
        new_api_version = str(new_cfg.get('api_version', DEFAULT_API_VERSION) or DEFAULT_API_VERSION).strip().lower()
        new_api_base = str(new_cfg.get('api_base', '') or '').rstrip('/')
        old_api_base = str(bot.bot_cfg.get('api_base', '') or '').rstrip('/')

        if (
            new_secret != bot.secret
            or new_api_version != bot.token_manager.api_version
            or new_api_base != old_api_base
        ):
            await self._stop_one(appid)
            inst = await self._start_one(new_cfg)
            if not inst:
                raise RuntimeError('重新连接失败')
            self._push_web_log('framework', {'content': f'热重载: {inst.name} ({appid}) 凭据或接口已更新, 重新连接'})
            return

        await bot.log_service.configure_subscriptions(new_cfg.get('subscribe'))
        bot.bot_cfg = new_cfg
        bot.owner_ids = new_cfg.get('owner_ids', [])
        bot.robot_qq = str(new_cfg.get('robot_qq', ''))

        ws_cfg = new_cfg.get('websocket', {})
        if ws_cfg.get('enabled'):
            options = websocket_options(ws_cfg)
            if not bot.ws_client or not bot.ws_client.uses_options(options):
                if bot.ws_client:
                    await bot.ws_client.drain_and_close()
                    bot.ws_client = None
                bot.ws_client = self._create_ws_client(appid, bot, options)
                spawn(bot.ws_client.connect())
        elif bot.ws_client:
            await bot.ws_client.drain_and_close()
            bot.ws_client = None
        # 停用可能在任一排空阶段失败，重新启用的仍是同一个机器人实例。
        self.webhook.activate(appid)
        if self._plugin_manager is not None:
            self._plugin_manager.activate_dispatch(appid, bot.sender)

    # ---------- 关闭 ----------

    async def stop_receiving(self):
        """先关闭两种入口，保留各机器人发送器和数据库供追踪 worker 排空。"""
        self._closing = True
        async with self._lifecycle_lock:
            async def stop_ws(bot):
                if bot.ws_client:
                    await bot.ws_client.drain_and_close()
                    bot.ws_client = None

            drains = {'Webhook': self.webhook.drain()}
            drains.update((f'{appid} WebSocket', stop_ws(bot)) for appid, bot in self._bots.items() if bot.ws_client)
            results = await asyncio.gather(*drains.values(), return_exceptions=True)
            check_stop_results('事件入口', drains, results)

    async def drain_work(self):
        """停机时先排空所有机器人，持久化失败只需重试已移交的实例。"""
        self._closing = True
        async with self._lifecycle_lock:
            appids = tuple(self._bots)
            results = await asyncio.gather(*(self._drain_one(appid) for appid in appids), return_exceptions=True)
            check_stop_results('机器人工作', appids, results)

    async def shutdown(self, *, drained_only=False):
        self._closing = True
        async with self._lifecycle_lock:
            appids = tuple(self._stopping) if drained_only else tuple(self._bots.keys() | self._stopping.keys())
            results = await asyncio.gather(*(self._stop_one(appid) for appid in appids), return_exceptions=True)
            check_stop_results('机器人注册表', appids, results)
