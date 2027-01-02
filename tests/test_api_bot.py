"""API 测试: 机器人模块 (bots, robot/info, robot/qrcode, bot/restart)"""

import sys
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from tests.helpers import assert_success_response


class TestBots:
    """机器人列表接口测试"""

    async def test_get_bots(self, api_client, auth_cookies):
        resp = await api_client.get('/api/bots', cookies=auth_cookies)
        assert resp.status == 200
        data = await resp.json()
        assert_success_response(data)
        assert 'bots' in data['data']

    async def test_get_bots_no_auth(self, api_client):
        resp = await api_client.get('/api/bots')
        assert resp.status == 401

    async def test_group_mention_ids_follow_active_bot(self, api_client, auth_cookies, monkeypatch, tmp_path):
        from core.message import bot_openid
        from core.message.event import GROUP_MESSAGE_CREATE, Event

        monkeypatch.setattr(bot_openid, '_FILE', tmp_path / 'ids.json')
        monkeypatch.setattr(bot_openid, '_data', {})
        bots = {appid: SimpleNamespace(name=appid, ws_client=None) for appid in ('101', '102')}
        monkeypatch.setattr('web.api._bot_manager', SimpleNamespace(_bots=bots))
        bot_openid.add('102', 'other')
        mention = {'id': 'real', 'bot': True, 'is_you': True}

        def receive(text):
            Event.from_websocket('101', {'t': GROUP_MESSAGE_CREATE, 'd': {
                'group_openid': 'g', 'content': text, 'mentions': [mention],
            }})

        receive('<@unknown> <@another>')
        assert not bot_openid.is_done('101')
        resp = await api_client.get('/api/bots', cookies=auth_cookies)
        by_id = {bot['appid']: bot['bot_openids'] for bot in (await resp.json())['data']['bots']}
        assert by_id['101'] == ['real']
        assert by_id['102'] == ['other']

        receive('<@!virtual> 领取利息')
        assert bot_openid.first_id('101') == 'real'
        for chat_type, appid, expected in [('group', '101', ['real', 'virtual']), ('group', '102', ['other']), ('group', '', []), ('user', '101', [])]:
            resp = await api_client.post('/api/message/history', cookies=auth_cookies, json={
                'chat_type': chat_type, 'chat_id': 'g', 'appid': appid, 'include_raw': False,
            })
            assert (await resp.json())['data']['bot_openids'] == expected


class TestRobotInfo:
    """机器人信息接口测试"""

    async def test_get_robot_info(self, api_client, auth_cookies):
        resp = await api_client.get('/api/robot/info', cookies=auth_cookies)
        # 无 _bot_manager 时可能返回各种状态
        assert resp.status in (200, 404, 500)

    async def test_get_robot_info_with_appid(self, api_client, auth_cookies):
        resp = await api_client.get('/api/robot/info?appid=123456', cookies=auth_cookies)
        assert resp.status in (200, 404, 500)

    async def test_get_robot_info_no_auth(self, api_client):
        resp = await api_client.get('/api/robot/info')
        assert resp.status == 401


class TestRobotQrcode:
    """机器人二维码接口测试"""

    async def test_get_qrcode_missing_url(self, api_client):
        """qrcode 无需认证"""
        resp = await api_client.get('/api/robot/qrcode')
        assert resp.status == 400

    async def test_get_qrcode_with_url(self, api_client):
        resp = await api_client.get('/api/robot/qrcode?url=https://example.com')
        # 可能返回图片(200)或错误(500, 网络请求可能会超时)
        assert resp.status in (200, 400, 500)


