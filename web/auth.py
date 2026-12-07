"""会话管理与鉴权"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import urlsplit

from aiohttp import web

from core.base.config import cfg
from core.plugin.bot_scope import current_plugin_scope, use_plugin_scope
from web.response import error

_BAN_DURATION = 43200
_SESSION_CLEANUP_INTERVAL = 300
_IP_CLEANUP_INTERVAL = 3600
_FAIL_WINDOW = 86400
_MAX_SESSIONS = 10
_MAX_FAIL_COUNT = 5
_SESSION_DAYS = 7
_MAX_IP_RECORDS = 10000
_SESSION_COOKIE_PREFIX = 'elaina_session'
SESSION_COOKIE = _SESSION_COOKIE_PREFIX

valid_sessions: dict = {}
_session_listeners: dict[str, set] = {}
_session_loop: asyncio.AbstractEventLoop | None = None
ip_access_data: dict = {}
_last_session_cleanup = 0
_last_ip_cleanup = 0
_data_dir = ''
_ip_file = ''
_session_file = ''
_instance_file = ''
_io_lock = threading.Lock()  # 串行化文件写入, 避免内容交错损坏


def init(base_dir: str):
    global _data_dir, _ip_file, _session_file, _instance_file, _session_loop, SESSION_COOKIE
    _data_dir = os.path.join(base_dir, 'data', 'web')
    os.makedirs(_data_dir, exist_ok=True)
    _ip_file = os.path.join(_data_dir, 'ip.json')
    _session_file = os.path.join(_data_dir, 'sessions.json')
    _instance_file = os.path.join(_data_dir, 'instance_id')
    SESSION_COOKIE = f'{_SESSION_COOKIE_PREFIX}_{_load_or_create_instance_id()}'
    _load_ip_data()
    _load_session_data()
    _session_loop = None
    _remember_session_loop()
    if cfg._ready:
        cfg.off_change('settings', _settings_reloaded)
        cfg.on_change('settings', _settings_reloaded)


# ==================== 密码哈希 ====================

_PWD_HASH_PREFIX = 'sha256:'


def hash_password(plain: str) -> str:
    """生成加盐密码哈希。"""
    salt = os.urandom(16)
    h = hashlib.sha256(salt + plain.encode('utf-8')).hexdigest()
    return _PWD_HASH_PREFIX + base64.b64encode(salt).decode() + ':' + h


def verify_password(plain: str, stored: str) -> bool:
    """恒定时间比较, 兼容明文旧密码"""
    if not isinstance(plain, str) or not isinstance(stored, str):
        return False
    if stored.startswith(_PWD_HASH_PREFIX):
        try:
            rest = stored[len(_PWD_HASH_PREFIX) :]
            salt_b64, expected_hex = rest.split(':', 1)
            salt = base64.b64decode(salt_b64)
            actual_hex = hashlib.sha256(salt + plain.encode('utf-8')).hexdigest()
            return hmac.compare_digest(actual_hex, expected_hex)
        except Exception:
            return False
    # 明文回退 (旧配置兼容), 仍用恒定时间比较
    return hmac.compare_digest(plain.encode('utf-8'), stored.encode('utf-8'))


def is_hashed(stored: str) -> bool:
    return stored.startswith(_PWD_HASH_PREFIX)


# ==================== JSON 文件读写 ====================


def _read_json(path, default=None):
    try:
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                return json.load(f)
    except (OSError, ValueError):
        pass
    return default or {}


def _write_text_sync(path, text):
    """同步写入文本。"""
    with _io_lock:
        try:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(text)
        except OSError:
            pass


def _write_json(path, data):
    """写入 JSON 文件。"""
    try:
        text = json.dumps(data, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return
    try:
        loop = asyncio.get_running_loop()
        loop.run_in_executor(None, _write_text_sync, path, text)
    except RuntimeError:
        _write_text_sync(path, text)


def _load_or_create_instance_id() -> str:
    """读取或创建框架实例标识。"""
    try:
        with open(_instance_file, encoding='utf-8') as f:
            instance_id = f.read().strip()
        if instance_id.isascii() and instance_id.isalnum():
            return instance_id
    except OSError:
        pass
    instance_id = uuid.uuid4().hex
    _write_text_sync(_instance_file, instance_id)
    return instance_id


# ==================== IP 地址 ====================


def _load_ip_data():
    global ip_access_data
    ip_access_data = _read_json(_ip_file, {})


def _save_ip_data():
    _write_json(_ip_file, ip_access_data)


def _peer_ip(request: web.Request) -> str:
    if request.transport is None:
        return '127.0.0.1'
    peername = request.transport.get_extra_info('peername')
    return peername[0] if peername else '127.0.0.1'


def _trust_forwarded() -> bool:
    try:
        return bool(cfg.get('settings', 'web.trust_forwarded_headers', False))
    except Exception:
        return False


def get_real_ip(request: web.Request) -> str:
    """获取客户端真实 IP; 转发头可伪造, 默认只信任连接对端, 反代后需开启 web.trust_forwarded_headers"""
    if _trust_forwarded():
        forwarded = request.headers.get('X-Forwarded-For')
        if isinstance(forwarded, str) and forwarded.split(',')[0].strip():
            return forwarded.split(',')[0].strip()
        real_ip = request.headers.get('X-Real-IP')
        if isinstance(real_ip, str) and real_ip:
            return real_ip.strip()
    return _peer_ip(request)


def record_ip_access(ip, access_type='success'):
    now_iso = datetime.now().isoformat()
    if ip not in ip_access_data:
        ip_access_data[ip] = {
            'first_access': now_iso,
            'last_access': now_iso,
            'fail_count': 0,
            'fail_times': [],
            'is_banned': False,
            'ban_time': None,
        }
    d = ip_access_data[ip]
    d['last_access'] = now_iso
    if access_type == 'fail':
        d['fail_count'] = d.get('fail_count', 0) + 1
        d.setdefault('fail_times', []).append(now_iso)
        now = datetime.now()
        d['fail_times'] = [t for t in d['fail_times'] if (now - datetime.fromisoformat(t)).total_seconds() < _FAIL_WINDOW]
        if len(d['fail_times']) >= _MAX_FAIL_COUNT:
            d['is_banned'] = True
            d['ban_time'] = now_iso
    _save_ip_data()


def is_ip_banned(ip) -> bool:
    d = ip_access_data.get(ip)
    if not d or not d.get('is_banned'):
        return False
    ban_time = d.get('ban_time')
    if not ban_time:
        return True
    try:
        if (datetime.now() - datetime.fromisoformat(ban_time)).total_seconds() >= _BAN_DURATION:
            d['is_banned'] = False
            d['ban_time'] = None
            d['fail_times'] = []
            _save_ip_data()
            return False
        return True
    except Exception:
        return True


def get_remaining_attempts(ip) -> int:
    """返回该 IP 剩余登录尝试次数"""
    d = ip_access_data.get(ip)
    if not d:
        return _MAX_FAIL_COUNT
    now = datetime.now()
    recent = [t for t in d.get('fail_times', []) if (now - datetime.fromisoformat(t)).total_seconds() < _FAIL_WINDOW]
    return max(0, _MAX_FAIL_COUNT - len(recent))


def cleanup_expired_ip_bans():
    global _last_ip_cleanup
    now = time.time()
    if now - _last_ip_cleanup < _IP_CLEANUP_INTERVAL:
        return
    _last_ip_cleanup = now
    now_dt = datetime.now()
    for _ip, d in list(ip_access_data.items()):
        if d.get('is_banned') and d.get('ban_time'):
            try:
                if (now_dt - datetime.fromisoformat(d['ban_time'])).total_seconds() >= _BAN_DURATION:
                    d['is_banned'] = False
                    d['ban_time'] = None
                    d['fail_times'] = []
            except (TypeError, ValueError):
                pass
    # 超限时淘汰最旧的无封禁记录
    if len(ip_access_data) > _MAX_IP_RECORDS:
        unbanned = sorted(
            ((k, v) for k, v in ip_access_data.items() if not v.get('is_banned')),
            key=lambda x: x[1].get('last_access', ''),
        )
        for k, _ in unbanned[: len(ip_access_data) - _MAX_IP_RECORDS]:
            del ip_access_data[k]
    _save_ip_data()


# ==================== 令牌 ====================


def _generate_token() -> str:
    return base64.urlsafe_b64encode(uuid.uuid4().bytes + uuid.uuid4().bytes).decode().rstrip('=')
# ==================== 会话 ====================


def _load_session_data():
    valid_sessions.clear()
    raw = _read_json(_session_file, {})
    now = datetime.now()
    for token, info in raw.items():
        try:
            info['created'] = datetime.fromisoformat(info['created'])
            info['expires'] = datetime.fromisoformat(info['expires'])
            if now < info['expires'] and hmac.compare_digest(info.get('credential_tag', ''), _current_credential_tag(token)):
                valid_sessions[token] = info
        except (KeyError, TypeError, ValueError):
            pass


def _credential_tag(token, password):
    # 配置在离线时改密、或在写会话文件前进程退出，旧会话也不能恢复。
    return hmac.new(token.encode(), str(password).encode(), hashlib.sha256).hexdigest()


def _current_credential_tag(token):
    return _credential_tag(token, cfg.get('settings', 'web.admin_password', ''))


def _remember_session_loop():
    global _session_loop
    with suppress(RuntimeError):
        _session_loop = asyncio.get_running_loop()


def _revoke_changed_sessions(revoked):
    if revoked:
        for token in revoked:
            _remove_session(token)
        _save_session_data()


def _settings_reloaded(settings):
    """配置监听器可能运行在后台线程。只在面板事件循环断流、写会话文件。"""
    loop = _session_loop
    if not loop or not loop.is_running():
        return
    # 使用本次通知的密码快照。下一次重载（包括改回旧密码）可能先于面板事件循环执行。
    password = cfg._deep_get(settings, 'web.admin_password', '')
    revoked = tuple(token for token, info in valid_sessions.copy().items()
                    if not hmac.compare_digest(info.get('credential_tag', ''), _credential_tag(token, password)))
    if not revoked:
        return
    try:
        current = asyncio.get_running_loop()
    except RuntimeError:
        current = None
    if current is loop:
        _revoke_changed_sessions(revoked)
    else:
        loop.call_soon_threadsafe(_revoke_changed_sessions, revoked)


def _save_session_data():
    data = {}
    for t, info in valid_sessions.items():
        data[t] = {
            'created': info['created'].isoformat(),
            'expires': info['expires'].isoformat(),
            'ip': info.get('ip', ''),
            'credential_tag': info.get('credential_tag', ''),
        }
    # 撤销必须先于后续请求持久化；后台写旧快照可能在退出后恢复令牌。
    fd, temp_path = tempfile.mkstemp(dir=_data_dir)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as tmp:
            json.dump(data, tmp)
        os.replace(temp_path, _session_file)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp_path)


def _remove_session(token):
    valid_sessions.pop(token, None)
    for close in _session_listeners.pop(token, ()):
        close()


def _expire_session(token):
    if token in valid_sessions:
        _remove_session(token)
        _save_session_data()


@contextmanager
def watch_session(request, close):
    """握手完成后再次核对会话，并在过期或撤销时立即关闭关联的流。"""
    if not validate_token(request):
        yield False
        return
    token = get_request_token(request)
    remaining = (valid_sessions[token]['expires'] - datetime.now()).total_seconds()
    expiry = asyncio.get_running_loop().call_later(remaining, _expire_session, token)
    listeners = _session_listeners.setdefault(token, set())
    listeners.add(close)
    try:
        yield True
    finally:
        expiry.cancel()
        listeners.discard(close)
        if not listeners:
            _session_listeners.pop(token, None)


def _cleanup_sessions():
    global _last_session_cleanup
    now_t = time.time()
    if now_t - _last_session_cleanup < _SESSION_CLEANUP_INTERVAL:
        return
    _last_session_cleanup = now_t
    now = datetime.now()
    expired = [t for t, info in valid_sessions.items() if now >= info['expires']]
    for t in expired:
        _remove_session(t)
    if expired:
        _save_session_data()


def create_session(request: web.Request) -> str:
    """创建会话。"""
    _remember_session_loop()
    _cleanup_sessions()
    if len(valid_sessions) >= _MAX_SESSIONS:
        oldest = sorted(valid_sessions, key=lambda t: valid_sessions[t]['created'])
        for t in oldest[: len(valid_sessions) - _MAX_SESSIONS + 1]:
            _remove_session(t)

    ip = get_real_ip(request)
    now = datetime.now()
    token = _generate_token()
    valid_sessions[token] = {
        'created': now,
        'expires': now + timedelta(days=_SESSION_DAYS),
        'ip': ip,
        'credential_tag': _current_credential_tag(token),
    }
    _save_session_data()
    return token


def get_request_token(request: web.Request) -> str:
    """读取会话凭据。"""
    token = request.cookies.get(SESSION_COOKIE, '')
    return token if isinstance(token, str) else ''


def set_session_cookie(response: web.StreamResponse, request: web.Request, token: str) -> None:
    secure = request.secure or request.headers.get('X-Forwarded-Proto', '').split(',')[0].strip() == 'https'
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=secure,
        samesite='Strict',
        max_age=_SESSION_DAYS * 86400,
        path='/',
    )


def delete_session_cookie(response: web.StreamResponse) -> None:
    """清除会话凭据。"""
    response.del_cookie(SESSION_COOKIE, path='/')


def validate_token(request: web.Request) -> bool:
    """验证会话凭据。"""
    _remember_session_loop()
    _cleanup_sessions()
    token = get_request_token(request)
    if not token or token not in valid_sessions:
        return False
    info = valid_sessions[token]
    if datetime.now() >= info['expires'] or ('credential_tag' in info and not hmac.compare_digest(info['credential_tag'], _current_credential_tag(token))):
        _expire_session(token)
        return False
    return True


def revoke_session(request: web.Request) -> None:
    token = get_request_token(request)
    _expire_session(token)


def is_same_origin(request: web.Request) -> bool:
    """拒绝跨站写请求。"""
    origin = request.headers.get('Origin')
    if not origin:
        return True
    return hmac.compare_digest(urlsplit(origin).netloc.lower(), request.host.lower())


def authorize_request(request: web.Request):
    if not validate_token(request):
        return error('未登录或会话已过期', status=401)
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and not is_same_origin(request):
        return error('跨站请求已拒绝', status=403)
    return None


# ==================== 中间件 ====================


def require_auth(handler):
    """要求请求已登录。"""
    # 兼容在加载时通过 require_auth 将面板处理器直接注册到 aiohttp 的插件。
    scope = current_plugin_scope()

    @wraps(handler)
    async def wrapped(request):
        denied = authorize_request(request)
        if denied is not None:
            return denied
        if scope is None:
            return await handler(request)
        with use_plugin_scope(scope):
            return await handler(request)

    return wrapped


# ==================== 登录日志查询 ====================


def get_login_logs() -> list:
    raw = _read_json(_ip_file, {})
    logs = []
    for ip, d in raw.items():
        logs.append(
            {
                'ip': ip,
                'first_access': d.get('first_access', ''),
                'last_access': d.get('last_access', ''),
                'fail_count': d.get('fail_count', 0),
                'is_banned': d.get('is_banned', False),
                'ban_time': d.get('ban_time', ''),
            }
        )
    logs.sort(key=lambda x: x['last_access'] or '', reverse=True)
    return logs


def unban_ip(ip) -> bool:
    raw = _read_json(_ip_file, {})
    if ip in raw:
        raw[ip].update({'is_banned': False, 'ban_time': None, 'fail_times': [], 'fail_count': 0})
        _write_json(_ip_file, raw)
        if ip in ip_access_data:
            ip_access_data[ip].update(raw[ip])
        return True
    return False


def delete_ip_record(ip) -> bool:
    raw = _read_json(_ip_file, {})
    if ip in raw:
        del raw[ip]
        _write_json(_ip_file, raw)
        ip_access_data.pop(ip, None)
        return True
    return False
