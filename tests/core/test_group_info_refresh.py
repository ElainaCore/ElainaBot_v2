import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from core.message.sender import MessageSender
from core.services import group_info_refresh
from core.services.group_info_refresh import GroupInfoRefreshService
from core.storage.log import LogService
from web.tools._message import handlers, shared


def make_bot(*groups):
    return SimpleNamespace(
        log_service=SimpleNamespace(
            db_fetch_all=AsyncMock(return_value=[{'group_id': group_id} for group_id in groups]),
            db_fetch_value=AsyncMock(return_value=1),
        ),
        sender=SimpleNamespace(refresh_group_info=AsyncMock(return_value={'group_info': {}})),
    )


async def wait_for_state(service, predicate):
    async with asyncio.timeout(3):
        while not predicate(service.snapshot()):
            await asyncio.sleep(0.005)


async def test_resume_filters_departed_groups_and_rechecks_queued_groups(tmp_path, monkeypatch):
    monkeypatch.setattr(group_info_refresh, '_BETWEEN_GROUPS_SECONDS', 0)
    path = tmp_path / 'group_info_refresh.json'
    previous = {'old': 'pending', 'retry': 'failed', 'done': 'updated'}
    path.write_text(json.dumps({'enabled': False, 'progress': {'started_at': 1, 'finished_at': 0, 'groups': {'a': previous}}}), encoding='utf-8')
    bot = make_bot()
    logs = bot.log_service = LogService(tmp_path, 'a')
    service = GroupInfoRefreshService(SimpleNamespace(_bots={'a': bot}), path)

    async def refresh(group_id):
        if group_id == 'active':
            await logs.db_execute("UPDATE groups_users SET in_group=0 WHERE group_id='queued'")
        return {'group_info': {}}

    try:
        await logs.db_execute_many(
            'INSERT INTO groups_users(group_id, in_group) VALUES (?, ?)',
            [('old', 0), ('retry', 0), ('left', 0), ('done', 1), ('active', 1), ('queued', 1)],
        )
        bot.sender.refresh_group_info.side_effect = refresh
        await service.start()
        await service.set_enabled(True, 'resume')
        await wait_for_state(service, lambda state: state['last_completed'] and not state['running'])
        bot.sender.refresh_group_info.assert_awaited_once_with('active')
        state = service.snapshot()
        assert (state['total'], state['completed'], state['updated'], state['failed']) == (3, 3, 2, 0)
        await logs.db_execute("UPDATE groups_users SET in_group=1 WHERE group_id='old'")
        bot.sender.refresh_group_info.reset_mock()
        await service.set_enabled(True, 'resume')
        await wait_for_state(service, lambda state: state['last_completed'] and not state['running'])
        bot.sender.refresh_group_info.assert_awaited_once_with('old')
    finally:
        await service.stop()
        await logs.shutdown()


async def test_only_explicit_single_refresh_rechecks_departed_group(tmp_path, monkeypatch):
    logs = LogService(tmp_path, 'a')
    sender = MessageSender(SimpleNamespace(appid='a'))
    sender.bind_instance(log_service=logs)
    monkeypatch.setattr(MessageSender, 'get_json', AsyncMock(side_effect=[
        (True, {'group_name': '不可覆盖'}), (False, {'err_code': 40011026}),
        (True, {'group_name': '状态未知'}), (False, {'err_code': 50000000}),
        (True, {'group_name': '最新群名'}), (True, {'member_role': 'admin'}),
    ]))
    bot = SimpleNamespace(appid='a', sender=sender, log_service=logs)
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'a': bot}))
    request = SimpleNamespace(json=AsyncMock(return_value={'appid': 'a', 'group_id': 'g'}))
    try:
        await logs.db_execute("INSERT INTO groups_users(group_id, group_name, in_group) VALUES ('g', '历史群名', 0)")
        result = await handlers.handle_refresh_group_info(request)
        assert result.status == 409 and json.loads(result.text)['left_group']
        sender.get_json.assert_not_awaited()
        request.json.return_value['allow_left'] = True
        result = await handlers.handle_refresh_group_info(request)
        assert result.status == 409 and json.loads(result.text)['left_group']
        assert sender.get_json.await_count == 2
        record = await sender.get_group_record('g')
        assert not record['in_group'] and record['group_name'] == '历史群名'
        result = await handlers.handle_refresh_group_info(request)
        assert result.status == 502 and '无法确认机器人是否在群内' in json.loads(result.text)['message']
        record = await sender.get_group_record('g')
        assert not record['in_group'] and record['group_name'] == '历史群名'
        result = await handlers.handle_refresh_group_info(request)
        assert result.status == 200 and sender.get_json.await_count == 6
        record = await sender.get_group_record('g')
        assert record['in_group'] and record['is_admin'] and record['group_name'] == '最新群名'
    finally:
        await logs.shutdown()


