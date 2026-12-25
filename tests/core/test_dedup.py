"""_EventDedup 去重逻辑单元测试"""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from core.bot.event import EventHandlerMixin, _EventDedup
from core.message.event import Event


class TestEventDedup:
    """_EventDedup 基本功能"""

    def test_first_id_not_dup(self):
        dedup = _EventDedup()
        assert dedup.is_dup('msg_001') is False

    def test_same_id_is_dup(self):
        dedup = _EventDedup()
        assert dedup.is_dup('msg_001') is False
        assert dedup.is_dup('msg_001') is True

    def test_different_ids_not_dup(self):
        dedup = _EventDedup()
        assert dedup.is_dup('msg_001') is False
        assert dedup.is_dup('msg_002') is False

    def test_empty_id_skipped(self):
        dedup = _EventDedup()
        assert dedup.is_dup('') is False
        assert dedup.is_dup(None) is False
        assert dedup.is_dup('', None) is False

    def test_multi_id_dup_by_any(self):
        """传入多个 ID，任一已见过即判定重复"""
        dedup = _EventDedup()
        assert dedup.is_dup('msg_001', 'evt_001') is False
        # event_id 相同 → 重复
        assert dedup.is_dup('msg_999', 'evt_001') is True

    def test_multi_id_dup_by_msg_id(self):
        dedup = _EventDedup()
        assert dedup.is_dup('msg_001', 'evt_001') is False
        # message_id 相同 → 重复
        assert dedup.is_dup('msg_001', 'evt_999') is True


class TestDedupSelfCollision:
    """message_id == event_id 时不应自碰撞 (修复核心场景)"""

    def test_same_msg_and_event_id_not_self_collision(self):
        """生命周期事件 message_id 回退为 event_id 时，首次不应被判定重复"""
        dedup = _EventDedup()
        # 模拟 lifecycle 事件: message_id == event_id
        assert dedup.is_dup('evt_abc', 'evt_abc') is False

    def test_same_msg_and_event_id_second_time_is_dup(self):
        """相同 message_id == event_id 第二次应正确去重"""
        dedup = _EventDedup()
        assert dedup.is_dup('evt_abc', 'evt_abc') is False
        assert dedup.is_dup('evt_abc', 'evt_abc') is True

    def test_lifecycle_then_different_event(self):
        """lifecycle 事件后，不同事件应正常通过"""
        dedup = _EventDedup()
        assert dedup.is_dup('evt_001', 'evt_001') is False
        assert dedup.is_dup('evt_002', 'evt_002') is False

    def test_no_id_pollution_on_dup(self):
        """重复事件不应将新 ID 写入 _seen"""
        dedup = _EventDedup()
        assert dedup.is_dup('msg_001', 'evt_001') is False
        # msg_new 未见过，但 evt_001 已见过 → 判定重复
        assert dedup.is_dup('msg_new', 'evt_001') is True
        # msg_new 不应被加入 _seen (因为事件整体是重复的)
        assert 'msg_new' not in dedup._seen


class TestDedupTTL:
    """TTL 过期清除"""

    def test_expired_before_cleanup_and_active_secondary_id(self):
        dedup = _EventDedup()
        now = time.time()
        dedup._next_purge = now + 60
        dedup._seen.update(expired=now - 1, active=now + 60)
        assert dedup.is_dup('expired', 'active') is True
        assert dedup.is_dup('expired', 'expired') is False
        assert dedup.is_dup('expired') is True
        assert list(dedup._seen) == ['active', 'expired']

    def test_expired_backlog_is_drained_in_batches(self):
        dedup = _EventDedup()
        past = time.time() - 1
        dedup._seen.update(dict.fromkeys(range(1, 30001), past))
        assert not dedup.is_dup(30000)
        assert 1 < len(dedup._seen) < 30000
        for _ in range(20):
            assert dedup.is_dup(30000)
        assert list(dedup._seen) == [30000]

    def test_expired_id_not_dup(self):
        dedup = _EventDedup()
        assert dedup.is_dup('msg_001') is False
        # 模拟 TTL 过期
        dedup._seen['msg_001'] = time.time() - 1
        dedup._next_purge = 0  # 强制下次清理
        assert dedup.is_dup('msg_001') is False

    def test_purge_on_size_overflow(self):
        dedup = _EventDedup()
        now = time.time()
        # 填充 5001 个已过期条目
        for i in range(5001):
            dedup._seen[f'old_{i}'] = now - 1
        dedup._next_purge = now + 9999  # 不触发时间清理
        # 下次调用会因 len > 5000 触发清理
        assert dedup.is_dup('new_msg') is False
        assert len(dedup._seen) == 1  # 只剩 new_msg


