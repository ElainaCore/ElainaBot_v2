"""接口错误统一写入错误库和面板，保留响应、请求位置与机器人归属。"""

import asyncio
import json
import random
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit
from weakref import ref

from core.base.logger import FRAMEWORK, report_error_raw

_CODE_FIELDS = ('code', 'err_code', 'errcode', 'error_code', 'retcode', 'ret')
_MESSAGE_FIELDS = ('message', 'msg', 'err_msg', 'errmsg', 'error_message', 'error_description', 'error')
_PRIVATE_FIELDS = {
    'authorization', 'cookie', 'setcookie', 'secret', 'clientsecret', 'appsecret', 'password',
    'token', 'accesstoken', 'refreshtoken', 'btoken', 'ticket', 'qticket', 'qticketlite',
    'skey', 'pskey', 'bkn', 'signature', 'presignedurl', 'filedata', 'fileinfo', 'qrcode', 'apikey',
    'sessionid', 'qrsig', 'csrf', 'csrftoken', 'sessdata', 'bilijct', 'secretid', 'secretkey',
}
_URL_QUERY = re.compile(r'(https?://[^\s?#]+)[?#][^\s]*', re.I)
_URL_CREDENTIALS = re.compile(r'(https?://)[^/@\s]+@', re.I)
_forwarded_errors: ContextVar[ref[set[str]] | None] = ContextVar('forwarded_errors', default=None)
MAX_QQ_RETRIES = 2
TOKEN_EXPIRED = 40011027
LEGACY_TOKEN_EXPIRED = 11244


def qq_request_url(endpoint, api_base=''):
    """解析机器人接口的相对路径或完整 URL，排除共享客户端访问的其他站点。"""
    try:
        url = urlsplit(str(endpoint))
        if not url.scheme and not url.netloc:
            return url
        base = urlsplit(str(api_base or ''))
    except ValueError:
        return None
    origin = (url.scheme, url.netloc.lower())
    if origin == (base.scheme, base.netloc.lower()):
        prefix = base.path.rstrip('/')
        if not prefix or url.path == prefix or url.path.startswith(prefix + '/'):
            return url._replace(path=url.path[len(prefix):])
    if origin in {('https', 'api.bot.qq.com'), ('https', 'api.sgroup.qq.com')}:
        return url
    return None


def qq_error_code(data):
    """QQ OpenAPI 业务错误只读 err_code，避免旧 code 触发清理或重试。"""
    if not isinstance(data, dict):
        return 0
    value = data.get('err_code')
    if value in (None, ''):
        return 0
    # 禁止截断小数或把布尔值当作有效错误码，避免畸形响应触发数据清理。
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            return int(value)
        except ValueError:
            return -1
    return -1


def is_qq_server_error(code):
    return 50_000_000 <= code <= 59_999_999


def qq_retry_delay(attempt):
    """从第 0 次重试开始按 1、2… 秒退避，附加至多 25% 的随机抖动。"""
    return (2 ** attempt) * random.uniform(1, 1.25)


class QQRetries:
    """一次 OpenAPI 调用共享网络、凭证和业务错误的重试次数。"""

    def __init__(self):
        self.count = 0
        self.refreshed = False

    async def after_error(self, manager, token, code, *, replay_safe=True):
        if self.count >= MAX_QQ_RETRIES:
            return False
        if code == TOKEN_EXPIRED or (code == LEGACY_TOKEN_EXPIRED and getattr(manager, 'api_version', '') == 'old'):
            if self.refreshed:
                return False
            self.refreshed = True
            # 其他并发请求可能已完成刷新。
            if await manager.get_token() == token:
                await manager.refresh_token()
        elif replay_safe and is_qq_server_error(code):
            await asyncio.sleep(qq_retry_delay(self.count))
        else:
            return False
        self.count += 1
        return True


@contextmanager
def collect_api_errors() -> Iterator[set[str]]:
    """识别面板原样返回的上游错误。后台任务继承上下文时不延长本次请求的生命周期。"""
    seen: set[str] = set()
    token = _forwarded_errors.set(ref(seen))
    try:
        yield seen
    finally:
        _forwarded_errors.reset(token)


