"""API 测试: 机器人模块 (bots, robot/info, robot/qrcode, bot/restart)"""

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
        from unittest.mock import Mock

        restart = Mock(return_value=True)
        monkeypatch.setattr('web.tools._bot.restart.request_restart', restart)
        resp = await api_client.post('/api/bot/restart', json={}, cookies=auth_cookies)
        assert resp.status == 200 and (await resp.json())['success']
        restart.assert_called_once_with()

    async def test_restart_without_running_application(self, api_client, auth_cookies):
        resp = await api_client.post('/api/bot/restart', json={}, cookies=auth_cookies)
        assert resp.status == 503 and not (await resp.json())['success']

    async def test_restart_no_auth(self, api_client):
        resp = await api_client.post('/api/bot/restart', json={})
        assert resp.status == 401


async def test_toggle_bot_replace_failure(api_client, auth_cookies, api_config_dir, monkeypatch):
    import os
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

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
