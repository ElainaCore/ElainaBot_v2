import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from core.services import group_info_refresh
from core.services.group_info_refresh import GroupInfoRefreshService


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
