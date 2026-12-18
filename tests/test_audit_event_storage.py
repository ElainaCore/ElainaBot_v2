import asyncio
import sqlite3
from contextlib import closing
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.bot.event import EventHandlerMixin, _TrackItem
from core.message.event import Event
from core.storage._schema import _SCHEMAS, _migrate_data_tables, migrate_data_db
from core.storage.log import LogService
from core.storage.statistics import StatisticsService
from modules.image_hosting.beds.qq_file import _auto_target
from web import api
from web.tools._stats import gather


@pytest.fixture
async def bot(tmp_path):
    logs = LogService(str(tmp_path), 'bot')
    try:
        yield SimpleNamespace(appid='bot', name='bot', log_service=logs,
                              sender=SimpleNamespace(_log_service=logs, reply=AsyncMock()))
    finally:
        await logs.shutdown()


@pytest.fixture
def events():
    handler = EventHandlerMixin()
    handler._init_event_state()
    handler._log_lifecycle = Mock()
    return handler


async def test_member_events_update_count_even_when_queue_is_full(bot, events):
    logs = bot.log_service
    bot.sender._forget_group_record = Mock()
    await logs.db_execute("INSERT INTO groups_users(group_id,group_member_num) VALUES ('g',10)")
    logs._data_write_queue.maxsize = 1
    assert logs.db_queue("UPDATE groups_users SET group_name='G' WHERE group_id='g'")
    events._record_full_access_group(bot, 'g')
    assert ('bot', 'g') not in events._full_access_cache
    event = SimpleNamespace(group_id='g', user_id='u', raw={})
    for adding, count in ((True, 11), (True, 11), (False, 10), (False, 10)):
        change = events._handle_group_member_add if adding else events._handle_group_member_remove
        await change(bot, event)
        assert await logs.group_member_count('g') == int(adding)
        assert await logs.db_fetch_value("SELECT group_member_num FROM groups_users WHERE group_id='g'") == count
    assert bot.sender._forget_group_record.call_count == 2
    await logs._flush_type('_data')
    events._record_full_access_group(bot, 'g')
    assert ('bot', 'g') in events._full_access_cache


async def test_group_state_survives_full_data_queue(bot, events):
    logs = bot.log_service
    bot.sender._forget_group_record = Mock()
    logs._data_write_queue.maxsize = 1
    assert logs.db_queue("INSERT INTO users(user_id) VALUES ('queued')")
    event = SimpleNamespace(event_type='GROUP_MESSAGE_CREATE', group_id='g', is_at_self=True,
                            bot_member_role='owner', is_at_all=True)
    await events._dispatch_message_event(bot, event, bot.appid)
    row = await logs.db_fetch_one("SELECT is_full_access, is_admin FROM groups_users WHERE group_id='g'")
    assert row == {'is_full_access': 1, 'is_admin': 1}
    bot.sender._forget_group_record.assert_called_once_with('g')


async def test_member_count_update_failure_rolls_back_membership(bot):
    logs = bot.log_service
    await logs.db_execute("INSERT INTO groups_users(group_id,group_member_num) VALUES ('g',4)")
    await logs.db_execute("CREATE TRIGGER reject_count BEFORE UPDATE OF group_member_num ON groups_users "
                          "BEGIN SELECT RAISE(ABORT,'reject count'); END")
    with pytest.raises(sqlite3.IntegrityError, match='reject count'):
        await logs.group_member_touch('g', 'u', '2026-12-18', adjust_count=True)
    assert await logs.group_member_count('g') == 0
    await logs.group_member_touch('g', 'u', '2026-12-18')
    assert await logs.db_fetch_value("SELECT group_member_num FROM groups_users WHERE group_id='g'") == 4


async def test_expired_known_user_not_suppressed_during_cleanup_delay(bot, events, monkeypatch):
    monkeypatch.setattr('core.bot.event.cfg.get_bot_setting', lambda *args: True)
    events._known_users[(bot.appid, 'new')] = 1
    events._cache_clean_ts = float('inf')
    item = _TrackItem(bot, bot.appid, 'new', '', '', '', False, False, {'appid': bot.appid})
    await events._track_user(item)
    bot.sender.reply.assert_awaited_once()


