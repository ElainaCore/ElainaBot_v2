"""E2E 测试 conftest — Playwright + aiohttp 后端 fixture"""

import os
import sys

import pytest

# WEB_DIR = tests/web/e2e/../../ -> tests/web/ -> but dist is at ROOT/web/dist/
# ROOT = tests/web/e2e/../../../../ -> project root
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_DIST_DIR = os.path.join(ROOT, 'web', 'dist')


@pytest.fixture(scope='session')
def dist_dir():
    """SPA 构建产物目录"""
    if os.path.isdir(_DIST_DIR):
        return _DIST_DIR
    # fallback 到 web-vue/dist/
    alt = os.path.join(ROOT, 'web-vue', 'dist')
    if os.path.isdir(alt):
        return alt
    pytest.skip('No SPA dist found')


@pytest.fixture
async def e2e_app(dist_dir, api_config_dir):
    """创建完整的 aiohttp 应用, 包含 API 路由 + SPA 静态文件 + 测试 API"""
    from aiohttp import web

    import web.api as _api
    import web.auth as _auth
    from core.base.config import ConfigManager
    from web.setup import _disable_sendfile_on_windows, _make_spa_handler, _redirect_to_web

    # 重置并初始化
    ConfigManager._instance = None
    mgr = ConfigManager()
    mgr.init(os.path.join(api_config_dir, 'config'))
    _api.set_context(None, api_config_dir)

    _auth.valid_sessions.clear()
    _auth.ip_access_data.clear()
    _auth._data_dir = os.path.join(api_config_dir, 'data', 'web')
    os.makedirs(_auth._data_dir, exist_ok=True)
    _auth.init(api_config_dir)

    app = web.Application()

    # API 路由
    app.router.add_routes(_api.get_routes())

    # 与正式面板共用资源选择、压缩协商与缓存逻辑。
    _disable_sendfile_on_windows()
    app.router.add_get('/web', _redirect_to_web)
    app.router.add_get('/web/{path:.*}', _make_spa_handler(dist_dir))

    # 媒体文件
    media_dir = os.path.join(api_config_dir, 'data', 'media')
    os.makedirs(media_dir, exist_ok=True)
    app.router.add_static('/api/media/', media_dir)

    return app


@pytest.fixture
async def e2e_client(e2e_app):
    """aiohttp 测试客户端 (含 SPA 服务, 不依赖 pytest-aiohttp)"""
    from aiohttp.test_utils import TestClient, TestServer

    server = TestServer(e2e_app)
    await server.start_server()
    client = TestClient(server)
    await client.start_server()
    yield client
    await client.close()
    await server.close()