async def test_late_refresh_responses_cannot_undo_departure(tmp_path, monkeypatch):
    logs = LogService(tmp_path, 'a')
    sender = MessageSender(SimpleNamespace(appid='a'))
    sender.bind_instance(log_service=logs)
    started = asyncio.Event()
    finish = asyncio.Event()

    async def respond(*args, **kwargs):
        started.set()
        await finish.wait()
        return True, {'group_name': '过时的群名', 'member_role': 'admin', 'allow_proactive_msg': True}

    monkeypatch.setattr(MessageSender, 'get_json', respond)
    try:
        await logs.db_execute("INSERT INTO groups_users(group_id, group_name) VALUES ('g', '历史群名')")
        task = asyncio.create_task(sender.refresh_group_info('g', allow_left=True))
        await asyncio.wait_for(started.wait(), timeout=3)
        await sender._mark_group_left('g')
        finish.set()
        result = await task
        record = await sender.get_group_record('g')
        assert not record['in_group'] and not record['is_admin'] and not record['allow_proactive_msg']
        assert record['group_name'] == '历史群名'
        assert result['left_group']
    finally:
        finish.set()
        await logs.shutdown()


async def test_removed_group_is_not_reported_as_successful_after_partial_refresh(monkeypatch):
    bot = make_bot('g')
    bot.sender.refresh_group_info.return_value = {'removed': True, 'bot_state': {'member_role': 'member'}}
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'a': bot}))
    request = SimpleNamespace(json=AsyncMock(return_value={'appid': 'a', 'group_id': 'g'}))
    result = await handlers.handle_refresh_group_info(request)
    body = json.loads(result.text)
    assert result.status == 409 and not body['success'] and body['removed']


async def test_restarts_after_delay_and_resumes_only_unfinished_groups(tmp_path, monkeypatch):
    monkeypatch.setattr(group_info_refresh, '_BETWEEN_GROUPS_SECONDS', 0)
    monkeypatch.setattr(group_info_refresh, '_RESUME_DELAY_SECONDS', 0.2)
    path = tmp_path / 'group_info_refresh.json'
    app = SimpleNamespace(_bots={'a': make_bot('shared', 'unfinished'), 'b': make_bot('shared')})
    interrupted = asyncio.Event()

    async def refresh(group_id):
        if group_id == 'unfinished':
            interrupted.set()
            await asyncio.Future()
        return {'group_info': {}}

    app._bots['a'].sender.refresh_group_info.side_effect = refresh
    service = GroupInfoRefreshService(app, path)
    await service.start()
    try:
        await service.set_enabled(True)
        await asyncio.wait_for(interrupted.wait(), timeout=3)
        assert service.snapshot()['updated'] == 1
    finally:
        await service.stop()

    app._bots['a'] = make_bot('shared', 'unfinished')
    resumed = GroupInfoRefreshService(app, path)
    await resumed.start()
    try:
        state = resumed.snapshot()
        assert state['resume_pending']
        assert (state['updated'], state['total']) == (1, 3)
        await asyncio.sleep(0.02)
        app._bots['a'].sender.refresh_group_info.assert_not_awaited()
        app._bots['b'].sender.refresh_group_info.assert_not_awaited()
        await wait_for_state(resumed, lambda state: state['updated'] == 3 and not state['running'])
        app._bots['a'].sender.refresh_group_info.assert_awaited_once_with('unfinished')
        app._bots['b'].sender.refresh_group_info.assert_awaited_once_with('shared')
    finally:
        await resumed.stop()

    complete = GroupInfoRefreshService(app, path)
    await complete.start()
    try:
        assert complete.snapshot()['last_completed']
        assert not complete.snapshot()['resume_pending']
        await asyncio.sleep(0)
        assert not complete.snapshot()['running']
    finally:
        await complete.stop()


