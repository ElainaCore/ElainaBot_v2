"""QQ OpenAPI 通用错误处理，按请求目标和 err_code 决策。"""

import json
import re
from collections.abc import Mapping
from enum import Enum, auto
from typing import NamedTuple
from urllib.parse import parse_qsl, unquote

from core.network.api_errors import TOKEN_EXPIRED, qq_error_code, qq_request_url

_TARGET_PATH = re.compile(r'^/(?:v\d+/)?(users|groups)/([^/]+)(?:/|$)')
_SEND_PATH = re.compile(r'/v2/(groups|users)/[^/?#]+/messages')
_MEMBER_PATH = re.compile(r'(?:members|approval_join_request)/([^/]+)(?:/|$)')
_ID_FIELDS = {
    'users': ('user_openid', 'user_id', 'user_openids', 'user_ids'),
    'groups': ('group_openid', 'group_id', 'group_openids', 'group_ids'),
    'members': ('member_openid', 'member_id', 'member_openids', 'member_ids'),
}

RESOURCE_MISSING = 40011028
NOT_IN_GROUP = 40011026
NOT_FRIENDS = 40054004
USER_REJECTED = 40054013
GROUP_PUSH_DISABLED = 40034105
VOICE_TOO_LONG = 40093013

# QQ 群聊和单聊发送接口共用的错误码，含调用指南单列的发送限制。
_SHARED_SEND_ERRORS = frozenset({
    # HTTP 层处理后凭证仍失效、目标已失效或机器人已下线
    TOKEN_EXPIRED, RESOURCE_MISSING, 40054016,
    # msg_id / event_id 无效、过期或已用完回复次数
    304103, 40034005, 40034024, 40034025, 40034026, 40034027, 40034031, 40034036, 40034128,
    # 发送限频、主动消息未授权或处于禁发时段
    40034100, GROUP_PUSH_DISABLED, 40034111, 40034133,
    # 已去重或已提交审核，避免误报发送失败
    40034014, 40034120, 40034136, 40054005,
})
_SKIP_TEMPLATE_BY_TARGET = {
    # 退群、禁言、群推送日限额、消息已发出但群待办设置失败
    'groups': _SHARED_SEND_ERRORS | {NOT_IN_GROUP, 40034101, 40054003, 40054002, 40054008, 40034146, 40073003},
    # 非好友、拒收、未开启单聊推送、用户推送日限额
    'users': _SHARED_SEND_ERRORS | {NOT_FRIENDS, USER_REJECTED, 40034035, 40034102, 40034145},
}


def should_skip_error_template(endpoint: str, code: int) -> bool:
    """按实际发送路径区分群聊和单聊，频道及频道私信不套用这些规则。"""
    match = _SEND_PATH.fullmatch(endpoint.partition('?')[0])
    return match is not None and code in _SKIP_TEMPLATE_BY_TARGET[match[1]]


class Action(Enum):
    REMOVE_USER = auto()
    REMOVE_FRIEND = auto()
    REMOVE_GROUP = auto()
    REMOVE_MEMBER = auto()
    MARK_LEFT = auto()
    DISABLE_PUSH = auto()


_USER_ERRORS = {
    RESOURCE_MISSING: Action.REMOVE_USER,
    NOT_FRIENDS: Action.REMOVE_FRIEND,
    USER_REJECTED: Action.REMOVE_FRIEND,
}
_GROUP_ERRORS = {
    RESOURCE_MISSING: Action.REMOVE_GROUP,
    NOT_IN_GROUP: Action.MARK_LEFT,
    40034101: Action.MARK_LEFT,
    40054003: Action.MARK_LEFT,
    GROUP_PUSH_DISABLED: Action.DISABLE_PUSH,
}


class TargetError(NamedTuple):
    action: Action
    kind: str
    openid: str
    code: int
    member_id: str = ''


def _fields(source):
    if isinstance(source, (bytes, bytearray)):
        if not source.lstrip().startswith(b'{'):
            return ()
        source = source.decode('utf-8', errors='replace')
    if isinstance(source, str):
        if not source.lstrip().startswith('{'):
            return parse_qsl(source.lstrip('?'))
        try:
            source = json.loads(source)
        except (ValueError, RecursionError):
            return ()
    if isinstance(source, Mapping):
        if hasattr(source, 'multi_items'):
            return source.multi_items()
        return source.items()
    return source if isinstance(source, (tuple, list)) else ()


def _request_ids(query, params, payload):
    """只读明确的目标字段，保留重复参数，避免把批量请求的首项当成唯一目标。"""
    ids = {kind: set() for kind in _ID_FIELDS}
    for source in (query, params, payload):
        for pair in _fields(source):
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                continue
            key, value = pair
            values = value if isinstance(value, (tuple, list)) else (value,)
            if key == 'members':
                # 成员列表缺少 ID 时不能把整群当作失效资源。
                values = [
                    (member.get('member_openid') or member.get('member_id')) if isinstance(member, Mapping) else None
                    for member in values
                ]
                key = 'member_openids'
            for kind, fields in _ID_FIELDS.items():
                if key in fields:
                    # 用 None 保留不明确的目标，避免过滤后将批量请求误判为单目标。
                    for value in values or (None,):
                        ids[kind].add(str(value) if type(value) in (str, int) and str(value).strip() else None)
    return ids


def target_error(endpoint, data, *, params=None, payload=None, api_base='') -> TargetError | None:
    """所有请求共用同一规则。路径确定资源，查询参数和请求体补充目标。"""
    code = qq_error_code(data)
    if code not in _USER_ERRORS and code not in _GROUP_ERRORS:
        return None
    url = qq_request_url(endpoint, api_base)
    if url is None:
        return None
    ids = _request_ids(url.query, params, payload)
    match = _TARGET_PATH.match('/' + url.path.lstrip('/'))
    if match:
        kind, openid = match[1], unquote(match[2])
        if openid not in ('.', '..', '@me', 'join_approval_strategy'):
            ids[kind].add(openid)
            if kind == 'groups' and (member := _MEMBER_PATH.match(match.string, match.end())):
                ids['members'].add(unquote(member[1]))
    candidates = [
        (kind, actions[code]) for kind, actions in (('users', _USER_ERRORS), ('groups', _GROUP_ERRORS))
        if code in actions and ids[kind]
    ]
    if len(candidates) != 1:
        return None
    kind, action = candidates[0]
    if len(ids[kind]) != 1 or None in ids[kind]:
        return None
    openid, = ids[kind]
    if action == Action.REMOVE_GROUP and ids['members']:
        if len(ids['members']) != 1 or None in ids['members']:
            return None
        member_id, = ids['members']
        return TargetError(Action.REMOVE_MEMBER, kind, openid, code, member_id)
    return TargetError(action, kind, openid, code)


def group_refresh_error(group_id, group_error, bot_state_error) -> TargetError | None:
    """并行查询完成后只处理一次，群不存在优先于退群和权限变更。"""
    failures = (
        target_error(f'/v2/groups/{group_id}/{resource}', data)
        for resource, data in (('info', group_error), ('bot_state', bot_state_error))
    )
    priority = {Action.REMOVE_GROUP: 2, Action.MARK_LEFT: 1}
    return max((failure for failure in failures if failure), key=lambda f: priority.get(f.action, 0), default=None)
