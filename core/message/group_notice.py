"""消息记录中群设置变更的简短通知。实时推送和历史记录使用同一份文案。"""

from core.message.event import (
    GROUP_BOT_PERMISSION_CHANGE,
    GROUP_BOT_PROACTIVE_MSG_CHANGE,
    GROUP_BOT_RECV_SCOPE_CHANGE,
    GROUP_MEMBER_ROLE_CHANGE,
    Event,
)

_PERMISSIONS = {
    'at_all_members': '@全体成员',
    'remove_member': '移除成员',
    'recall_others_message': '撤回他人消息',
}
_SCOPES = {'all': '全部消息', 'only_mention': '仅 @ 消息', 'mention_and_context': '@ 消息及上下文'}


def _change_text(event: Event) -> str:
    if event.event_type == GROUP_MEMBER_ROLE_CHANGE:
        if event.member_role == 'admin':
            return '将机器人设为了管理员'
        if event.member_role == 'member':
            return '将机器人设为了普通成员' if event.previous_member_role == 'owner' else '撤销了机器人的管理员身份'
        if event.member_role == 'owner':
            return '将机器人设为了群主'
        return '调整了机器人的群角色'
    if event.event_type == GROUP_BOT_PERMISSION_CHANGE:
        # changes 是本次变动，群资料中的 admin_permissions 则包含未变动的权限。
        changes = []
        for item in event.changes:
            action = '授予' if item['enabled'] else '收回'
            permission = _PERMISSIONS.get(item['permission'], item['permission'])
            changes.append(f'{action}「{permission}」')
        return '调整了机器人管理权限' + ('：' + '、'.join(changes) if changes else '')
    if event.event_type == GROUP_BOT_RECV_SCOPE_CHANGE:
        previous = _SCOPES.get(event.previous_recv_msg_setting, event.previous_recv_msg_setting)
        current = _SCOPES.get(event.recv_msg_setting, event.recv_msg_setting)
        if not current:
            return '调整了消息接收范围'
        before = f'从「{previous}」' if previous else ''
        return f'将消息接收范围{before}改为「{current}」'
    if event.event_type == GROUP_BOT_PROACTIVE_MSG_CHANGE:
        if event.allow_proactive_msg is not None:
            return '允许机器人在本群主动发送消息' if event.allow_proactive_msg else '禁止机器人在本群主动发送消息'
        return '调整了机器人的主动消息权限'
    return ''


def summarize_group_change(event: Event) -> dict:
    # 角色事件的 user_id 是机器人自身，缺少操作人时不能用它展示头像。
    operator = event.op_member_openid
    if not operator and event.event_type != GROUP_MEMBER_ROLE_CHANGE:
        operator = event.user_id
    return {
        'event_type': event.event_type.lower(),
        'event_id': event.event_id if isinstance(event.event_id, str) else '',
        'user_id': operator if isinstance(operator, str) else '',
        'content': _change_text(event),
    }