def _has_error_flag(data, *, allow_partial=False):
    """检查显式失败标记，与接口各自的错误码字段无关。"""
    if not isinstance(data, dict):
        return False
    if data.get('success') is False or data.get('ok') is False or data.get('status') in ('failed', 'error'):
        return True
    if not allow_partial and data.get('fail_openids'):
        return True
    # /api/logs/recent 的 error 列表是正常查询结果。
    return isinstance(data.get('error'), (str, dict)) and bool(data['error'])


def qq_response_ok(status, data, *, required=None):
    """统一检查 QQ HTTP 状态、业务错误及接口要求的返回字段。"""
    if not 200 <= status < 300 or qq_error_code(data):
        return False
    # 凭证、网关、资料和上传确认都要求拿到实际结果。
    if required is not None and (status != 200 or not isinstance(data, dict) or not data.get(required)):
        return False
    # 批量操作允许部分失败，但 fail_openids 不能覆盖显式失败标记。
    return not _has_error_flag(data, allow_partial=required is None)


def is_api_error(data):
    """面板、登录等通用接口使用多种返回格式。"""
    if not isinstance(data, dict):
        return False
    if _has_error_flag(data):
        return True
    return any(
        data.get(key) not in (None, '', 0, '0') and not (key == 'code' and data[key] in (200, '200'))
        for key in _CODE_FIELDS
    )


def error_message(data):
    if isinstance(data, dict):
        for item in (data, data.get('common'), data.get('res'), data.get('data')):
            if isinstance(item, dict):
                for key in _MESSAGE_FIELDS:
                    if item.get(key):
                        return str(item[key])
        return ''
    return str(data or '')


def clean_for_log(value):
    if isinstance(value, dict):
        return {
            str(key): '[已隐藏]' if str(key).lower().replace('_', '').replace('-', '') in _PRIVATE_FIELDS else clean_for_log(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [clean_for_log(item) for item in value]
    if isinstance(value, bytes):
        return f'[{len(value)} bytes]'
    if isinstance(value, str):
        return _URL_CREDENTIALS.sub(r'\1', _URL_QUERY.sub(r'\1', value))
    return value


def _log_json(value):
    try:
        return json.dumps(clean_for_log(value), ensure_ascii=False, default=str)
    except (TypeError, ValueError, RecursionError):
        # 插件传入的载荷可能包含循环引用，不能影响响应的记录和返回。
        return '[无法序列化]'


def report_api_error(method, endpoint, data, *, appid='', status=None, module='开放平台接口', payload=None, source=None):
    """仅在失败路径序列化。禁止记录请求头、查询串、媒体二进制及认证凭据。"""
    path = clean_for_log(str(endpoint).split('?', 1)[0].split('#', 1)[0])
    summary = f'{method} {path}'
    if status is not None:
        summary += f' HTTP {status}'
    try:
        detail = clean_for_log(data)
        if isinstance(detail, dict):
            for key in _CODE_FIELDS:
                if key in detail:
                    summary += f' {key}={detail[key]}'
        message = error_message(detail)
        if message:
            summary += f' {message[:500]}'
        response = json.dumps(detail, ensure_ascii=False, default=str)
        pending = _forwarded_errors.get()
        if pending is not None and (seen := pending()) is not None and message:
            seen.add(message)
    except (TypeError, ValueError, RecursionError):
        response = summary
    if source:
        summary += '\n' + _log_json(source)
    context = _log_json(payload) if payload is not None else ''
    report_error_raw(FRAMEWORK, module, content=summary, tb=response, context=context, appid=appid)


def _text_error(response):
    body = getattr(response, 'content', b'')
    return {'message': body[:4096].decode(errors='replace') if isinstance(body, bytes) else ''}


def report_http_error(response, method, endpoint, appid='', *, module='开放平台接口'):
    """二进制直传等非 JSON 接口失败时，优先提取服务端的错误正文。"""
    try:
        data = response.json()
    except (ValueError, AttributeError, RecursionError):
        data = _text_error(response)
    report_api_error(method, endpoint, data, appid=appid, status=response.status_code, module=module)


def read_qq_json(response, method, endpoint, appid, *, required):
    """令牌、机器人资料和网关不走 MessageSender，单独检查其响应。"""
    try:
        data = response.json()
    except (ValueError, RecursionError):
        report_api_error(method, endpoint, _text_error(response), appid=appid, status=response.status_code)
        raise
    if not qq_response_ok(response.status_code, data, required=required):
        report_api_error(method, endpoint, data, appid=appid, status=response.status_code)
    return data