async def test_resume_retries_failures_and_restart_updates_every_group(tmp_path, monkeypatch):
    monkeypatch.setattr(group_info_refresh, '_BETWEEN_GROUPS_SECONDS', 0)
    path = tmp_path / 'group_info_refresh.json'
    path.write_text(json.dumps({'enabled': True}), encoding='utf-8')
    bot = make_bot('updated', 'failed')
    sender = bot.sender.refresh_group_info
    sender.side_effect = [{'group_info': {}}, {}]
    service = GroupInfoRefreshService(SimpleNamespace(_bots={'a': bot}), path)
    await service.start()
    try:
        await wait_for_state(service, lambda state: state['last_completed'] and not state['running'])
        assert service.snapshot()['failed'] == 1
        sender.reset_mock(side_effect=True)

        await service.set_enabled(True, 'resume')
        await wait_for_state(service, lambda state: state['updated'] == 2 and not state['running'])
        sender.assert_awaited_once_with('failed')
        sender.reset_mock()

        await service.set_enabled(True, 'restart')
        await wait_for_state(service, lambda state: state['updated'] == 2 and not state['running'])
        assert {call.args[0] for call in sender.await_args_list} == {'updated', 'failed'}
    finally:
        await service.stop()


async def test_disabling_during_update_keeps_progress_without_auto_resuming(tmp_path, monkeypatch):
    monkeypatch.setattr(group_info_refresh, '_BETWEEN_GROUPS_SECONDS', 0)
    path = tmp_path / 'group_info_refresh.json'
    bot = make_bot('current', 'next')
    app = SimpleNamespace(_bots={'a': bot})
    updating = asyncio.Event()
    finish = asyncio.Event()

    async def refresh(_group_id):
        updating.set()
        await finish.wait()
        return {'group_info': {}}

    bot.sender.refresh_group_info.side_effect = refresh
    service = GroupInfoRefreshService(app, path)
    await service.start()
    try:
        await service.set_enabled(True)
        await asyncio.wait_for(updating.wait(), timeout=3)
        await service.set_enabled(False)
        finish.set()
        await wait_for_state(service, lambda state: state['updated'] == 1 and not state['running'])
        bot.sender.refresh_group_info.assert_awaited_once_with('current')
    finally:
        await service.stop()

    app._bots['a'] = make_bot('current', 'next')
    resumed = GroupInfoRefreshService(app, path)
    await resumed.start()
    try:
        state = resumed.snapshot()
        assert (state['enabled'], state['resume_pending'], state['updated']) == (False, False, 1)
        await resumed.set_enabled(True, 'resume')
        await wait_for_state(resumed, lambda state: state['updated'] == 2 and not state['running'])
        app._bots['a'].sender.refresh_group_info.assert_awaited_once_with('next')
    finally:
        await resumed.stop()


async def test_incremental_progress_survives_interruption_and_ignores_stale_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(group_info_refresh, '_BETWEEN_GROUPS_SECONDS', 0)
    path = tmp_path / 'progress.json'
    bot = make_bot('done', 'failed', 'waiting')
    app = SimpleNamespace(_bots={'a': bot})
    service = GroupInfoRefreshService(app, path)
    waiting = asyncio.Event()

    async def refresh(group_id):
        if group_id == 'waiting':
            waiting.set()
            await asyncio.Future()
        return {} if group_id == 'failed' else {'group_info': {}}

    bot.sender.refresh_group_info.side_effect = refresh
    await service.start()
    try:
        await service.set_enabled(True)
        await asyncio.wait_for(waiting.wait(), timeout=3)
        # 未正常停机前快照仍是最初的队列，恢复时只重放当前轮的完整记录。
        assert set(json.loads(path.read_text('utf-8'))['progress']['groups']['a'].values()) == {'pending'}
        journal = service._journal_path
        with journal.open('ab') as file:
            file.write(b'["old", "a", "waiting", "updated"]\n["partial')
        enabled, progress = GroupInfoRefreshService(app, path)._read_state()
        assert enabled
        assert progress.groups['a'] == {'done': 'updated', 'failed': 'failed', 'waiting': 'pending'}
        assert progress.counts == {'updated': 1, 'failed': 1, 'pending': 1}
    finally:
        await service.stop()
    assert not journal.exists()
    assert service._read_state()[1].groups == progress.groups


async def test_refresh_writes_constant_number_of_snapshots(tmp_path, monkeypatch):
    monkeypatch.setattr(group_info_refresh, '_BETWEEN_GROUPS_SECONDS', 0)
    bot = make_bot(*(str(i) for i in range(60)))
    service = GroupInfoRefreshService(SimpleNamespace(_bots={'a': bot}), tmp_path / 'progress.json')
    writes = AsyncMock(wraps=service._save_state)
    monkeypatch.setattr(service, '_save_state', writes)
    await service.start()
    try:
        await service.set_enabled(True)
        await wait_for_state(service, lambda state: state['last_completed'] and not state['running'])
        assert writes.await_count <= 3
        assert not service._journal_path.exists()
        assert service.snapshot()['updated'] == 60
        assert service._read_state()[0] is False
    finally:
        await service.stop()