class TestBotRestart:
    """机器人重启接口测试"""

    async def test_restart(self, api_client, auth_cookies, monkeypatch):
        restart = Mock(return_value=True)
        monkeypatch.setattr('web.tools._bot.restart.request_restart', restart)
        resp = await api_client.post('/api/bot/restart', json={}, cookies=auth_cookies)
        assert resp.status == 200 and (await resp.json())['success']
        restart.assert_called_once_with()

    async def test_restart_during_shutdown(self, api_client, auth_cookies, monkeypatch):
        app = SimpleNamespace(request_restart=Mock(return_value=False))
        monkeypatch.setattr('core.application._app', app)
        fallback = Mock()
        monkeypatch.setattr('web.tools._bot.restart._restart_without_app', fallback)
        resp = await api_client.post('/api/bot/restart', json={}, cookies=auth_cookies)
        assert resp.status == 503 and not (await resp.json())['success']
        fallback.assert_not_called()

    async def test_restart_missing_entry(self, api_client, auth_cookies, monkeypatch):
        fallback = Mock()
        monkeypatch.setattr('web.tools._bot.restart._restart_without_app', fallback)
        resp = await api_client.post('/api/bot/restart', json={}, cookies=auth_cookies)
        assert await resp.json() == {'success': False, 'error': 'main.py 不存在'}
        fallback.assert_not_called()

    @pytest.mark.parametrize('windows', [False, True])
    async def test_restart_without_application(self, api_client, auth_cookies, api_config_dir, monkeypatch, windows):
        from web.tools._bot import restart

        root = Path(api_config_dir).resolve()
        entry = root / 'main.py'
        entry.touch()
        stop, launch, timer = Mock(), Mock(), Mock()
        monkeypatch.setattr(restart, '_IS_WINDOWS', windows)
        monkeypatch.setattr(restart, 'stop_child_processes', stop)
        monkeypatch.setattr(restart, 'subprocess', SimpleNamespace(Popen=launch, CREATE_NO_WINDOW=9))
        monkeypatch.setattr(restart, 'threading', SimpleNamespace(Timer=timer))
        resp = await api_client.post('/api/bot/restart', json={}, cookies=auth_cookies)
        assert resp.status == 200 and (await resp.json())['success']
        stop.assert_called_once_with()
        script = root / 'data' / 'bot_restarter.py'
        command = [sys.executable, str(script), str(entry)]
        if windows:
            launch.assert_called_once_with(command, cwd=root, creationflags=9)
            timer.assert_called_once_with(1, restart._exit_windows)
            timer.return_value.start.assert_called_once_with()
        else:
            launch.assert_called_once_with(command, cwd=root, start_new_session=True)
            timer.assert_not_called()

        # 在隔离的模块映射里验证脚本的二次启动参数，不创建进程、不退出测试程序。
        system = SimpleNamespace(executable=sys.executable, platform='win32' if windows else 'linux', argv=command[1:])
        process = SimpleNamespace(Popen=Mock(), CREATE_NEW_CONSOLE=10)
        filesystem = SimpleNamespace(remove=Mock(), execv=Mock())
        code = compile(script.read_text(encoding='utf-8'), str(script), 'exec')
        with patch.dict(sys.modules, os=filesystem, sys=system, subprocess=process, time=SimpleNamespace(sleep=Mock())):
            exec(code, {'__file__': str(script)})
        filesystem.remove.assert_called_once_with(str(script))
        if windows:
            process.Popen.assert_called_once_with([sys.executable, str(entry)], creationflags=10)
            filesystem.execv.assert_not_called()
        else:
            filesystem.execv.assert_called_once_with(sys.executable, [sys.executable, str(entry)])
            process.Popen.assert_not_called()

    async def test_restart_no_auth(self, api_client):
        resp = await api_client.post('/api/bot/restart', json={})
        assert resp.status == 401


