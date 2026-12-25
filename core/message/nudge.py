"""戳一戳的目标判断和消息面板摘要。"""


def targets_self(target, *, direct):
    # QQ 单聊没有 is_you。群聊不能仅凭 bot 标记或消息文案判断目标。
    return isinstance(target, dict) and bool(target) and target.get('is_you', direct) is True


def _label(value):
    return value.strip()[:128] if isinstance(value, str) else ''


def _name(user):
    return _label(user.get('member_nickname')) or _label(user.get('username'))


def summarize_nudge(nudge, *, direct):
    """只保留展示用的昵称、动作和目标标记，不复制 OpenID 或其他原始字段。"""
    if not isinstance(nudge, dict):
        return None
    sender, target = nudge.get('from'), nudge.get('to')
    if not isinstance(sender, dict) or not isinstance(target, dict) or not sender or not target:
        return None
    return {
        'from_name': _name(sender),
        'to_name': _name(target),
        'action': _label(nudge.get('action')) or '戳一戳',
        'is_you': targets_self(target, direct=direct),
    }