async def test_subscription_events_preserve_new_grants_and_permanent_templates(bot, events):
    logs = bot.log_service
    legacy = {'template_id': 42, 'subscribe_id': 'old', 'op': 1, 'update_ts': 1}
    await logs.subscribe_record([legacy], group_id='group')
    await logs.configure_subscriptions({'once_template_ids': [42]})
    assert logs.subscribe_get_by_target('group')[0]['sub_type'] == 'once'

    async def notify(ticket, ts):
        results = [dict(legacy, subscribe_id=ticket, update_ts=ts),
                   {'custom_template_id': 'persistent', 'subscribe_id': 'daily', 'op': 1, 'update_ts': ts}]
        event = Event.from_websocket(bot.appid, {'t': 'SUBSCRIBE_MESSAGE_STATUS',
                                                'd': {'group_openid': 'group', 'result': results}})
        await events._handle_subscribe_status(bot, event)

    await notify('new', 2)
    await logs.subscribe_consume('42', 'group', 'old')
    assert logs.subscribe_get_targets('42', 'once')[0]['subscribe_id'] == 'new'
    await logs.subscribe_consume('42', 'group', 'new')
    await logs.subscribe_consume('persistent', 'group', 'daily')
    await notify('new', 2)
    assert logs.subscribe_get_map() == {'persistent': ['group']}


def test_existing_friends_default_to_enabled_on_upgrade_and_keep_opt_out():
    with closing(sqlite3.connect(':memory:')) as conn:
        conn.executescript("""
            CREATE TABLE members (user_id TEXT PRIMARY KEY);
            INSERT INTO members (user_id) VALUES ('old');
            PRAGMA user_version = 20002;
        """)
        conn.executescript(_SCHEMAS['data'])
        _migrate_data_tables(conn)
        assert conn.execute('SELECT user_id, allow_proactive_msg FROM members').fetchall() == [('old', 1)]
        conn.execute("UPDATE members SET allow_proactive_msg=0 WHERE user_id='old'")
        _migrate_data_tables(conn)
        assert conn.execute('SELECT allow_proactive_msg FROM members').fetchone() == (0,)


def test_offline_migration_creates_missing_friends_table():
    with closing(sqlite3.connect(':memory:')) as conn:
        conn.executescript('CREATE TABLE users (user_id TEXT PRIMARY KEY); CREATE TABLE groups_users (group_id TEXT PRIMARY KEY);')
        assert migrate_data_db(conn)['ok']
        conn.execute("INSERT INTO members (user_id) VALUES ('new')")
        assert conn.execute('SELECT allow_proactive_msg FROM members').fetchone() == (1,)


async def test_friend_removal_affects_totals_and_upload_target(bot, events, monkeypatch):
    monkeypatch.setattr(gather.context, 'bot_manager', SimpleNamespace(_bots={bot.appid: bot}))
    events._lifecycle_reply = AsyncMock()
    for event_type, uid, count, target in (
        ('FRIEND_ADD', 'first', 1, 'first'),
        ('FRIEND_ADD', 'second', 2, 'second'),
        ('FRIEND_DEL', 'second', 1, 'first'),
        ('FRIEND_DEL', 'second', 1, 'first'),
        ('FRIEND_DEL', 'first', 0, ''),
        ('FRIEND_ADD', 'second', 1, 'second'),
    ):
        event = Event.from_websocket(bot.appid, {'t': event_type, 'd': {'openid': uid}})
        await events._LIFECYCLE_HANDLERS[event_type](events, bot, event)
        assert gather._count_table(bot.appid, 'members') == count
        assert await _auto_target(bot.sender, 'user') == target
    assert events._log_lifecycle.call_count == 6


async def test_welcome_counts_committed_users_and_deduplicates_concurrent_events(bot, events, monkeypatch):
    monkeypatch.setattr('core.bot.event.cfg.get_bot_setting', lambda *args: True)
    await bot.log_service.db_execute("INSERT INTO users(user_id) VALUES ('existing')")
    def user_item(uid):
        return _TrackItem(bot, bot.appid, uid, '', uid, '', False, False, {'appid': bot.appid, 'user_id': uid})

    await asyncio.gather(*(events._track_user(user_item(uid)) for uid in ('new', 'new', 'another', 'existing')))
    replies = [call.kwargs['template_vars'] for call in bot.sender.reply.await_args_list]
    assert sorted(row['user_count'] for row in replies) == ['2', '3']
    assert sorted(row['user_id'] for row in replies) == ['another', 'new']
    assert await bot.log_service.db_fetch_value("SELECT name FROM users WHERE user_id='existing'") == 'existing'


@pytest.mark.parametrize('kind', ['message', 'lifecycle'])
async def test_recent_logs_order_by_timestamp_across_and_within_databases(bot, tmp_path, monkeypatch, kind):
    today = date.today().isoformat()
    other = LogService(str(tmp_path), 'other')
    try:
        # A newer timestamp precedes more than 50 old inserts in the busiest database.
        bot.log_service.add_sync(kind, {'timestamp': today + ' 12:00:00'})
        for _ in range(55):
            bot.log_service.add_sync(kind, {'timestamp': today + ' 01:00:00'})
        other.add_sync(kind, {'timestamp': today + ' 12:00:00'})
        other.add_sync(kind, {'timestamp': today + ' 17:00:00'})
        await asyncio.gather(bot.log_service._flush_type(kind), other._flush_type(kind))
        manager = SimpleNamespace(_bots={'other': SimpleNamespace(log_service=other), 'bot': bot})
        monkeypatch.setattr(api, '_bot_manager', manager)
        rows = api._query_recent_log(kind, '')
        assert len(rows) == 50
        assert [(r['appid'], r['id']) for r in rows[-3:]] == [('bot', 1), ('other', 1), ('other', 2)]
    finally:
        await other.shutdown()