class TestAdminRestart:
    @pytest.fixture
    def admin(self, tmp_path, monkeypatch):
        from core.plugin import decorators

        monkeypatch.setattr(decorators, '_pending_handlers', [])
        monkeypatch.setattr(decorators, '_pending_on_load', [])
        with patch.dict(sys.modules):
            for name in ('plugins', 'plugins.system', 'plugins.system.app', 'plugins.system.app.admin'):
                sys.modules.pop(name, None)
            module = import_module('plugins.system.app.admin')
        module._RESTART_STATUS_FILE = tmp_path / 'restart_status.json'
        module.stop_child_processes = Mock()
        module.os = SimpleNamespace(execv=Mock())
        module.reply = AsyncMock()
        return module

    @pytest.fixture
    def updater(self, admin):
        updater = Mock(current_version='v1')
        updater.get_progress.return_value = {}
        updater.check_for_updates = AsyncMock(return_value={'has_update': True, 'latest_version': 'v2'})
        updater.fetch_changelog = AsyncMock(return_value=[])
        updater.update_to_version = AsyncMock(return_value={'success': True})
        admin._get_framework_updater = lambda: updater
        return updater

    @pytest.mark.parametrize(('command', 'skip_backup'), [('框架更新', True), ('框架备份更新', False)])
    async def test_update_command_backup_policy(self, admin, updater, command, skip_backup):
        from core.plugin import decorators

        action, = [h for h in decorators._pending_handlers if h['compiled'].fullmatch(command)]
        assert action['owner_only']
        admin._request_restart = AsyncMock()
        await action['func'](SimpleNamespace(user_id='user'), action['compiled'].fullmatch(command))
        updater.update_to_version.assert_awaited_once_with('v2', skip_backup=skip_backup)
        assert ('不备份' if skip_backup else '先备份') in admin.reply.await_args.args[1]
        admin._request_restart.assert_awaited_once()

    async def test_backup_failure_does_not_restart_or_fall_back(self, admin, updater):
        updater.update_to_version.return_value = {'success': False, 'message': '更新失败: 备份失败'}
        admin._request_restart = AsyncMock()
        await admin.backup_update_framework(SimpleNamespace(user_id='user'), None)
        updater.update_to_version.assert_awaited_once_with('v2', skip_backup=False)
        admin._request_restart.assert_not_awaited()
        assert admin.reply.await_args.args[1].endswith('❌ 更新失败: 备份失败')

    @pytest.mark.parametrize('action', ['restart_bot', 'update_framework'])
    async def test_missing_app_replaces_process(self, admin, updater, action):
        event = SimpleNamespace(user_id='user', message_id='msg', appid='bot', is_group=False)
        await getattr(admin, action)(event, None)
        admin.stop_child_processes.assert_called_once_with()
        admin.os.execv.assert_called_once_with(sys.executable, [sys.executable, *sys.argv])
        assert admin._RESTART_STATUS_FILE.is_file()

    @pytest.mark.parametrize('accepted', [False, True])
    async def test_running_or_stopping_app_never_replaces_process(self, admin, monkeypatch, accepted):
        app = SimpleNamespace(request_restart=Mock(return_value=accepted))
        monkeypatch.setattr('core.application._app', app)
        event = SimpleNamespace(user_id='user', message_id='msg', appid='bot', is_group=False)
        await admin.restart_bot(event, None)
        app.request_restart.assert_called_once_with()
        admin.stop_child_processes.assert_not_called()
        admin.os.execv.assert_not_called()
        assert admin._RESTART_STATUS_FILE.exists() is accepted


async def test_toggle_bot_replace_failure(api_client, auth_cookies, api_config_dir, monkeypatch):
    import os

    import yaml

    from core.base.config import cfg

    path = Path(api_config_dir, 'config', 'bot.yaml')
    original = path.read_bytes()
    previous = cfg.get_bot_config('123456')
    assert cfg.get_bot_setting('123456', 'enabled') is True
    sync = AsyncMock()
    monkeypatch.setattr('web.api.get_app', lambda: SimpleNamespace(bot_registry=SimpleNamespace(_sync=sync)))
    replace = os.replace

    def deny_bot_replace(source, destination):
        if Path(destination) == path:
            raise PermissionError('simulated replacement failure')
        return replace(source, destination)

    payload = {'appid': '123456', 'enabled': False}
    with monkeypatch.context() as disk:
        disk.setattr(os, 'replace', deny_bot_replace)
        response = await api_client.post('/api/bots/toggle', json=payload, cookies=auth_cookies)
    assert response.status == 500
    assert (await response.json())['success'] is False
    assert path.read_bytes() == original
    assert cfg.get_bot_config('123456') is previous
    assert cfg.get_bot_setting('123456', 'enabled') is True
    sync.assert_not_awaited()

    response = await api_client.post('/api/bots/toggle', json=payload, cookies=auth_cookies)
    assert response.status == 200
    assert (await response.json())['success'] is True
    assert cfg.get_bot_setting('123456', 'enabled') is False
    assert yaml.safe_load(path.read_text(encoding='utf-8'))['bots'][0]['enabled'] is False
    sync.assert_awaited_once_with(report_appid='123456')
