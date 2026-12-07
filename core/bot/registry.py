"""多机器人注册表 — 实例管理 / 启动 / 同步 / 热重载"""

import asyncio
import logging

from core.base.config import cfg
from core.base.logger import SYSTEM, report_error
from core.base.tasks import spawn
from core.bot.instance import BotInstance, check_stop_results
from core.module.connection_status import ConnectionStatusManager
from core.network.access import DEFAULT_API_VERSION
from core.network.websocket import WSClient
from core.plugin.bot_scope import bot_is_visible, current_allowed_bots

log = logging.getLogger('ElainaBot.registry')


class BotRegistry:
    """管理多个 BotInstance 的生命周期和配置热重载"""

    def __init__(self, log_base: str, on_event=None, push_web_log=None, media_dir='', *, on_event_received=None, connection_status=None):
        self._bots: dict[str, BotInstance] = {}
        self._stopping: dict[str, BotInstance] = {}  # 尚未完成停止的实例，保留其刷盘队列以便重试。
        self._lifecycle_lock = asyncio.Lock()
        self._closing = False
        self._log_base = log_base
        self._on_event = on_event
        self._on_event_received = on_event_received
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
            if self._media_dir:
                instance.sender.bind_instance(media_dir=self._media_dir)
            if self._sender_log_cb:
                instance.sender._web_log_cb = self._sender_log_cb
            self._bots[appid] = instance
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

    def _create_ws_client(self, appid, bot, ws_cfg):
        identify_cfg = ws_cfg.get('identify', {}) or {}
        return WSClient(
            appid=appid,
            token_manager=bot.token_manager,
            on_event=self._on_event,
            on_event_received=self._on_event_received,
            connection_status=self._connection_status,
            bot_generation=getattr(bot, 'bot_generation', None),
            ack_interaction=bot.sender.ack_interaction,
            reconnect_interval=ws_cfg.get('reconnect_interval', 5),
            max_reconnects=ws_cfg.get('max_reconnects', -1),
            custom_url=ws_cfg.get('custom_url', ''),
            client_name=str(identify_cfg.get('name', '') or ''),
            subscribe_channel_events=ws_cfg.get('subscribe_channel_events', False),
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

    async def _stop_one(self, appid):
        if appid not in self._stopping:
            self._stopping[appid] = self._bots.pop(appid)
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

        bot.bot_cfg = new_cfg
        bot.owner_ids = new_cfg.get('owner_ids', [])
        bot.robot_qq = str(new_cfg.get('robot_qq', ''))

        ws_cfg = new_cfg.get('websocket', {})
        subscribe_channel_events = bool(ws_cfg.get('subscribe_channel_events', False))
        ws_setting_changed = bool(bot.ws_client) and bot.ws_client._subscribe_channel_events != subscribe_channel_events
        if ws_cfg.get('enabled') and not bot.ws_client:
            bot.ws_client = self._create_ws_client(appid, bot, ws_cfg)
            spawn(bot.ws_client.connect())
        elif ws_cfg.get('enabled') and ws_setting_changed:
            await bot.ws_client.close()
            bot.ws_client = self._create_ws_client(appid, bot, ws_cfg)
            spawn(bot.ws_client.connect())
        elif not ws_cfg.get('enabled') and bot.ws_client:
            await bot.ws_client.close()
            bot.ws_client = None

    # ---------- 关闭 ----------

    async def shutdown(self):
        self._closing = True
        async with self._lifecycle_lock:
            appids = tuple(self._bots.keys() | self._stopping.keys())
            results = await asyncio.gather(*(self._stop_one(appid) for appid in appids), return_exceptions=True)
            check_stop_results('机器人注册表', appids, results)
