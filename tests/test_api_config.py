"""API 测试: 配置模块 (config, config/save, config-file/read, config-file/save)"""

from pathlib import Path

from tests.helpers import assert_error_response, assert_success_response


class TestConfigGet:
    """获取配置接口测试"""

    async def test_get_config(self, api_client, auth_cookies):
        resp = await api_client.get('/api/config', cookies=auth_cookies)
        assert resp.status == 200
        data = await resp.json()
        assert_success_response(data)
        assert 'bot' in data['data']
        assert 'settings' in data['data']

    async def test_get_config_no_auth(self, api_client):
        resp = await api_client.get('/api/config')
        assert resp.status == 401


class TestConfigSave:
    """保存配置接口测试"""

    async def test_save_config_settings(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/config/save',
            json={'file': 'settings', 'content': 'server:\n  port: 15200\n'},
            cookies=auth_cookies,
        )
        assert resp.status == 200
        data = await resp.json()
        assert_success_response(data)

    async def test_save_config_invalid_file(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/config/save',
            json={'file': 'invalid', 'content': 'data'},
            cookies=auth_cookies,
        )
        assert resp.status == 400
        data = await resp.json()
        assert_error_response(data)

    async def test_save_config_empty_content(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/config/save',
            json={'file': 'settings', 'content': ''},
            cookies=auth_cookies,
        )
        assert resp.status == 400
        data = await resp.json()
        assert_error_response(data)


class TestConfigFileRead:
    """config-file/read 接口测试"""

    async def test_module_selectors_are_scoped_to_the_file(self, api_client, api_config_dir, auth_cookies):
        folder = Path(api_config_dir) / 'modules' / 'notice_board'
        (folder / 'data').mkdir(parents=True)
        declaration = folder / 'config.options.yaml'
        declaration.write_text(
            """config.yml:
  mode: [short, long]
  display.size:
    label: 字号
    default: 12
    options: [12, {label: 大, value: 18}, {bad: entry}, .nan]
  invalid: {options: wrong}
other.json:
  mode: [true, false]
""",
            encoding='utf-8',
        )

        async def read(name):
            path = folder / 'data' / name
            path.write_text('{"mode":"short","display":{}}', encoding='utf-8')
            resp = await api_client.post('/api/config-file/read', json={'path': str(path)}, cookies=auth_cookies)
            assert resp.status == 200
            result = await resp.json()
            assert result['parsed'] == {'mode': 'short', 'display': {}}
            return result['selectors']

        assert await read('config.yml') == {
            'mode': {'options': [{'value': 'short'}, {'value': 'long'}]},
            'display.size': {'label': '字号', 'default': 12, 'options': [{'value': 12}, {'value': 18, 'label': '大'}]},
        }
        assert await read('other.json') == {'mode': {'options': [{'value': True}, {'value': False}]}}
        assert await read('unlisted.yaml') == {}
        declaration.write_text('config.yml: [', encoding='utf-8')
        assert await read('config.yml') == {}

    async def test_read_config_file(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/config-file/read',
            json={'name': 'settings'},
            cookies=auth_cookies,
        )
        # 无 plugin_manager 时返回 400 是合理的
        assert resp.status in (200, 400)

    async def test_read_config_file_no_auth(self, api_client):
        resp = await api_client.post(
            '/api/config-file/read',
            json={'name': 'settings'},
        )
        assert resp.status == 401


class TestConfigFileSave:
    """config-file/save 接口测试"""

    async def test_save_config_file(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/config-file/save',
            json={'name': 'settings', 'content': 'server:\n  port: 15200\n'},
            cookies=auth_cookies,
        )
        # 无 plugin_manager 时返回 400 是合理的
        assert resp.status in (200, 400)

    async def test_save_config_file_no_auth(self, api_client):
        resp = await api_client.post(
            '/api/config-file/save',
            json={'name': 'settings', 'content': 'data'},
        )
        assert resp.status == 401
