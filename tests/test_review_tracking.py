import asyncio
import re
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.bot.event import EventHandlerMixin
from core.message.event import C2C_MESSAGE_CREATE, INTERACTION_CREATE, Event
from core.plugin._dispatch import _DispatchMixin
from core.storage._base import _BatchQueue
from core.storage.log import LogService
from core.storage.statistics import StatisticsService


@pytest.fixture
def tracker(monkeypatch):
    h = EventHandlerMixin()
    h._init_event_state()
    h._hook_manager = SimpleNamespace(group_lifecycle=SimpleNamespace(wait=AsyncMock()), has=lambda _: False)
    h._ensure_track_workers = Mock()
    h._prepare_event = Mock()
    h._push_web_log = Mock()
    monkeypatch.setattr('core.bot.event.cfg.get_bot_setting', lambda *args: False)
    monkeypatch.setattr('core.bot.event.cfg.get', lambda *args: False)
    return h


def new_event(kind, uid='user', gid=''):
    event = Event()
    event.appid, event.event_type, event.user_id, event.group_id = 'bot', kind, uid, gid
    event.is_direct, event.is_group = not gid, bool(gid)
    event.content = '/test'
    return event


async def test_spill_write_failure_does_not_skip_command(tracker):
    tracker.get_bot = lambda _: SimpleNamespace(appid='bot')
    tracker._record_message_event = Mock()
    tracker._track_disk_counts['bot'] = 1
    dispatched = asyncio.Event()
    attempts = []

    async def persist(item):
        attempts.append(item)
        if len(attempts) == 1:
            raise sqlite3.OperationalError('busy')

    tracker._persist_track = persist
    tracker._dispatch_message_event = AsyncMock(side_effect=lambda *args: dispatched.set())
    task = asyncio.create_task(tracker._on_event(new_event(C2C_MESSAGE_CREATE)))
    await asyncio.wait_for(dispatched.wait(), 0.5)
    await asyncio.wait_for(task, 3)
    tracker._dispatch_message_event.assert_awaited_once()
    assert len(attempts) == 2
    assert attempts[0] is attempts[1]
    assert not tracker._track_waiting and not tracker._track_disk_writes


async def test_interaction_ack_does_not_wait_for_existing_disk_backlog(tracker):
    tracker.get_bot = lambda _: SimpleNamespace(appid='bot')
    tracker._record_message_event = Mock()
    tracker._track_disk_counts['bot'] = 1
    release = asyncio.Event()
    tracker._persist_track = lambda item: release.wait()
    dispatch_tasks = []

    async def dispatch(bot, event, appid):
        dispatch_tasks.append(asyncio.current_task())
        event.set_callback_code(4)

    tracker._dispatch_message_event = dispatch
    event = new_event(INTERACTION_CREATE)
    event.set_ack_timeout(0.05)
    event.start_ack_countdown()
    job = asyncio.create_task(tracker._on_event(event))
    try:
        assert await asyncio.wait_for(event._ack_future, 1) == 4
        assert dispatch_tasks == [job]
        assert not job.done()
    finally:
        release.set()
        await job


async def test_recovered_tracking_keeps_event_date_and_newer_activity(tmp_path, tracker):
    db = tmp_path / 'bot' / 'data.db'
    db.parent.mkdir()
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("""CREATE TABLE track_overflow(uid TEXT, gid TEXT, username TEXT DEFAULT '',
                     role TEXT DEFAULT '', is_bot INTEGER DEFAULT 0, is_direct INTEGER DEFAULT 0,
                     welcome TEXT DEFAULT '', revision INTEGER DEFAULT 0, UNIQUE(uid,gid))""")
        conn.execute("INSERT INTO track_overflow(uid,gid,is_direct) VALUES ('legacy','',1)")
    logs = LogService(str(tmp_path), 'bot')
    bot = SimpleNamespace(appid='bot', log_service=logs)
    tracker._track_disk_counts['bot'] = 1
    tracker._wake_track_disk = Mock()
    try:
        for uid in ('user', 'newer'):
            for gid in ('group', ''):
                event = new_event(C2C_MESSAGE_CREATE, uid, gid)
                event.timestamp = '2026-12-01T13:00:00'
                await tracker._enqueue_track(bot, event, bot.appid)
        await logs.group_member_touch('group', 'newer', '2026-12-02', 'admin')
        await logs.wakeup_update_at('newer', '2026-12-02')
        await logs.wakeup_mark_sent('newer', 2)
    finally:
        await logs.shutdown()
    bot.log_service = LogService(str(tmp_path), 'bot')
    try:
        await tracker._run_track_disk(bot)
        groups = bot.log_service.query_data('SELECT user_id,last_active FROM group_members ORDER BY user_id')
        assert groups == [dict(user_id='newer', last_active='2026-12-02'),
                          dict(user_id='user', last_active='2026-12-01')]
        direct = bot.log_service.query('wakeup', 'SELECT openid,last_msg_date,wakeup_stage FROM log ORDER BY openid')
        assert direct == [dict(openid='newer', last_msg_date='2026-12-02', wakeup_stage=2),
                          dict(openid='user', last_msg_date='2026-12-01', wakeup_stage=0)]
        assert await bot.log_service.read_track_overflow(count=True) == 0
    finally:
        await bot.log_service.shutdown()


async def test_full_message_queue_retains_matched_command(tracker, tmp_path, monkeypatch):
    logs = LogService(str(tmp_path), 'bot')
    logs._queues['message'] = logs._flush_queues['message'] = _BatchQueue(maxsize=1)
    bot = SimpleNamespace(name='bot', log_service=logs)
    event = new_event(C2C_MESSAGE_CREATE)
    monkeypatch.setattr('core.bot.event.now_str', lambda: '2026-12-01 13:00:00')
    tracker._record_message_event(bot, event, 'bot')
    released = asyncio.Event()
    executed = asyncio.Event()
    flush = logs._flush_type

    async def delayed_flush(kind):
        await released.wait()
        return await flush(kind)

    logs._flush_type = delayed_flush
    dispatch = _DispatchMixin()
    dispatch_tasks = []

    async def chain(*args):
        dispatch_tasks.append(asyncio.current_task())
        executed.set()

    dispatch._run_chain = chain
    handler = dict(compiled=re.compile('test'), name='Matched', _allowed_bots=None, _smask=0, owner_only=False)
    async def run():
        return await dispatch._match_handlers([handler], '/test', event, 'bot', False, False, 0, 'user',
                                              C2C_MESSAGE_CREATE, '/test', fallback_stage=False, wait_handlers=True)
    job = asyncio.create_task(run())
    try:
        await asyncio.wait_for(executed.wait(), 1)
        assert not job.done()
        assert dispatch_tasks == [job]
    finally:
        released.set()
        await job
        await logs.shutdown()
    stats = StatisticsService(str(tmp_path))
    assert await stats.aggregate('bot', '2026-12-01')
    user = await stats.get_user_stats('bot', 'user')
    assert user['total_messages'] == 1
    assert user['command_stats'] == {'Matched': 1}