async def test_c2c_message_index_dedup_is_scoped_to_sender(monkeypatch):
    monkeypatch.setattr('core.bot.event.cfg', SimpleNamespace(get_bot_setting=lambda *_: True))
    pipeline = AsyncMock(return_value=None)
    emit = AsyncMock()
    handler = EventHandlerMixin()
    handler.get_bot = lambda _: object()
    handler._hook_manager = SimpleNamespace(
        group_lifecycle=SimpleNamespace(prepare=lambda *_, **__: None, wait=AsyncMock()),
        has=lambda _: True,
        pipeline=pipeline,
        emit=emit,
    )
    handler._init_event_state()

    for index, sender in enumerate(('user-1', 'user-1', 'user-2')):
        await handler._on_event(Event.from_websocket('app', {
            'id': f'event-{index}',
            't': 'C2C_MESSAGE_CREATE',
            'd': {
                'id': f'msg-{index}',
                'author': {'user_openid': sender},
                'message_scene': {'ext': ['msg_idx=REFIDX_same']},
            },
        }))

    assert [call.args[1].raw_user_id for call in pipeline.await_args_list] == ['user-1', 'user-2']
    assert [call.args for call in emit.await_args_list] == [('after_event', call.args[1]) for call in pipeline.await_args_list]


def test_sharded_multi_id_matches_exact_ttl_reference(monkeypatch):
    import random

    from core.bot import event

    monkeypatch.setattr(event, '_DEDUP_SHARD_THRESHOLD', 32)
    monkeypatch.setattr(event, 'time', SimpleNamespace(time=lambda: now))
    dedup = _EventDedup()
    rng = random.Random(71019)
    expected = {}
    now = 10_000
    for i in range(8000):
        now += rng.choice((0, .05, .1, .2, .4))
        first = str(rng.randrange(8000))
        second = str(rng.randrange(8000)) if i % 5 else first
        extra = ('c2c_msg_idx', str(i % 3), str(i % 691)) if i % 4 == 0 else None
        ids = (first if i % 11 else '', second, extra)
        duplicate = any(k and expected.get(k, 0) > now for k in ids)
        assert dedup.is_dup(*ids) == duplicate
        if not duplicate:
            for k in ids:
                if k:
                    expected[k] = now + event._DEDUP_TTL
    assert isinstance(dedup._seen, event._DedupBuckets)
    assert all(key in dedup._seen for key, expiry in expected.items() if expiry > now)


async def test_dedup_sharded_idle_expiry_returns_to_single_dict(monkeypatch):
    from core.bot import event

    monkeypatch.setattr(event, '_DEDUP_SHARD_THRESHOLD', 64)
    monkeypatch.setattr(event, 'time', SimpleNamespace(time=lambda: now))
    h = EventHandlerMixin()
    h._init_event_state()
    dedup = h._dedup['bot'] = _EventDedup()
    now = 20000
    for i in range(512):
        assert not dedup.is_dup(str(i), 'other-' + str(i), None)
    now += 1
    assert dedup.is_dup('other-1')
    assert isinstance(dedup._seen, event._DedupBuckets)
    now += event._DEDUP_TTL - 1
    assert not dedup.is_dup('other-1', 'other-1', None)
    assert dedup.is_dup('unseen', 'other-1', None)
    assert 'unseen' not in dedup._seen
    assert not dedup.is_dup('unseen')
    await h._expire_idle_event_caches()
    assert isinstance(dedup._seen, dict)
    assert set(dedup._seen) == {'unseen', 'other-1'}
    now += event._DEDUP_TTL
    await h._expire_idle_event_caches()
    assert not h._dedup
