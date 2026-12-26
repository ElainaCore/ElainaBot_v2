"""市场切换模块版本时的停机和回滚。"""

import asyncio
import io
import json
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from core.application import Application
from core.module.hook import HookManager
from core.module.manager import ModuleManager
from web.tools._market import install
from web.tools._plugin_mgr import config, module
from web.tools._zipsafe import extension_install_lock

_OLD = "def setup(ctx): return 'old'\n"
_NEW = """from pathlib import Path

def setup(ctx):
    (Path(ctx.module_dir).parent / 'new_started').touch()
    return 'new'
"""


class MarketModuleShutdownTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.target = self.root / 'market_demo'
        self.app = Application()
        self.mm = self.app._module_manager = ModuleManager(self.root, HookManager())
        self.addAsyncCleanup(self.mm.shutdown)
        self.enterContext(patch('core.application.shutdown_pool'))
        self.current_app = self.enterContext(patch.object(install, 'get_app', return_value=self.app))
        self.enterContext(patch.object(install, '_modules_dir', return_value=self.root))
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as package:
            package.writestr('repo/modules/market_demo/main.py', _NEW)
        self.download = self.enterContext(patch.object(install, '_download_repo_zip', return_value=archive.getvalue()))
        self.deps = self.enterContext(patch('core.module.manager._install_deps', return_value=True))
        self.deps_stopped = asyncio.Event()

    async def _enable_old(self, name):
        folder = self.root / name
        folder.mkdir()
        (folder / 'main.py').write_text(_OLD, encoding='utf-8')
        self.mm.discover_module(name)
        self.assertTrue(await self.mm.enable(name))

    async def _shutdown_during_install(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_deps(*args, **kwargs):
            started.set()
            try:
                await release.wait()
                return True
            finally:
                self.deps_stopped.set()

        self.deps.side_effect = slow_deps
        task = asyncio.create_task(install._install_module('https://example.invalid/repo', self.target.name))
        try:
            await asyncio.wait_for(started.wait(), 3)
            await asyncio.wait_for(self.app.shutdown(), 1)
            self.assertFalse(any(info['enabled'] for info in self.mm.list_modules()))
        finally:
            release.set()
            (result,) = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)
        # 市场将激活失败转成失败响应，取消则直接传播。
        if not isinstance(result, asyncio.CancelledError):
            self.assertIsInstance(result, dict)
            self.assertFalse(result['success'])
        self.assertFalse(self.mm.is_enabled(self.target.name))
        self.assertFalse((self.root / 'new_started').exists())

    async def test_shutdown_during_first_install(self):
        await self._enable_old('market_neighbor')
        neighbor = self.mm.get_module('market_neighbor')
        neighbor.teardown = AsyncMock()
        await self._shutdown_during_install()
        neighbor.teardown.assert_awaited_once()
        self.assertFalse(self.target.exists())
        self.assertNotIn(self.target.name, [info['name'] for info in self.mm.list_modules()])
        self.assertFalse(ModuleManager(self.root, HookManager()).is_module_enabled_persist(self.target.name))

    async def test_shutdown_during_update_restores_enabled_version(self):
        await self._enable_old(self.target.name)
        await self._shutdown_during_install()
        self.assertEqual((self.target / 'main.py').read_text(encoding='utf-8'), _OLD)
        self.assertTrue(ModuleManager(self.root, HookManager()).is_module_enabled_persist(self.target.name))

    async def test_shutdown_releases_install_before_http_stops(self):
        # HTTP 在模块卸载前关闭，等待请求完成时，启用任务必须已经收到取消。
        async def stop_http(timeout):
            await asyncio.wait_for(self.deps_stopped.wait(), 0.5)

        self.app._http_server = SimpleNamespace(stop=stop_http)
        await self._shutdown_during_install()

    async def test_closing_rejects_toggle_and_uninstall_without_touching_files(self):
        await self._enable_old(self.target.name)
        self.mm.begin_shutdown()
        body = {'name': self.target.name, 'action': 'disable', 'type': 'module'}
        request = SimpleNamespace(json=AsyncMock(return_value=body))
        with (
            patch.object(module, 'bot_manager', return_value=self.app),
            patch.object(module, 'get_mm', return_value=self.mm),
            patch.object(module, 'modules_dir', return_value=self.root),
        ):
            response = await module.handle_module_toggle(request)
            self.assertEqual(response.status, 503)
        response = await install.handle_market_uninstall(request)
        self.assertFalse(json.loads(response.body)['success'])
        self.assertEqual(self.mm.get(self.target.name), 'old')
        self.assertTrue(self.mm.is_module_enabled_persist(self.target.name))
        self.assertTrue((self.target / 'main.py').exists())

    async def test_update_activates_new_version(self):
        await self._enable_old(self.target.name)
        result = await install._install_module('https://example.invalid/repo', self.target.name)
        self.assertTrue(result['success'], result)
        self.assertEqual(self.mm.get(self.target.name), 'new')
        self.assertTrue(ModuleManager(self.root, HookManager()).is_module_enabled_persist(self.target.name))

    async def test_download_finishing_after_restart_cannot_replace_module(self):
        await self._enable_old(self.target.name)
        replacement = ModuleManager(self.root, HookManager())

        async def restart_during_download(*args):
            await self.app.shutdown()
            self.current_app.return_value = SimpleNamespace(module_manager=replacement)
            return self.download.return_value

        self.download.side_effect = restart_during_download
        result = await install._install_module('https://example.invalid/repo', self.target.name)
        self.assertFalse(result['success'])
        self.assertEqual((self.target / 'main.py').read_text(encoding='utf-8'), _OLD)
        self.assertFalse(replacement.is_enabled(self.target.name))
        self.assertFalse(list(self.root.glob('__update-*')))

    async def test_uninstall_without_app_cannot_remove_module(self):
        await self._enable_old(self.target.name)
        await self.app.shutdown()
        self.current_app.return_value = None
        request = SimpleNamespace(json=AsyncMock(return_value={'name': self.target.name, 'type': 'module'}))
        response = await install.handle_market_uninstall(request)
        self.assertFalse(json.loads(response.body)['success'])
        self.assertTrue((self.target / 'main.py').exists())

    async def test_config_save_waits_for_market_switch_before_reloading(self):
        await self._enable_old(self.target.name)
        path = self.target / 'data' / 'config.json'
        request = SimpleNamespace(json=AsyncMock(return_value={'path': str(path), 'content': '{}', 'format': 'json'}))
        with (
            patch.object(config, 'modules_dir', return_value=self.root),
            patch.object(config, 'get_mm', return_value=self.mm),
            patch.object(config, 'validate_config_path', return_value=(str(path), None)),
        ):
            async with extension_install_lock(self.target):
                save = asyncio.create_task(config.handle_save_config(request))
                await asyncio.sleep(0)
                self.assertFalse(path.exists())
                self.assertFalse(save.done())
                (self.target / 'main.py').write_text(_NEW, encoding='utf-8')
            response = await asyncio.wait_for(save, 2)
        self.assertTrue(json.loads(response.body)['success'])
        self.assertEqual(self.mm.get(self.target.name), 'new')
        self.assertEqual(path.read_text(encoding='utf-8'), '{}')
