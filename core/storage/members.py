#!/usr/bin/env python
"""群成员条目的解析与重建 — 旧 users 列 JSON 与 group_members 行表之间的桥。

旧格式 (groups_users.users):
    [{"userid": "xxx", "last_active": "2026-04-28", "member_role": "admin"}, "uid", ...]
    - 字符串元素是更早的格式, 视为"只知道 uid, 从未见其发言"
    - 字段是自由的: 成员分页同步会写入 username / joined_at / union_openid 等

行表 (group_members):
    user_id / last_active / member_role 是真列, 其余字段原样存进 extra
    is_bot 不再入库, 由 bots 表全局记录
"""

import asyncio
import json
from weakref import WeakValueDictionary

# 已提升为真列或已由 bots 表承载的字段, 不再重复写进 extra
COLUMN_KEYS = frozenset({
    'userid', 'member_openid', 'openid',
    'last_active', 'member_role', 'is_bot',
})
# 历史遗留常量字段: 恒为 1 且全仓库无任何读取方, 按决定不再保留。
# 仅当出现非 1 的异常值时才落进 extra, 避免丢掉未知历史数据。
_LEGACY_CONSTANT_KEYS = {'value': 1}


def parse_member_entries(raw, *, strict=False):
    """把 users 列的原始 JSON 解析为 {uid: entry}。

    默认容忍损坏 JSON；迁移使用 strict，避免把无法解析的数据当空集合删除。
    同一 uid 重复出现时后者覆盖前者, 与迁移前的解析行为一致。
    """
    return {uid: entry or {} for uid, entry in _iter_member_entries(raw, strict=strict)}


def _iter_member_entries(raw, *, strict=False):
    """保留旧列表中的重复条目，交给调用方决定覆盖还是合并。"""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode('utf-8', 'strict' if strict else 'ignore')
    if not raw:
        return
    try:
        items = json.loads(raw)
    except (TypeError, ValueError):
        if strict:
            raise
        return
    if not isinstance(items, list):
        if strict:
            raise ValueError('群成员 JSON 必须为列表')
        return
    for item in items:
        if isinstance(item, dict):
            uid = item.get('userid') or item.get('member_openid') or item.get('openid')
            entry = item
        else:
            uid = item
            entry = None
        if strict and not isinstance(uid, str | int):
            raise ValueError('群成员条目缺少有效用户 ID')
        uid = str(uid or '').strip()
        if not uid:
            if strict:
                raise ValueError('群成员条目缺少有效用户 ID')
            continue
        yield uid, entry


def member_extra_json(entry):
    """非标准字段序列化为 JSON; 常见情况没有任何额外字段, 返回空串。"""
    extra = {}
    for key, value in entry.items():
        if key in COLUMN_KEYS:
            continue
        if _LEGACY_CONSTANT_KEYS.get(key, object()) == value:
            continue
        extra[key] = value
    if not extra:
        return ''
    return json.dumps(extra, ensure_ascii=False, separators=(',', ':'))


def build_member_entry(user_id, last_active='', member_role='', extra='', is_bot=False):
    """重建公开条目形状 (get_group_record 的返回值元素)。

    与迁移前 groups_users.users 中的字典保持一致, 只是不再输出已废弃的
    常量字段 value。
    """
    entry = {'userid': user_id, 'last_active': last_active or ''}
    if member_role:
        entry['member_role'] = member_role
    if is_bot:
        entry['is_bot'] = True
    if extra:
        try:
            value = json.loads(extra)
        except (TypeError, ValueError):
            value = None
        if isinstance(value, dict):
            entry.update(value)
    return entry


def merge_member_page_rows(group_id, updates, existing_rows):
    """合并本页非空字段，保留已有活跃时间、角色和自定义 extra。"""
    existing = {
        uid: build_member_entry(uid, active, role, extra)
        for uid, active, role, extra in existing_rows if uid in updates
    }
    rows = []
    for uid, fields in updates.items():
        entry = existing.get(uid)
        if entry is None:
            entry = {}
        elif all(entry.get(key) == value for key, value in fields.items()):
            continue
        entry.update(fields)
        rows.append((group_id, uid, str(entry.get('last_active') or ''),
                     str(entry.get('member_role') or ''), member_extra_json(entry)))
    return rows


def _merge_member_json(raw, updates, bot_flags):
    """兼容旧 users 列，保留自定义字段，只有明确的 bot=False 才清除标记。"""
    users = {}
    for uid, item in _iter_member_entries(raw):
        entry = users.setdefault(uid, {'userid': uid})
        entry.update(item if item is not None else {'value': 1, 'last_active': ''})
        entry['userid'] = uid
    for uid, fields in updates.items():
        entry = users.setdefault(uid, {'userid': uid, 'value': 1, 'last_active': ''})
        entry.update(fields)
        if uid in bot_flags:
            if bot_flags[uid]:
                entry['is_bot'] = True
            else:
                entry.pop('is_bot', None)
    return json.dumps(list(users.values()), ensure_ascii=False)


class GroupMemberPageWriter:
    """统一归并 QQ 成员分页，旧存储的读改写按群串行。"""

    def __init__(self, service):
        self.service = service
        self._locks = WeakValueDictionary()
        self._users_by_group = {}

    async def merge(self, group_id, members):
        updates, bot_flags, bot_ids = {}, {}, set()
        for member in members:
            if not isinstance(member, dict):
                continue
            uid = str(member.get('member_openid') or '').strip()
            if not uid:
                continue
            updates.setdefault(uid, {}).update({
                key: value for key in ('username', 'member_role', 'joined_at', 'union_openid')
                if (value := member.get(key)) not in (None, '')
            })
            if member.get('bot') is not None:
                bot_flags[uid] = bool(member['bot'])
                if member['bot']:
                    bot_ids.add(uid)

        # 行表只登记本页识别过的机器人。旧 JSON 还支持逐群清除标记。
        merge_page = getattr(self.service, 'group_members_merge_page', None)
        if merge_page is not None:
            await merge_page(group_id, updates, bot_ids)
            return

        async with self._locks.setdefault(group_id, asyncio.Lock()):
            read_rows = getattr(self.service, 'group_member_rows', None)
            if read_rows is None:
                await self._merge_legacy(group_id, updates, bot_flags)
                return
            rows = await read_rows(group_id)
            existing = ((r['user_id'], r['last_active'], r['member_role'], r['extra']) for r in rows)
            await self.service.group_members_write(merge_member_page_rows(group_id, updates, existing))
            for uid in bot_ids:
                await self.service.group_bot_mark(uid)

    async def _merge_legacy(self, group_id, updates, bot_flags):
        fetch = getattr(self.service, 'db_fetch_one', None)
        if fetch:
            row = await fetch('SELECT users FROM groups_users WHERE group_id=?', (group_id,))
            raw = row['users'] if row else '[]'
        else:
            # 仅有 users 属性的旧服务以它展示最近一群。初始值只归首次同步的群。
            if not self._users_by_group:
                self._users_by_group[group_id] = getattr(self.service, 'users', '[]')
            raw = self._users_by_group.get(group_id, '[]')
        encoded = _merge_member_json(raw, updates, bot_flags)
        execute = getattr(self.service, 'db_execute', None)
        if execute:
            await execute(
                'INSERT INTO groups_users (group_id, users) VALUES (?, ?) '
                'ON CONFLICT(group_id) DO UPDATE SET users=excluded.users',
                (group_id, encoded),
            )
        else:
            self.service.users = encoded
        if not fetch:
            self._users_by_group[group_id] = encoded
