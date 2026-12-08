"""订阅消息服务 (SubscribeMixin) — 模板ID ↔ 群/用户 映射 (subscribe.db)"""

import os

from core.base.logger import now_str

SUB_TYPE_ONCE = 'once'
SUB_TYPE_PERMANENT = 'permanent'

OP_SUBSCRIBE = 1  # 开启订阅
OP_UNSUBSCRIBE = 2  # 关闭订阅

_UPSERT_SQL = (
    'INSERT INTO log (template_id, target_id, target_type, sub_type, subscribe_id, '
    'status, subscribe_ts, update_ts, updated_at) VALUES (?,?,?,?,?,?,?,?,?) '
    'ON CONFLICT(template_id, target_id) DO UPDATE SET '
    'sub_type=CASE WHEN ? THEN excluded.sub_type ELSE log.sub_type END, '
    'subscribe_id=excluded.subscribe_id, '
    'status=excluded.status, subscribe_ts=COALESCE(NULLIF(excluded.subscribe_ts,0),log.subscribe_ts,0), '
    'update_ts=excluded.update_ts, updated_at=excluded.updated_at '
    # 标准通知可能只带授权时间。同秒换票按授权时间排序，相同授权的退订或消费优先。
    'WHERE (COALESCE(NULLIF(excluded.update_ts,0),excluded.subscribe_ts,0), '
    '       COALESCE(NULLIF(excluded.subscribe_ts,0),log.subscribe_ts,0), -excluded.status) '
    '    > (COALESCE(NULLIF(log.update_ts,0),log.subscribe_ts,0), '
    '       COALESCE(log.subscribe_ts,0), -log.status)'
)


class SubscribeMixin:
    """订阅消息映射 (subscribe.db) 方法集"""

    _once_template_ids: frozenset[str] = frozenset()

    async def configure_subscriptions(self, settings):
        """应用本机器人的单次模板，并修正已按永久订阅入库的历史记录。"""
        values = (settings or {}).get('once_template_ids') or ()
        if isinstance(values, (str, int)):
            values = (values,)
        template_ids = frozenset(str(value) for value in values)
        if template_ids != self._once_template_ids:
            path = self._resolve_db_path('subscribe')
            await self._run_write(path, self._configure_subscriptions_sync, path, template_ids)

    def _configure_subscriptions_sync(self, path, template_ids):
        if template_ids and os.path.isfile(path):
            with self._transaction(path, 'subscribe') as conn:
                conn.executemany(
                    "UPDATE log SET sub_type='once' WHERE template_id=? AND sub_type='permanent'",
                    ((tid,) for tid in template_ids),
                )
        self._once_template_ids = template_ids

    async def subscribe_record(self, results, group_id='', user_id='', once_template_ids=None):
        """记录订阅事件并返回写入条数。标准通知未声明模板类型时，沿用已有类型。"""
        return await self._run_write(
            self._resolve_db_path('subscribe'), self._subscribe_record_sync,
            results, group_id, user_id, once_template_ids)

    def _subscribe_record_sync(self, results, group_id, user_id, once_template_ids):
        target_id = group_id or user_id
        if not target_id:
            return 0
        target_type = 'group' if group_id else 'user'
        once = self._once_template_ids.union(str(t) for t in (once_template_ids or ()))
        now = now_str()
        rows = []
        declared_once = set()
        for item in results or []:
            if not isinstance(item, dict):
                continue
            template_id = str(item.get('custom_template_id') or item.get('template_id') or '')
            if not template_id:
                continue
            sub_type = SUB_TYPE_ONCE if template_id in once else SUB_TYPE_PERMANENT
            if sub_type == SUB_TYPE_ONCE:
                declared_once.add(template_id)
            rows.append((
                template_id,
                target_id,
                target_type,
                sub_type,
                str(item.get('subscribe_id') or ''),
                1 if int(item.get('op') or 0) == OP_SUBSCRIBE else 0,
                int(item.get('subscribe_ts') or 0),
                int(item.get('update_ts') or 0),
                now,
                sub_type == SUB_TYPE_ONCE or once_template_ids is not None,
            ))
        if not rows:
            return 0
        with self._transaction(self._resolve_db_path('subscribe'), 'subscribe') as conn:
            written = conn.executemany(_UPSERT_SQL, rows).rowcount
            # 插件可在标准路径入库后为同一通知补充模板类型。票据、状态与时间仍按上述事件顺序更新。
            corrected = conn.executemany(
                "UPDATE log SET sub_type='once' WHERE template_id=? AND target_id=? AND sub_type='permanent'",
                ((tid, target_id) for tid in declared_once),
            ).rowcount
            return written + corrected

    def subscribe_get_map(self, sub_type=None, target_type='group'):
        """{template_id: [target_id, ...]} — 仅返回允许订阅 (status=1) 的映射"""
        sql = 'SELECT template_id, target_id FROM log WHERE status=1'
        params = []
        if target_type:
            sql += ' AND target_type=?'
            params.append(target_type)
        if sub_type:
            sql += ' AND sub_type=?'
            params.append(sub_type)
        mapping = {}
        for row in self.query('subscribe', sql, tuple(params)):
            mapping.setdefault(row['template_id'], []).append(row['target_id'])
        return mapping

    def subscribe_get_targets(self, template_id, sub_type=None, target_type='group'):
        """查询某模板允许订阅的目标列表 [{target_id, sub_type, subscribe_id}, ...]"""
        sql = 'SELECT target_id, sub_type, subscribe_id FROM log WHERE status=1 AND template_id=?'
        params = [str(template_id)]
        if target_type:
            sql += ' AND target_type=?'
            params.append(target_type)
        if sub_type:
            sql += ' AND sub_type=?'
            params.append(sub_type)
        return self.query('subscribe', sql, tuple(params))

    def subscribe_get_by_target(self, target_id, target_type='group'):
        """查询某群/用户已订阅的模板列表 [{template_id, sub_type, subscribe_id}, ...]"""
        sql = 'SELECT template_id, sub_type, subscribe_id FROM log WHERE status=1 AND target_id=?'
        params = [str(target_id)]
        if target_type:
            sql += ' AND target_type=?'
            params.append(target_type)
        return self.query('subscribe', sql, tuple(params))

    async def subscribe_consume(self, template_id, target_id, subscribe_id=None):
        """成功发送后消费单次授权。传入实际使用的票据，保留发送期间新授予的订阅。"""
        return await self._run_write(self._resolve_db_path('subscribe'), self._subscribe_consume_sync, template_id, target_id, subscribe_id)

    def _subscribe_consume_sync(self, template_id, target_id, subscribe_id):
        sql = "UPDATE log SET status=0, updated_at=? WHERE template_id=? AND target_id=? AND sub_type='once' AND status=1"
        params = [now_str(), str(template_id), str(target_id)]
        if subscribe_id is not None:
            sql += ' AND subscribe_id=?'
            params.append(str(subscribe_id))
        with self._transaction(self._resolve_db_path('subscribe'), 'subscribe') as conn:
            conn.execute(sql, params)
