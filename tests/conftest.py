"""pytest 全局 fixtures"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

# 测试产物不应污染工作区；Pytest 缓存由 pyproject.toml 禁用。
sys.dont_write_bytecode = True
if sys.platform == 'win32':
    os.environ.setdefault('AIOHTTP_NOSENDFILE', '1')

# 确保项目根在 sys.path 中
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    """清除测试包自身在 conftest 加载前生成的字节码缓存。"""
    for cache_dir in Path(ROOT, 'tests').rglob('__pycache__'):
        shutil.rmtree(cache_dir, ignore_errors=True)


@pytest.fixture
def system_app(monkeypatch):
    """按需加载系统指令，避免污染插件加载器和其他测试的注册表。"""
    from types import SimpleNamespace
    from unittest.mock import patch

    from core.plugin import decorators

    for attr in ('_pending_handlers', '_pending_on_load', '_pending_on_unload'):
        monkeypatch.setattr(decorators, attr, [])
    with patch.dict(sys.modules):
        for name in tuple(sys.modules):
            if name in ('plugins', 'plugins.system') or name.startswith('plugins.system.'):
                sys.modules.pop(name)
        from plugins.system.app import admin, basic, openapi, stats

        return SimpleNamespace(admin=admin, basic=basic, openapi=openapi, stats=stats)


# ==================== 配置 Fixtures ====================


@pytest.fixture
def sample_config_dir():
    """创建临时配置目录, 包含测试用 YAML 文件"""
    import yaml

    with tempfile.TemporaryDirectory() as tmpdir:
        # settings.yaml
        settings = {
            'server': {'host': '0.0.0.0', 'port': 15200},
            'web': {'admin_password': 'test_pass'},
            'logging': {
                'dir': 'log',
                'insert_interval': 2,
                'batch_size': 0,
                'retention_days': 5,
                'wal_mode': True,
            },
            'pip': {'auto_install': False, 'mirror': ''},
        }
        with open(os.path.join(tmpdir, 'settings.yaml'), 'w') as f:
            yaml.dump(settings, f)

        # bot.yaml
        bots = {
            'bots': [
                {
                    'appid': '123456',
                    'secret': 'test_secret_123',
                    'robot_qq': '987654321',
                    'owner_ids': [''],
                    'websocket': {'enabled': False},
                    'message': {'use_markdown': True},
                    'identity': {
                        'use_union_id_for_group': False,
                        'use_union_id_for_channel': False,
                    },
                    'welcome': {
                        'group_welcome': False,
                        'new_user_welcome': False,
                        'friend_add_message': False,
                    },
                    'maintenance': {'enabled': False},
                    'dedup': {'enabled': False},
                    'blacklist': {
                        'user_list': [],
                        'group_list': [],
                    },
                    'non_at_message': {
                        'enabled': False,
                        'group_whitelist': [],
                        'ignore_at_other_bot': False,
                    },
                }
            ],
        }
        with open(os.path.join(tmpdir, 'bot.yaml'), 'w') as f:
            yaml.dump(bots, f)

        yield tmpdir


@pytest.fixture
def config_manager(sample_config_dir):
    """初始化后的 ConfigManager (独立实例, 避免单例污染)"""
    from core.base.config import ConfigManager

    # 重置单例状态以隔离测试
    ConfigManager._instance = None
    mgr = ConfigManager()
    mgr.init(sample_config_dir)
    return mgr


# ==================== Phase 2 Fixtures ====================


@pytest.fixture(autouse=True)
def reset_app_global():
    """每个测试前重置 Application 全局单例"""
    import core.application as _app_mod

    _app_mod._app = None
    yield
    _app_mod._app = None


# ==================== Phase 2: API 测试 Fixtures ====================


def _reset_web_singletons():
    """重置 web 模块的所有模块级全局状态, 确保测试隔离"""
    import web.api as _api
    import web.auth as _auth
    from core.base.config import ConfigManager, cfg

    # 重置 ConfigManager 单例
    ConfigManager._instance = None
    cfg._ready = False

    # 重置 auth 模块全局状态
    _auth.valid_sessions.clear()
    _auth.ip_access_data.clear()
    _auth._last_session_cleanup = 0
    _auth._last_ip_cleanup = 0
    _auth._data_dir = ''
    _auth._ip_file = ''
    _auth._session_file = ''

    # 重置 api 模块全局状态
    _api._bot_manager = None
    _api._base_dir = ''


@pytest.fixture
def api_config_dir():
    """创建临时项目目录，所有 API 写操作必须限制在该目录内。"""
    import os
    import tempfile

    import yaml

    _reset_web_singletons()

    with tempfile.TemporaryDirectory() as tmpdir:
        config_dir = os.path.join(tmpdir, 'config')
        os.makedirs(config_dir, exist_ok=True)

        # settings.yaml
        settings = {
            'server': {'host': '0.0.0.0', 'port': 15200},
            'web': {'admin_password': 'test_pass'},
            'logging': {
                'dir': 'log',
                'insert_interval': 2,
                'batch_size': 0,
                'retention_days': 5,
                'wal_mode': True,
            },
            'pip': {'auto_install': False, 'mirror': ''},
        }
        with open(os.path.join(config_dir, 'settings.yaml'), 'w') as f:
            yaml.dump(settings, f)

        # bot.yaml
        bots = {
            'bots': [
                {
                    'appid': '123456',
                    'secret': 'test_secret_123',
                    'robot_qq': '987654321',
                    'owner_ids': [''],
                    'websocket': {'enabled': False},
                    'message': {'use_markdown': True},
                    'identity': {
                        'use_union_id_for_group': False,
                        'use_union_id_for_channel': False,
                    },
                    'welcome': {
                        'group_welcome': False,
                        'new_user_welcome': False,
                        'friend_add_message': False,
                    },
                    'maintenance': {'enabled': False},
                    'dedup': {'enabled': False},
                    'blacklist': {
                        'user_list': [],
                        'group_list': [],
                    },
                    'non_at_message': {
                        'enabled': False,
                        'group_whitelist': [],
                        'ignore_at_other_bot': False,
                    },
                }
            ],
        }
        with open(os.path.join(config_dir, 'bot.yaml'), 'w') as f:
            yaml.dump(bots, f)

        # 初始化 web auth (需要 base_dir 下存在 data/web/ 目录)
        os.makedirs(os.path.join(tmpdir, 'data', 'web'), exist_ok=True)
        import web.auth as _auth

        _auth.init(tmpdir)

        # 初始化 ConfigManager
        from core.base.config import ConfigManager

        ConfigManager._instance = None
        mgr = ConfigManager()
        mgr.init(config_dir)

        yield tmpdir


@pytest.fixture
def setup_app(api_config_dir):
    """创建 aiohttp Application 并注册 API 路由"""
    from aiohttp import web

    import web.api as _api
    import web.auth as _auth
    from core.base.config import cfg

    # 初始化 cfg (conftest 中 _reset_web_singletons 已清理)
    cfg._ready = False
    cfg.init(os.path.join(api_config_dir, 'config'))

    # 重新初始化 auth (使用测试配置目录)
    _auth.init(api_config_dir)

    # 使用生产环境同一入口设置所有拆分工具模块，防止测试写入真实仓库。
    _api.set_context(None, api_config_dir)

    app = web.Application()
    app.router.add_routes(_api.get_routes())
    return app


@pytest.fixture
async def api_client(setup_app):
    """返回 aiohttp TestClient (不依赖 pytest-aiohttp)"""
    from aiohttp.test_utils import TestClient, TestServer

    server = TestServer(setup_app)
    await server.start_server()
    client = TestClient(server)
    await client.start_server()
    yield client
    await client.close()
    await server.close()


@pytest.fixture
async def auth_cookies(api_client):
    """登录并返回受保护 API 所需的会话 Cookie。"""
    from web.auth import SESSION_COOKIE

    resp = await api_client.post('/api/auth/login', json={'password': 'test_pass'})
    assert resp.status == 200
    assert SESSION_COOKIE in resp.cookies
    cookies = {SESSION_COOKIE: resp.cookies[SESSION_COOKIE].value}
    api_client.session.cookie_jar.clear()
    return cookies
