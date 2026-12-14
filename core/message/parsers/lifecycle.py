#!/usr/bin/env python
"""生命周期事件解析器 — 入退群、入退好友等"""

import json

from core.message.parsers.base import MessageParser


def _text(value):
    return value if isinstance(value, str) else ''


def _permission_items(items, flag):
    if not isinstance(items, list):
        return []
    return [
        dict(item) for item in items
        if isinstance(item, dict) and _text(item.get('permission')) and isinstance(item.get(flag), bool)
    ]


class LifecycleParser(MessageParser):
    """生命周期事件解析器基类"""

    def _parse_base(self, event, d, uid_key='openid'):
        """生命周期事件公共字段"""
        # 官方事件使用 *_openid；部分转发/Webhook 适配器会保留 *_id，统一兼容。
        event.user_id = event.raw_user_id = (
            d.get(uid_key) or d.get('user_openid') or d.get('user_id') or ''
        )
        event.group_id = d.get('group_openid') or d.get('group_id') or ''
        event.op_member_openid = _text(d.get('op_member_openid'))
        event.member_openid = _text(d.get('member_openid'))
        event.bot_openid = _text(d.get('bot_openid'))
        event.is_group = bool(event.group_id)
        event.timestamp = d.get('timestamp', '')
        event.message_id = d.get('id', '')


class GroupAddRobotParser(LifecycleParser):
    """入群事件解析器"""

    def parse(self, event, d):
        self._parse_base(event, d, 'op_member_openid')
        event.content = f'机器人被邀请加入群聊 {event.group_id}'


class GroupDelRobotParser(LifecycleParser):
    """退群事件解析器"""

    def parse(self, event, d):
        self._parse_base(event, d, 'op_member_openid')
        event.content = f'机器人被移出群聊 {event.group_id}'


class GroupMemberAddParser(LifecycleParser):
    """用户入群事件解析器"""

    def parse(self, event, d):
        self._parse_base(event, d, 'member_openid')
        event.content = f'用户 {event.user_id} 加入群聊 {event.group_id}'


class GroupMemberRemoveParser(LifecycleParser):
    """用户退群事件解析器"""

    def parse(self, event, d):
        self._parse_base(event, d, 'member_openid')
        user_openid = d.get('user_openid')
        event.user_openid = user_openid if isinstance(user_openid, str) else ''
        event.content = f'用户 {event.user_id} 退出群聊 {event.group_id}'


class GroupMemberRoleChangeParser(LifecycleParser):
    """平台在机器人自身的群角色变化时下发权限快照。"""

    def parse(self, event, d):
        self._parse_base(event, d, 'member_openid')
        event.member_role = event.bot_member_role = _text(d.get('member_role'))
        event.previous_member_role = _text(d.get('previous_member_role'))
        event.admin_permissions = _permission_items(d.get('admin_permissions'), 'group_authorized')
        event.content = f'群 {event.group_id} 机器人角色变更 {event.previous_member_role} → {event.member_role}'


class GroupBotPermissionChangeParser(LifecycleParser):
    def parse(self, event, d):
        self._parse_base(event, d, 'op_member_openid')
        event.changes = _permission_items(d.get('changes'), 'enabled')
        event.content = f'群 {event.group_id} 机器人管理员权限变更'


class GroupBotProactiveMsgChangeParser(LifecycleParser):
    def parse(self, event, d):
        self._parse_base(event, d, 'op_member_openid')
        for key in ('allow_proactive_msg', 'previous_allow_proactive_msg'):
            if isinstance(d.get(key), bool):
                setattr(event, key, d[key])
        event.content = f'群 {event.group_id} 机器人主动消息开关变更'


class GroupBotRecvScopeChangeParser(LifecycleParser):
    def parse(self, event, d):
        self._parse_base(event, d, 'op_member_openid')
        event.recv_msg_setting = _text(d.get('recv_msg_setting'))
        event.previous_recv_msg_setting = _text(d.get('previous_recv_msg_setting'))
        event.content = f'群 {event.group_id} 机器人接收消息范围变更 {event.previous_recv_msg_setting} → {event.recv_msg_setting}'


class GroupJoinRequestParser(LifecycleParser):
    """群成员入群申请事件解析器"""

    def parse(self, event, d):
        self._parse_base(event, d, 'member_openid')
        username = d.get('username')
        event.username = username if isinstance(username, str) else ''
        event.join_request_id = d.get('join_request_id', '')
        event.apply_at = d.get('apply_at', '')
        event.apply_source = d.get('apply_source', '')
        event.invited_by = d.get('invited_by', '')
        verify_info = d.get('verify_info')
        event.verify_info = dict(verify_info) if isinstance(verify_info, dict) else {}
        event.verify_method = str(event.verify_info.get('method') or '')
        qa_list = event.verify_info.get('review_qa_list')
        event.review_qa_list = (
            [dict(item) for item in qa_list if isinstance(item, dict)]
            if isinstance(qa_list, list)
            else []
        )
        auto_approved = d.get('auto_approved')
        event.auto_approved = dict(auto_approved) if isinstance(auto_approved, dict) else {}
        event.timestamp = event.apply_at or event.timestamp
        event.content = f'用户 {event.username or event.user_id} 申请加入群聊 {event.group_id}'


class GroupMsgRejectParser(LifecycleParser):
    """群消息拒绝事件解析器"""

    def parse(self, event, d):
        self._parse_base(event, d, 'op_member_openid')
        event.content = f'群 {event.group_id} 拒绝接收消息'


class GroupMsgReceiveParser(LifecycleParser):
    """群消息恢复接收事件解析器"""

    def parse(self, event, d):
        self._parse_base(event, d, 'op_member_openid')
        event.content = f'群 {event.group_id} 恢复接收消息'


class FriendAddParser(LifecycleParser):
    """好友添加事件解析器"""

    @staticmethod
    def _extract_sharer_id(scene_param):
        """从 scene_param 提取分享者 ID"""
        if not scene_param:
            return None
        try:
            sp = json.loads(scene_param) if isinstance(scene_param, str) else scene_param
            return sp.get('callbackData', '') if isinstance(sp, dict) else str(scene_param)
        except (json.JSONDecodeError, AttributeError):
            return str(scene_param)

    def parse(self, event, d):
        self._parse_base(event, d)
        event.group_id = ''
        try:
            event.scene = int(d.get('scene') or 0)
        except (ValueError, TypeError):
            event.scene = 0
        event.sharer_id = self._extract_sharer_id(d.get('scene_param'))
        event.content = f'用户 {event.user_id} 添加机器人为好友'
        if event.sharer_id:
            event.content += f' (通过 {event.sharer_id} 的分享链接)'


class FriendDelParser(LifecycleParser):
    """好友删除事件解析器"""

    def parse(self, event, d):
        self._parse_base(event, d)
        event.group_id = ''
        event.content = f'用户 {event.user_id} 删除机器人好友'


class SubscribeStatusParser(LifecycleParser):
    """订阅消息状态事件解析器 (单聊 openid / 群聊 group_openid 两种链路)"""

    def parse(self, event, d):
        self._parse_base(event, d)
        results = d.get('result')
        event.subscribe_results = results if isinstance(results, list) else []
        target = event.group_id or event.user_id
        # op: 1=开启订阅, 2=关闭订阅
        on = sum(1 for r in event.subscribe_results if isinstance(r, dict) and r.get('op') == 1)
        off = sum(1 for r in event.subscribe_results if isinstance(r, dict) and r.get('op') == 2)
        event.content = f'订阅消息状态变更 {target} (开启 {on} / 关闭 {off})'
