"""群资料中来自 QQ 的扩展字段。"""

import json

GROUP_RECORD_COLUMNS = (
    'group_id, group_name, group_member_num, in_group, is_admin, is_full_access, allow_proactive_msg, '
    'group_finger_memo, group_class_text, group_tags, owner_openid, owner_union_openid, '
    'bot_member_role, recv_msg_setting, admin_permissions'
)


def _list_field(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def admin_permissions(value, changes=()):
    """保留快照顺序，只覆盖权限事件实际下发的项。"""
    permissions = {}
    for items, flag in ((_list_field(value), 'group_authorized'), (changes, 'enabled')):
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get(flag), bool):
                continue
            name = item.get('permission')
            if isinstance(name, str) and name:
                permissions[name] = item[flag]
    return [{'permission': name, 'group_authorized': enabled} for name, enabled in permissions.items()]


def may_remove_member(value):
    """权限事件可能只含变动项。明确拒绝时拦截，未同步时由 QQ 校验。"""
    return all(p['group_authorized'] for p in admin_permissions(value) if p['permission'] == 'remove_member')


def group_profile_fields(data):
    """从平台响应或数据库行取得统一的扩展资料字段。"""
    return {
        'group_finger_memo': str(data.get('group_finger_memo') or ''),
        'group_class_text': str(data.get('group_class_text') or ''),
        'group_tags': [tag for tag in _list_field(data.get('group_tags')) if isinstance(tag, str)],
        'owner_openid': str(data.get('owner_openid') or ''),
        'owner_union_openid': str(data.get('owner_union_openid') or ''),
    }


def group_bot_fields(row):
    """本地群记录和面板共用的机器人状态。"""
    return {
        'bot_member_role': str(row.get('bot_member_role') or ''),
        'recv_msg_setting': str(row.get('recv_msg_setting') or ''),
        'admin_permissions': admin_permissions(row.get('admin_permissions')),
        'is_admin': bool(row.get('is_admin')),
    }
