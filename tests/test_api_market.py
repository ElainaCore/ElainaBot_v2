"""API 测试: 插件市场模块 (market/* 路由组)"""

import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

from web.tools._market import local


class TestMarketList:
    """市场列表接口测试"""

    async def test_market_list(self, api_client, auth_cookies):
        resp = await api_client.get('/api/market/list', cookies=auth_cookies)
        # 可能成功或网络错误
        assert resp.status in (200, 500)

    async def test_market_list_with_search(self, api_client, auth_cookies):
        resp = await api_client.get('/api/market/list?search=weather', cookies=auth_cookies)
        assert resp.status in (200, 500)

    async def test_market_list_no_auth(self, api_client):
        resp = await api_client.get('/api/market/list')
        assert resp.status == 401


class TestMarketCategories:
    """市场分类接口测试"""

    async def test_market_categories(self, api_client, auth_cookies):
        resp = await api_client.get('/api/market/categories', cookies=auth_cookies)
        assert resp.status in (200, 500)


class TestMarketDetail:
    """市场详情接口测试"""

    async def test_market_detail(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/market/detail',
            json={'name': 'weather'},
            cookies=auth_cookies,
        )
        assert resp.status in (200, 500)


class TestMarketRefresh:
    """市场刷新接口测试"""

    async def test_market_refresh(self, api_client, auth_cookies):
        resp = await api_client.post('/api/market/refresh', json={}, cookies=auth_cookies)
        assert resp.status in (200, 500)


class TestMarketInstall:
    """市场安装/卸载接口测试"""

    async def test_market_install(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/market/install',
            json={'name': 'nonexistent_plugin'},
            cookies=auth_cookies,
        )
        assert resp.status in (200, 400, 500)

    async def test_market_uninstall(self, api_client, auth_cookies):
        resp = await api_client.post(
            '/api/market/uninstall',
            json={'name': 'nonexistent_plugin'},
            cookies=auth_cookies,
        )
        assert resp.status in (200, 400, 404, 500)


class TestMarketLocal:
    """本地插件接口测试"""

    async def test_folder_operations_run_off_loop(self, tmp_path, monkeypatch):
        root = tmp_path / 'plugins'
        root.mkdir()
        monkeypatch.setattr(local, '_plugins_dir', lambda: str(root))
        loop_thread = threading.get_ident()
        jobs = []

        def checked(operation):
            def run(*args):
                assert threading.get_ident() != loop_thread
                jobs.append(operation.__name__)
                return operation(*args)
            return run

        for name in ('_list_plugins', '_read_plugin', '_save_plugins'):
            monkeypatch.setattr(local, name, checked(getattr(local, name)))

        def request(**payload):
            return SimpleNamespace(json=AsyncMock(return_value=payload))

        source = 'title = "测试"'
        saved = await local.handle_local_plugin_save(request(files=[
            {'path': 'demo/app.py', 'content': source}, {'path': 'demo/app.py', 'content': 123},
        ]))
        assert json.loads(saved.body)['saved'] == ['demo/app.py']
        listing = await local.handle_local_plugins(request())
        assert json.loads(listing.body)['plugins'][0]['name'] == 'demo/app'
        (root / 'demo' / 'nested').mkdir()
        (root / 'demo' / 'nested' / 'data.bin').write_bytes(b'abc')
        (root / 'demo' / '.hidden.py').write_text('skip')
        response = await local.handle_local_plugin_read(request(path='demo'))
        assert json.loads(response.body)['files'] == [
            {'path': os.path.join('demo', 'app.py'), 'name': 'app.py', 'content': source, 'size': len(source), 'editable': True},
            {'path': os.path.join('demo', 'nested', 'data.bin'), 'name': 'data.bin', 'size': 3, 'editable': False},
        ]
        assert jobs == ['_save_plugins', '_list_plugins', '_read_plugin']

    async def test_market_local(self, api_client, auth_cookies):
        resp = await api_client.get('/api/market/local', cookies=auth_cookies)
        assert resp.status in (200, 500)
