#!/usr/bin/env python
"""单机器人实例 — Token / Sender / WS / LogService 管理"""

import asyncio
from uuid import uuid4

from core.base.config import cfg
from core.base.logger import FRAMEWORK, get_logger
from core.message.sender import MessageSender
from core.module.connection_status import ConnectionStatusManager
from core.network.access import DEFAULT_API_VERSION, TokenManager
from core.network.websocket import WSClient
from core.storage._base import PendingLogWritesError
from core.storage.log import LogService


def check_stop_results(label, resources, results):
    failures = {name: result for name, result in zip(resources, results, strict=True) if isinstance(result, BaseException)}
    if failures:
        details = '；'.join(f'{name}: {error}' for name, error in failures.items())
        message = f'{label}停止失败: {details}'
        get_logger(FRAMEWORK, label).error(message)
        if any(isinstance(error, PendingLogWritesError) for error in failures.values()):
            raise PendingLogWritesError(message)
        raise RuntimeError(message)


class BotInstance:
    """单个机器人实例"""

    __slots__ = (
        'appid',
        'bot_generation',
        'connection_status',
        '_webhook_status',
        'name',
        'secret',
        'bot_cfg',
        'token_manager',
        'sender',
        'ws_client',
        'log_service',
        'bot_id',
        'avatar_url',
        'union_openid',
        'robot_qq',
        'owner_ids',
    )

    def __init__(self, bot_cfg, base_log_dir, *, connection_status=None):
        self.bot_cfg = bot_cfg
        self.appid = str(bot_cfg['appid'])
        self.bot_generation = uuid4().hex
        self.connection_status = connection_status if connection_status is not None else ConnectionStatusManager()
        self.name = self.appid
        self.secret = str(bot_cfg['secret'])

        self.token_manager = TokenManager(
            self.appid,
            self.secret,
            api_base=bot_cfg.get('api_base', ''),
            api_version=bot_cfg.get('api_version', DEFAULT_API_VERSION),
        )
        self.sender = MessageSender(self.token_manager)

        # 日志服务
        log_cfg = cfg.get('settings', 'logging') or {}
        self.log_service = LogService(
            base_dir=base_log_dir,
            appid=self.appid,
            wal_mode=log_cfg.get('wal_mode', True),
            insert_interval=log_cfg.get('insert_interval', 2),
            batch_size=log_cfg.get('batch_size', 0),
            retention_days=log_cfg.get('retention_days', 5),
        )

        self.robot_qq = str(bot_cfg.get('robot_qq', ''))
        self.owner_ids = bot_cfg.get('owner_ids', [])

        self.ws_client = None
        self.bot_id = ''
        self.avatar_url = ''
        self.union_openid = ''
        self._webhook_status = self.connection_status._register(self.appid, 'webhook', bot_generation=self.bot_generation)

    async def start(self, on_event, *, on_event_received=None):
        """启动机器人: Token + 日志 + WS(可选)"""
        bot_log = get_logger(FRAMEWORK, self.name)
        bot_log.info(f'正在启动 (appid={self.appid})')

        await self.token_manager.ensure_token()
        await self.token_manager.start_auto_refresh()

        # 获取昵称 + 启动日志服务
        await asyncio.gather(self._fetch_bot_name(), self.log_service.start())
        self.sender.bind_instance(log_service=self.log_service, bot_name=self.name, bot_qq=self.robot_qq)

        ws_cfg = self.bot_cfg.get('websocket', {})
        if ws_cfg.get('enabled', False):
            identify_cfg = ws_cfg.get('identify', {}) or {}
            self.ws_client = WSClient(
                appid=self.appid,
                token_manager=self.token_manager,
                on_event=on_event,
                on_event_received=on_event_received,
                connection_status=self.connection_status,
                bot_generation=self.bot_generation,
                ack_interaction=self.sender.ack_interaction,
                reconnect_interval=ws_cfg.get('reconnect_interval', 5),
                max_reconnects=ws_cfg.get('max_reconnects', -1),
                custom_url=ws_cfg.get('custom_url', ''),
                client_name=str(identify_cfg.get('name', '') or ''),
                subscribe_channel_events=ws_cfg.get('subscribe_channel_events', False),
            )

        self._webhook_status.publish('unknown', reason='http_callback')
        api_info = f', API={self.token_manager.api_base}'
        bot_log.info(f'✅ 启动完成 (WS={"启用" if self.ws_client else "禁用"}{api_info})')

    async def _fetch_bot_name(self):
        """通过 GET /users/@me 获取机器人昵称"""
        try:
            token = await self.token_manager.get_token()
            client = await self.token_manager.get_client()
            resp = await client.get('/users/@me', headers={'Authorization': f'QQBot {token}'})
            if resp.status_code == 200:
                data = resp.json()
                name = data.get('username', '')
                self.bot_id = data.get('id', '')
                self.avatar_url = data.get('avatar', '')
                self.union_openid = data.get('union_openid', '')
                if name:
                    self.name = name
                    get_logger(FRAMEWORK, name).info(f'机器人昵称: {name}')
                    return
            get_logger(FRAMEWORK, self.appid).warning('获取机器人昵称失败, 使用 appid 代替')
        except Exception as e:
            get_logger(FRAMEWORK, self.appid).warning(f'获取机器人昵称异常: {e}, 使用 appid 代替')

    def observe_webhook(self, sequence):
        """HTTP 接收没有可证明的会话或补发结束边界。"""
        source = self._webhook_status
        source.update_context(receive_index=source.context.receive_index + 1, sequence=sequence if type(sequence) is int else None)
        return source.context

    async def stop(self, *, reason='local_stop'):
        """停止机器人"""
        self._webhook_status.publish('stopped', reason=reason)
        tasks = {
            '日志服务': self.log_service.shutdown(),
            '消息发送': self.sender.close(),
            '令牌服务': self.token_manager.close(),
        }
        if self.ws_client:
            tasks['WebSocket'] = self.ws_client.close(reason=reason)
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)
        check_stop_results(self.appid, tasks, results)
        get_logger(FRAMEWORK, self.name).info('已停止')
