import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from core.services.auto_update import AutoUpdateService


async def test_failed_completion_notice_survives_another_update(tmp_path, monkeypatch):
    app = SimpleNamespace(request_restart=Mock(return_value=True))
    service = AutoUpdateService(tmp_path, app)
    send = AsyncMock(return_value=(False, {'message': 'rejected'}, {}))
    bot = SimpleNamespace(sender=SimpleNamespace(send_to_user=send))
    monkeypatch.setattr(service, '_owner_bot', lambda: (bot, 'owner'))
    record = tmp_path / 'data' / 'auto_update_pending.json'
    record.parent.mkdir()
    record.write_text(json.dumps({'version': 'previous', 'updated': 1}))
    await service._notify_pending()
    assert record.is_file()

    updater = SimpleNamespace(
        get_progress=lambda: {},
        check_for_updates=AsyncMock(return_value={'has_update': True, 'latest_version': 'next'}),
        update_to_version=AsyncMock(return_value={'success': True, 'updated': 2}),
    )
    monkeypatch.setattr('web.tools._updater.handlers._get_updater', lambda: updater)
    await service._update()
    app.request_restart.assert_called_once_with()
    assert json.loads(record.read_text())['version'] == 'previous'

    send.reset_mock()
    send.return_value = (True, {'id': 'delivered'}, {})
    await service._notify_pending()
    assert send.await_count == 2
    assert all(any(version in call.args[1] for call in send.await_args_list) for version in ('previous', 'next'))
    await service._notify_pending()
    assert send.await_count == 2
