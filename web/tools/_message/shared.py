"""消息管理 — 全局状态, 昵称缓存"""

import logging
from typing import Any

from core.base.cache import ExpiringCache
from core.storage.group_profile import GROUP_RECORD_COLUMNS

log = logging.getLogger('ElainaBot.web.message')

_nickname_cache = ExpiringCache(8192, adaptive=True)
_CACHE_TIMEOUT = 86400
_base_dir: str = ''
_bot_manager: Any = None


def set_context(base_dir: str, bot_manager=None):
    global _base_dir, _bot_manager
    _base_dir = base_dir
    _bot_manager = bot_manager


def _get_nickname(user_id):
    if not user_id:
        return '未知用户'
    cached = _nickname_cache.get(user_id)
    if cached is not None:
        return cached
    # 从 data.db 查 users.name
    if _bot_manager:
        for inst in _bot_manager._bots.values():
            try:
                r = inst.log_service.query_data('SELECT name FROM users WHERE user_id=?', (user_id,))
                if r and r[0].get('name'):
                    name = r[0]['name']
                    _nickname_cache.put(user_id, name, _CACHE_TIMEOUT)
                    return name
            except Exception as e:
                log.debug(f'查询昵称失败 {user_id}: {e}')
    return f'用户{user_id[-6:]}'


def _batch_get_nicknames(user_ids):
    """批量查询昵称 — 每个 bot 最多一次 SQL, 避免 N+1"""
    if not user_ids:
        return {}
    out = {}
    pending = []
    user_ids = list(dict.fromkeys(user_ids))
    for uid in user_ids:
        if not uid:
            continue
        c = _nickname_cache.get(uid)
        if c is not None:
            out[uid] = c
        else:
            pending.append(uid)
    if pending and _bot_manager:
        # SQLite 占位符限制 999, 分批查询
        for chunk_start in range(0, len(pending), 900):
            chunk = pending[chunk_start : chunk_start + 900]
            placeholders = ','.join('?' * len(chunk))
            sql = f'SELECT user_id, name FROM users WHERE user_id IN ({placeholders})'
            for inst in _bot_manager._bots.values():
                try:
                    rows = inst.log_service.query_data(sql, tuple(chunk))
                    for r in rows:
                        uid = r.get('user_id')
                        nm = r.get('name')
                        if uid and nm and uid not in out:
                            out[uid] = nm
                            _nickname_cache.put(uid, nm, _CACHE_TIMEOUT)
                except Exception as e:
                    log.debug(f'批量查询昵称失败: {e}')
    # fallback for missing
    for uid in user_ids:
        if uid and uid not in out:
            out[uid] = f'用户{uid[-6:]}'
            _nickname_cache.put(uid, out[uid], 60)
    return out


def _get_bot(appid=''):
    """仅未选择账号时使用默认机器人。"""
    bots = _bot_manager._bots if _bot_manager else {}
    if appid != '':
        return bots.get(str(appid))
    return next(iter(bots.values()), None)


def fill_private_openids(rows, id_key):
    """会话列表和缺少原文的旧私聊按机器人分批查头像，避免混用不同 AppID 的 OpenID。"""
    by_bot = {}
    for row in rows:
        if row.get(id_key) and not row.get('raw_user_id') and row.get('direction') != 'send':
            by_bot.setdefault(row['appid'], {}).setdefault(row[id_key], []).append(row)
    for appid, users in by_bot.items():
        bot = _get_bot(appid)
        if not bot:
            continue
        placeholders = ','.join('?' for _ in users)
        try:
            mappings = bot.log_service.query_data(
                f"SELECT union_openid, user_openid FROM c2c_openids WHERE union_openid IN ({placeholders}) AND user_openid<>''",
                tuple(users),
            )
            for mapping in mappings:
                for row in users[mapping['union_openid']]:
                    row['raw_user_id'] = mapping['user_openid']
        except Exception as exc:
            log.debug('查询私聊头像 OpenID 失败 %s: %s', appid, exc)


def _get_group_metadata(appid_filter=''):
    """批量返回群名称、人数、在群状态和功能开关。"""
    if not _bot_manager:
        return {}
    result = {}
    for appid, inst in _bot_manager._bots.items():
        if appid_filter and appid != appid_filter:
            continue
        try:
            rows = inst.log_service.query_data(f'SELECT {GROUP_RECORD_COLUMNS} FROM groups_users')
        except Exception as e:
            log.debug(f'查询群资料失败 {appid}: {e}')
            continue
        for row in rows:
            gid = str(row.get('group_id') or '')
            if gid:
                result[(appid, gid)] = row
    return result
