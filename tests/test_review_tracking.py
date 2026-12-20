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


async def test_group_tracking_replay_preserves_new_revision_and_member_metadata(tmp_path, tracker, monkeypatch):
    logs = LogService(str(tmp_path), 'bot')
    bot = SimpleNamespace(appid='bot', log_service=logs)
    tracker._track_disk_counts['bot'] = 2
    try:
        await logs.group_member_set('g', 'old', '2026-12-17', 'admin', 'metadata')
        await logs.db_execute("""INSERT INTO track_overflow(uid,gid,username,role,active_date,is_bot,revision)
            VALUES ('old','g','A','member','2026-12-15',0,1), ('fresh','g','B','member','2026-12-15',1,1)""")
        original = logs.replay_group_tracking
        receipts = []

        async def race(rows, sql):
            await logs.db_execute("UPDATE track_overflow SET revision=2, role='admin', active_date='2026-12-18' WHERE uid='fresh'")
            removed = await original(rows, sql)
            receipts.append(removed)
            return removed

        monkeypatch.setattr(logs, 'replay_group_tracking', race)
        await asyncio.wait_for(tracker._run_track_disk(bot), 3)
        assert receipts == [1]
        assert not await logs.read_track_overflow(count=True)
        assert await logs.db_fetch_value("SELECT user_id FROM bots") == 'fresh'
        assert await logs.db_fetch_value("SELECT COUNT(*) FROM groups_users") == 1
        assert await logs.db_fetch_value("SELECT COUNT(*) FROM users WHERE name IN ('A','B')") == 2
        assert logs.query_data('SELECT user_id, last_active, member_role, extra FROM group_members ORDER BY user_id') == [
            dict(user_id='fresh', last_active='2026-12-18', member_role='admin', extra=''),
            dict(user_id='old', last_active='2026-12-17', member_role='admin', extra='metadata'),
        ]
        assert set(tracker._known_users) == {('bot', 'old'), ('bot', 'fresh')}
    finally:
        await logs.shutdown()


async def test_group_tracking_failed_batch_rollback_and_individual_retry(tmp_path, tracker, monkeypatch):
    logs = LogService(str(tmp_path), 'bot')
    bot = SimpleNamespace(appid='bot', log_service=logs)
    tracker._track_disk_counts['bot'] = 2
    try:
        await logs.db_execute("INSERT INTO track_overflow(uid,gid) VALUES ('first','g'), ('second','g')")
        await logs.db_execute("""CREATE TRIGGER stop_second BEFORE INSERT ON users
            WHEN NEW.user_id='second' BEGIN SELECT RAISE(ABORT,'rejected'); END""")
        original = logs.replay_group_tracking
        observed = []

        async def fault(rows, sql):
            result = await original(rows, sql)
            observed.append((result, await logs.read_track_overflow(count=True),
                             await logs.db_fetch_value('SELECT COUNT(*) FROM users'),
                             await logs.db_fetch_value('SELECT COUNT(*) FROM group_members'), len(tracker._known_users)))
            await logs.db_execute('DROP TRIGGER stop_second')
            return result

        monkeypatch.setattr(logs, 'replay_group_tracking', fault)
        await asyncio.wait_for(tracker._run_track_disk(bot), 3)
        assert observed == [(None, 2, 0, 0, 0)]
        assert not await logs.read_track_overflow(count=True)
        assert await logs.db_fetch_value("SELECT COUNT(*) FROM users") == 2
        assert await logs.db_fetch_value("SELECT COUNT(*) FROM group_members") == 2
    finally:
        await logs.shutdown()


def _spill_ops(uid):
    return (
        ('INSERT OR IGNORE INTO track_overflow(uid,gid) VALUES (?,?)', (uid, 'g')),
        ('UPDATE track_overflow SET revision=revision+1 WHERE uid=? AND gid=?', (uid, 'g')),
    )


async def test_spill_batch_confirms_individual_inserts_and_survives_cancel(tmp_path, monkeypatch):
    logs = LogService(str(tmp_path), 'bot')
    transaction = Mock(wraps=logs._transaction)
    monkeypatch.setattr(logs, '_transaction', transaction)
    try:
        tasks = [asyncio.create_task(logs.write_track_overflow(_spill_ops(str(i % 70)))) for i in range(145)]
        await asyncio.sleep(0)
        tasks[0].cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert isinstance(results[0], asyncio.CancelledError)
        assert results[1:] == [1] * 69 + [0] * 75
        assert transaction.call_count == 3
        assert logs._track_batch is None
        assert await logs.read_track_overflow(count=True) == 70
        assert await logs.db_fetch_value('SELECT sum(revision) FROM track_overflow') == 145
        assert await logs.db_fetch_value("SELECT revision FROM track_overflow WHERE uid='0'") == 3
    finally:
        await logs.shutdown()


async def test_spill_failing_row_does_not_reject_other_users(tmp_path):
    logs = LogService(str(tmp_path), 'bot')
    try:
        await logs.db_execute("""CREATE TRIGGER stop_bad BEFORE INSERT ON track_overflow
            WHEN NEW.uid='bad' BEGIN SELECT RAISE(ABORT,'rejected'); END""")
        results = await asyncio.gather(*(logs.write_track_overflow(_spill_ops(uid))
                                         for uid in ('first', 'bad', 'last')), return_exceptions=True)
        assert results[0] == results[2] == 1
        assert isinstance(results[1], sqlite3.IntegrityError)
        assert await logs.read_track_overflow(count=True) == 2
        assert await logs.db_fetch_value('SELECT sum(revision) FROM track_overflow') == 2
    finally:
        await logs.shutdown()


async def test_shutdown_waits_for_accepted_spill_even_if_all_callers_cancel(tmp_path):
    logs = LogService(str(tmp_path), 'bot')
    tasks = [asyncio.create_task(logs.write_track_overflow(_spill_ops(str(i)))) for i in range(12)]
    await asyncio.sleep(0)
    for task in tasks:
        task.cancel()
    await asyncio.wait_for(logs.shutdown(), 3)
    await asyncio.gather(*tasks, return_exceptions=True)
    assert logs._track_batch is None and not logs._io_futures
    with closing(sqlite3.connect(tmp_path / 'bot' / 'data.db')) as db:
        assert db.execute('SELECT count(*) FROM track_overflow').fetchone()[0] == 12
    with pytest.raises(RuntimeError, match='关闭'):
        await logs.write_track_overflow(_spill_ops('late'))
