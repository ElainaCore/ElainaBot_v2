import asyncio
import sqlite3
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.bot.event import EventHandlerMixin, _TrackItem
from core.message.event import Event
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