async def test_statistics_catch_up_retained_days_once_around_schedule(tmp_path):
    service = StatisticsService(str(tmp_path))
    for day in (1, 3, 4, 5, 6):
        folder = tmp_path / 'bot' / f'2026-12-{day:02}'
        folder.mkdir(parents=True)
        with sqlite3.connect(folder / 'message.db') as db:
            db.execute('CREATE TABLE log(direction, user_id, group_id, content)')
            db.execute("INSERT INTO log VALUES ('receive','user','group','/hi')")
    assert await service.aggregate('bot', '2026-12-03')
    await service._aggregate_pending(datetime(2026, 12, 6, 2))
    expected = {'2026-12-01': 1, '2026-12-03': 1, '2026-12-04': 1}
    assert (await service.get_user_stats('bot', 'user'))['daily_messages'] == expected
    await service._aggregate_pending(datetime(2026, 12, 6, 4))
    await service._aggregate_pending(datetime(2026, 12, 6, 12))
    expected['2026-12-05'] = 1
    assert (await service.get_user_stats('bot', 'user'))['daily_messages'] == expected
    assert (await service.get_group_stats('bot', 'group'))['total_messages'] == 4

async def test_bot_start_and_reload_apply_subscription_types(tmp_path, monkeypatch):
    from core.bot.instance import BotInstance
    from core.bot.registry import BotRegistry
    from core.network.access import TokenManager

    monkeypatch.setattr('core.bot.instance.cfg.get', lambda *args: {})
    monkeypatch.setattr(TokenManager, 'ensure_token', AsyncMock())
    monkeypatch.setattr(TokenManager, 'start_auto_refresh', AsyncMock())
    monkeypatch.setattr(BotInstance, '_fetch_bot_name', AsyncMock())
    settings = {'appid': 'configured', 'secret': 'test', 'subscribe': {'once_template_ids': ['x']}}
    bot = BotInstance(settings, str(tmp_path))
    registry = BotRegistry(str(tmp_path))
    registry._bots[bot.appid] = bot
    try:
        await bot.start(AsyncMock())
        grants = [{'template_id': key, 'op': 1, 'update_ts': 1} for key in ('x', 'y')]
        await bot.log_service.subscribe_record(grants, group_id='group')
        assert bot.log_service.subscribe_get_map('once') == {'x': ['group']}
        settings['subscribe']['once_template_ids'].append('y')
        await registry._update_one(bot.appid, settings)
        assert bot.log_service.subscribe_get_map('once') == {'x': ['group'], 'y': ['group']}
    finally:
        await bot.stop()

@pytest.mark.parametrize('settings', [None, {'once_template_ids': []}, {'once_template_ids': ['other']}])
async def test_legacy_plugin_classifies_replayed_grant_without_overwriting_state(bot, events, settings):
    logs = bot.log_service
    await logs.configure_subscriptions(settings)

    async def notify(record):
        event = Event.from_websocket(bot.appid, {'t': 'SUBSCRIBE_MESSAGE_STATUS',
                                                'd': {'group_openid': 'group', 'result': [record]}})
        await events._handle_subscribe_status(bot, event)

    grant = {'template_id': 'legacy', 'subscribe_id': 'first', 'op': 1, 'update_ts': 10}
    await notify(grant)
    assert logs.subscribe_get_targets('legacy', 'permanent')
    assert await logs.subscribe_record([grant], 'group', once_template_ids=['legacy']) == 1
    assert logs.subscribe_get_targets('legacy', 'once')[0]['subscribe_id'] == 'first'
    renewed = dict(grant, subscribe_id='renewed', update_ts=20)
    await notify(renewed)
    assert logs.subscribe_get_targets('legacy', 'once')[0]['subscribe_id'] == 'renewed'
    await logs.subscribe_consume('legacy', 'group', 'renewed')
    await notify(renewed)
    assert not logs.subscribe_get_targets('legacy')
    # A delayed plugin declaration after a later unsubscribe may correct only the template type.
    fresh = dict(grant, template_id='late')
    await notify(fresh)
    await notify(dict(fresh, op=2, subscribe_id='latest', update_ts=30))
    assert await logs.subscribe_record([fresh], 'group', once_template_ids=['late']) == 1
    assert logs.query('subscribe', 'SELECT sub_type,subscribe_id,status,update_ts FROM log WHERE template_id=?', ('late',)) == [
        {'sub_type': 'once', 'subscribe_id': 'latest', 'status': 0, 'update_ts': 30}
    ]
