#!/usr/bin/env python
"""Token 管理器 — 异步, 每个机器人独立维护 access_token, 自动续期"""

import asyncio
import logging
import time

from core.base.retry import ExponentialBackoff
from core.network.api_errors import (
    MAX_QQ_RETRIES,
    QQRetries,
    clean_for_log,
    is_qq_server_error,
    qq_error_code,
    qq_request_url,
    qq_response_ok,
    qq_retry_delay,
    read_qq_json,
    report_api_error,
)
from core.network.http_compat import AsyncHttpClient

logger = logging.getLogger('ElainaBot.access')

API_VERSION_NEW = 'new'
API_VERSION_OLD = 'old'
DEFAULT_API_VERSION = API_VERSION_NEW
_API_HOSTS = {
    API_VERSION_NEW: ('https://api.bot.qq.com', 'https://api.bot.qq.com'),
    API_VERSION_OLD: ('https://api.sgroup.qq.com', 'https://bots.qq.com'),
}

_REFRESH_BUFFER = 60  # 提前刷新秒数
_MAX_RETRIES = MAX_QQ_RETRIES + 1  # 含首次获取凭证


class _TokenRejectedError(RuntimeError):
    """平台拒绝凭证请求时停止本轮后台续期。"""


class TokenManager:
    """单个机器人的 Token 管理器 (异步)"""

    __slots__ = (
        'appid',
        'secret',
        '_token',
        '_expires_at',
        '_lock',
        '_client',
        '_refresh_task',
        '_closed',
        '_api_base',
        '_api_version',
        '_access_token_url',
        '_api_error_handler',
    )

    def __init__(self, appid, secret, *, api_base='', api_version=DEFAULT_API_VERSION):
        self.appid = str(appid)
        self.secret = str(secret)
        self._api_version = str(api_version or DEFAULT_API_VERSION).strip().lower()
        if self._api_version not in _API_HOSTS:
            raise ValueError(f'无效的 api_version: {api_version!r} (可选: {", ".join(_API_HOSTS)})')
        openapi_host, token_host = _API_HOSTS[self._api_version]
        self._api_base = str(api_base or openapi_host).rstrip('/')
        self._access_token_url = f'{token_host}/app/getAppAccessToken'
        self._api_error_handler = None
        # 提前校验: secret 为空或含未解析占位符时立即报错
        if not self.secret or '${' in self.secret:
            raise ValueError(
                f'Bot secret 无效 (appid={self.appid}): '
                f'{"未设置 (请通过 Web 面板配置 appid 和 secret)" if not self.secret else f"含未解析的占位符: {self.secret}"}'
            )
        self._token = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()
        self._client = None  # 延迟创建 AsyncHttpClient
        self._refresh_task = None
        self._closed = False

    @property
    def api_base(self):
        return self._api_base

    @property
    def api_version(self):
        return self._api_version

    @property
    def authorization(self):
        """返回 Authorization 头值"""
        return f'QQBot {self._token}' if self._token else ''

    async def get_token(self):
        """获取当前有效 token, 过期自动刷新"""
        if self._is_valid():
            return self._token
        async with self._lock:
            if self._is_valid():
                return self._token
            await self._refresh()
            return self._token

    async def ensure_token(self):
        """确保已获取 token"""
        await self.get_token()

    async def refresh_token(self):
        """并发请求遇到同一过期凭证时，共享锁内的刷新结果。"""
        old_token = self._token
        async with self._lock:
            if self._token == old_token or not self._is_valid():
                await self._refresh()

    def _is_valid(self):
        return self._token and time.time() < self._expires_at - _REFRESH_BUFFER

    def bind_api_error_handler(self, handler):
        self._api_error_handler = handler

    async def _on_direct_response(self, method, endpoint, response, request):
        """通过 get_client() 直接调用接口时也处理业务错误。"""
        if self._api_error_handler is None or qq_request_url(endpoint, self._api_base) is None:
            return
        if b'err_code' not in response.content:
            return
        try:
            data = response.json()
        except (ValueError, RecursionError):
            return
        if qq_error_code(data):
            report_api_error(method, str(endpoint), data, appid=self.appid, status=response.status_code)
            await self._api_error_handler(endpoint, data, **request)

    async def get_client(self):
        """获取 HTTP 客户端 (延迟创建, Sender 共享此实例)"""
        if self._client is None or self._client.is_closed:
            self._client = AsyncHttpClient(base_url=self._api_base, timeout=30.0, on_response=self._on_direct_response)
        return self._client

    _ensure_client = get_client  # 内部兼容

    async def get_bot_profile(self):
        """启动和面板绑定共用的机器人资料请求。"""
        ok, data = await self.get_api_resource('/users/@me', required='username')
        return data if ok else {}

    async def get_api_resource(self, endpoint, *, required):
        """机器人资料和网关发现均在消息发送器之外使用。"""
        client = await self.get_client()
        options = {'_managed': True} if isinstance(client, AsyncHttpClient) else {}
        retries = QQRetries()
        while True:
            token = await self.get_token()
            response = await client.get(endpoint, headers={'Authorization': f'QQBot {token}'}, **options)
            try:
                data = read_qq_json(response, 'GET', endpoint, self.appid, required=required)
            except (ValueError, RecursionError):
                return False, {}
            if qq_response_ok(response.status_code, data, required=required):
                return True, data
            if not await retries.after_error(self, token, qq_error_code(data)):
                if self._api_error_handler is not None:
                    await self._api_error_handler(endpoint, data)
                return False, data

    async def _refresh(self):
        payload = {'appId': self.appid, 'clientSecret': self.secret}
        client = await self._ensure_client()
        options = {'_managed': True} if isinstance(client, AsyncHttpClient) else {}
        last_error = None
        for i in range(_MAX_RETRIES):
            status = 0
            try:
                resp = await client.post(self._access_token_url, json=payload, timeout=10, **options)
                status = resp.status_code
                data = read_qq_json(resp, 'POST', self._access_token_url, self.appid, required='access_token')
                if qq_response_ok(status, data, required='access_token'):
                    expires_at = time.time() + int(data.get('expires_in', 7200))
                    self._token = data['access_token']
                    self._expires_at = expires_at
                    logger.info(f'[{self.appid}] Token 已刷新, 有效期 {data.get("expires_in", "?")}s')
                    return
                last_error = f'HTTP {status}: {clean_for_log(data)}'
                code = qq_error_code(data)
                if not is_qq_server_error(code):
                    # 网关短暂故障或空响应不能永久关闭后台续期。
                    if code > 0 or status in (400, 401, 403):
                        raise _TokenRejectedError(f'Token 获取失败 (appid={self.appid}): {last_error}')
                    if not 500 <= status < 600:
                        break
            except _TokenRejectedError:
                raise
            except (ValueError, TypeError, RecursionError) as e:
                last_error = str(e)
                if not 500 <= status < 600:
                    break
            except Exception as e:
                last_error = str(e)
            if i + 1 < _MAX_RETRIES:
                await asyncio.sleep(qq_retry_delay(i))
        logger.error(f'[{self.appid}] Token 获取失败: {last_error}')
        raise RuntimeError(f'Token 获取失败 (appid={self.appid}): {last_error}')

    async def start_auto_refresh(self):
        """启动后台自动刷新"""
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_task = asyncio.create_task(self._auto_refresh_loop())

    async def _auto_refresh_loop(self):
        retry = ExponentialBackoff(30)
        wait = 30
        while not self._closed:
            try:
                ttl = self._expires_at - time.time()
                await asyncio.sleep(max(ttl - _REFRESH_BUFFER, wait))
                if self._closed:
                    break
                # 睡眠期间业务请求可能已经换过凭证，锁内再次检查有效期。
                await self.get_token()
            except asyncio.CancelledError:
                raise
            except _TokenRejectedError as e:
                logger.error(f'[{self.appid}] 平台拒绝了凭证请求，停止自动刷新: {e}')
                break
            except Exception as e:
                wait = retry.next_delay()
                logger.warning(f'[{self.appid}] 自动刷新异常，{wait} 秒后重试: {e}')
            else:
                retry.reset()
                wait = 30

    async def close(self):
        self._closed = True
        if self._refresh_task and not self._refresh_task.done():
            self._refresh_task.cancel()
            await asyncio.gather(self._refresh_task, return_exceptions=True)
        if self._client and not self._client.is_closed:
            await self._client.aclose()
