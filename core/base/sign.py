#!/usr/bin/env python
"""HTTP 回调签名验证"""

import json
import time
from functools import lru_cache

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519

_MAX_SIGNATURE_SKEW = 300  # 秒，允许平台与本机之间的小幅时钟偏差


def _private_key(bot_secret: str) -> ed25519.Ed25519PrivateKey:
    secret = bot_secret.encode()
    if not secret:
        raise ValueError('empty bot secret')
    seed = (secret * (32 // len(secret) + 1))[:32]
    return ed25519.Ed25519PrivateKey.from_private_bytes(seed)


@lru_cache(maxsize=128)
def _public_key(bot_secret: str) -> ed25519.Ed25519PublicKey:
    return _private_key(bot_secret).public_key()


def verify_event_signature(bot_secret: str, timestamp: str | None, raw_body: bytes, signature: str | None) -> bool:
    """按 QQ 协议验证时间戳和原始 HTTP 请求体。"""
    if not timestamp or len(timestamp) > 12 or not timestamp.isascii() or not timestamp.isdecimal():
        return False
    if abs(int(time.time()) - int(timestamp)) > _MAX_SIGNATURE_SKEW:
        return False
    if not signature or len(signature) != 128:
        return False
    try:
        _public_key(bot_secret).verify(bytes.fromhex(signature), timestamp.encode('ascii') + raw_body)
    except (ValueError, InvalidSignature):
        return False
    return True


def verify_and_respond(raw_body, bot_secret):
    """签署 QQ 回调地址验证挑战，返回响应 JSON 或 None。"""
    data = json.loads(raw_body) if isinstance(raw_body, bytes | str) else raw_body
    d = data.get('d') or {}
    if not isinstance(d, dict):
        return None
    token = d.get('plain_token')
    # 握手和事件共用密钥，挑战签名的内容不能包含 JSON 对象的起始字符。
    if not isinstance(token, str) or not token or '{' in token:
        return None
    timestamp = str(d.get('event_ts', ''))
    if not timestamp.isascii() or not timestamp.isdecimal():
        return None
    try:
        return json.dumps(generate_signature(bot_secret, timestamp, token))
    except ValueError:
        return None


def generate_signature(bot_secret, event_ts, plain_token):
    """生成 Ed25519 签名"""
    sig = _private_key(bot_secret).sign(f'{event_ts}{plain_token}'.encode()).hex()
    return {'plain_token': plain_token, 'signature': sig}
