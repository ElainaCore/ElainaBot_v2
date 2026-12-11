"""HTTP 请求层 — Token 自动重试、API 基础方法"""

import asyncio
import random
import re

from core.base.logger import FRAMEWORK, get_logger
from core.message.response import loads_raw_response
from core.network.http_compat import HAS_HTTPX, failed_before_connect

log = get_logger(FRAMEWORK, '消息发送')

# ==================== 常量 ====================

MSG_TYPE_TEXT = 0
MSG_TYPE_MARKDOWN = 2
MSG_TYPE_ARK = 3
MSG_TYPE_MEDIA = 7
MSG_TYPE_CARD = 8


class MessageType:
    """消息类型枚举 (别名, 兼容 Enum 用法)"""

    MSG_TYPE_TEXT = MSG_TYPE_TEXT
    MSG_TYPE_MARKDOWN = MSG_TYPE_MARKDOWN
    MSG_TYPE_ARK = MSG_TYPE_ARK
    MSG_TYPE_MEDIA = MSG_TYPE_MEDIA
    MSG_TYPE_CARD = MSG_TYPE_CARD


_IGNORE_ERROR_CODES = frozenset({11293, 40054002, 40054003})
_TOKEN_EXPIRED_CODE = 11244
_MAX_MEDIA_DOWNLOAD = 100 * 1024 * 1024  # 100MB 下载上限, 防止 OOM
_NET_MAX_RETRIES = 2
_NET_RETRY_DELAY = 0.5  # 秒, 按次数线性递增
_MESSAGE_ENDPOINT = re.compile(r'/v2/(?:groups|users)/[^/?#]+/messages')
_RATE_LIMIT_CODES = frozenset({'40023001', '40034100'})
_VIOLATION_CODE = 40034006  # 消息内容违规


def _msg_seq():
    return random.randint(1000000, 9999999)


def _is_rate_limited(data):
    """判断是否接口限频或主动消息频控错误"""
    return isinstance(data, dict) and any(
        str(data.get(key, '')) in _RATE_LIMIT_CODES
        for key in ('code', 'err_code')
    )


def _is_no_friend(data):
    return isinstance(data, dict) and any(str(data.get(key, '')) == '40054004' for key in ('code', 'err_code'))


def _is_violation(data):
    """判断是否消息内容违规被拦截"""
    return isinstance(data, dict) and data.get('err_code') == _VIOLATION_CODE


def _is_retryable(e):
    """识别暂时性的超时/连接异常。"""
    lowered = f'{type(e).__name__} {e}'.lower()
    if 'pooltimeout' in lowered:
        return False
    return 'timeout' in lowered or 'connect' in lowered or 'connection' in lowered


def _can_repeat(method, endpoint, payload):
    if method in {'GET', 'HEAD', 'PUT', 'DELETE', 'OPTIONS'}:
        return True
    # 群聊/单聊被动回复通过原消息 ID 和固定的消息序号去重。
    return (
        method == 'POST'
        and _MESSAGE_ENDPOINT.fullmatch(endpoint) is not None
        and isinstance(payload, dict)
        and bool(payload.get('msg_id'))
        and type(payload.get('msg_seq')) is int
    )


def _describe_exception(e, method, endpoint):
    """将网络层异常转为带原因的错误响应 (框架侧, code=-1)"""
    name = type(e).__name__
    detail = str(e)
    lowered = f'{name} {detail}'.lower()
    if 'timeout' in lowered:
        reason = '请求超时'
    elif 'connect' in lowered or 'connection' in lowered:
        reason = '连接失败'
    elif 'ssl' in lowered or 'certificate' in lowered:
        reason = 'SSL/证书错误'
    else:
        reason = '网络异常'
    msg = f'框架网络层{reason} ({name}'
    if detail:
        msg += f': {detail}'
    msg += f') {method} {endpoint}'
    return {'message': msg, 'code': -1}


class _HttpMixin:
    """HTTP 请求层 Mixin"""

    async def _ensure_client(self):
        if self._client is None or self._client.is_closed:
            self._client = await self._token_mgr.get_client()
            log.info(f'[{self._appid}] HTTP客户端已共享: {"httpx" if HAS_HTTPX else "aiohttp"}')
        return self._client

    async def close(self):
        # 客户端由 TokenManager 统一管理生命周期
        self._client = None

    async def _request(self, method, endpoint, **kwargs):
        try:
            client = await self._ensure_client()
        except Exception as e:
            return False, _describe_exception(e, method, endpoint)
        extra_headers = kwargs.pop('headers', None)
        token_retried = False
        net_retries = 0
        while True:
            token = await self._token_mgr.get_token()
            headers = dict(extra_headers) if extra_headers else {}
            headers['Authorization'] = f'QQBot {token}'
            if 'json' in kwargs:
                headers.setdefault('Content-Type', 'application/json')
            try:
                resp = await client.request(method, endpoint, headers=headers, **kwargs)
                body = resp.content
                status = resp.status_code
                del resp  # 立即释放 HttpResponse 引用
                if status >= 400:
                    try:
                        err = loads_raw_response(body)
                    except Exception:
                        err = {
                            'message': body.decode(errors='replace'),
                            'code': status,
                        }
                    del body
                    if err.get('code') == _TOKEN_EXPIRED_CODE and not token_retried:
                        token_retried = True
                        await self._token_mgr.refresh_token()
                        await asyncio.sleep(0.1)
                        continue
                    return False, err
                if body:
                    result = loads_raw_response(body)
                    del body
                    return True, result
                return True, {}
            except Exception as e:
                if net_retries < _NET_MAX_RETRIES and (
                    failed_before_connect(e) or (_is_retryable(e) and _can_repeat(method, endpoint, kwargs.get('json')))
                ):
                    net_retries += 1
                    log_endpoint = '消息撤回接口' if method == 'DELETE' and '/messages/' in endpoint else endpoint
                    log.warning(
                        f'[{self._appid}] 网络异常自动重试 {net_retries}/{_NET_MAX_RETRIES}: '
                        f'{type(e).__name__} {method} {log_endpoint}'
                    )
                    await asyncio.sleep(_NET_RETRY_DELAY * net_retries)
                    continue
                return False, _describe_exception(e, method, endpoint)

    async def get_json(self, endpoint, **kwargs):
        return await self._request('GET', endpoint, **kwargs)

    async def post_json(self, endpoint, payload):
        return await self._request('POST', endpoint, json=payload)

    async def put(self, endpoint, **kwargs):
        return await self._request('PUT', endpoint, **kwargs)

    async def delete(self, endpoint):
        return await self._request('DELETE', endpoint)
