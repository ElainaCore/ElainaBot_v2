"""接口错误统一写入错误库和面板，保留响应、请求位置与机器人归属。"""

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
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


@contextmanager
def collect_api_errors() -> Iterator[set[str]]:
    """识别面板原样返回的上游错误。后台任务继承上下文时不延长本次请求的生命周期。"""
    seen: set[str] = set()
    token = _forwarded_errors.set(ref(seen))
    try:
        yield seen
    finally:
        _forwarded_errors.reset(token)


def is_api_error(data):
    if not isinstance(data, dict):
        return False
    if data.get('success') is False or data.get('ok') is False or data.get('fail_openids') or data.get('status') in ('failed', 'error'):
        return True
    # /api/logs/recent 的 error 列表是正常查询结果。
    if isinstance(data.get('error'), (str, dict)) and data['error']:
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


def report_api_error(method, endpoint, data, *, appid='', status=None, module='QQ 接口', payload=None, source=None):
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


def report_http_error(response, method, endpoint, appid='', *, module='QQ 接口'):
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
    if response.status_code != 200 or is_api_error(data) or not isinstance(data, dict) or not data.get(required):
        report_api_error(method, endpoint, data, appid=appid, status=response.status_code)
    return data
