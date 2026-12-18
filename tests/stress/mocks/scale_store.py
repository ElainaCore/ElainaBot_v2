"""稳态压测用的内存存储，按群和用户模拟 group_members 的唯一键。"""


class ScaleLogService:
    def __init__(self, appid):
        self._appid = appid
        self._members = {}
        self._users = set()
        self.add_count = 0
        self.group_write_count = 0

    def add_sync(self, log_type, data):
        self.add_count += 1
        return True

    def db_queue(self, sql, params=()):
        if 'INTO users' in sql:
            self._users.add(params[0])
        elif 'INTO groups_users' in sql:
            self._members.setdefault(params[0], set())
        else:
            raise ValueError(f'Unsupported queued SQL {sql}')
        return True

    async def group_member_touch(self, group_id, user_id, last_active, member_role='', is_bot=False):
        self.group_write_count += 1
        members = self._members.get(group_id)
        if members is None:
            members = self._members[group_id] = set()
        added = user_id not in members
        members.add(user_id)
        return added

    def prewarm_users(self, user_ids):
        self._users.update(user_ids)

    def prewarm_group(self, group_id, members):
        self._members[group_id] = members.copy()

    def stats(self):
        return {
            'appid': self._appid,
            'known_users': len(self._users),
            'known_groups': len(self._members),
            'add_count': self.add_count,
            'group_write_count': self.group_write_count,
        }


class _StubApp:
    """供 _DispatchMixin._get_log_service 使用的极简 app, 返回带 log_service 的 bot。"""

    def __init__(self, bots: dict) -> None:
        self._bots = bots

    def get_bot(self, appid):
        return self._bots.get(str(appid))
