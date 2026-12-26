"""模块启停与应用关闭并发时的生命周期回归测试。"""

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from core.module import manager
from core.module.hook import HookManager


class ModuleShutdownTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.hooks = HookManager()
        self.mm = manager.ModuleManager(self.root, self.hooks)
        self.modules = {}
        for name in ('busy', 'other'):
            path = self.root / name
            path.mkdir()
            (path / 'main.py').write_text('', encoding='utf-8')
            self.mm.discover_module(name)
            self.modules[name] = SimpleNamespace(setup=AsyncMock(return_value=True), teardown=AsyncMock())
        self.busy = self.modules['busy']
        self.enterContext(patch.object(self.mm, '_import_module', side_effect=lambda name, path: self.modules[name]))
        self.install = self.enterContext(patch.object(manager, '_install_deps', return_value=True))
        self.enterContext(patch.object(manager, '_SHUTDOWN_TIMEOUT', 0.05))
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def _block(self, *args, **kwargs):
        self.started.set()
        await self.release.wait()
        return True

    async def _shutdown_during(self, operation):
        self.assertTrue(await self.mm.enable('other', _skip_deps=True))
        task = asyncio.create_task(operation('busy'))
        try:
            await asyncio.wait_for(self.started.wait(), timeout=2)
            await asyncio.wait_for(self.mm.shutdown(), timeout=2)
            self.modules['other'].teardown.assert_awaited_once()
            self.assertFalse(self.mm.is_enabled('other'))
        finally:
            self.release.set()
            (result,) = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=2)
        self.assertFalse(self.mm.is_enabled('busy'))
        self.assertIsNone(self.mm.get_context('busy'))
        if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
            raise result
        return result

    async def test_shutdown_during_dependency_install(self):
        self.install.side_effect = self._block
        result = await self._shutdown_during(self.mm.enable)
        self.assertTrue(result is False or isinstance(result, asyncio.CancelledError))
        self.busy.setup.assert_not_awaited()
        self.assertFalse(self.mm.is_module_enabled_persist('busy'))

    async def test_shutdown_during_setup_removes_hooks(self):
        async def setup(ctx):
            ctx.register_hook('before_send', AsyncMock())
            return await self._block()

        self.busy.setup.side_effect = setup
        result = await self._shutdown_during(self.mm.enable)
        self.assertTrue(result is False or isinstance(result, asyncio.CancelledError))
        self.assertFalse(self.hooks.has('before_send'))
        self.busy.teardown.assert_awaited_once()
        self.assertFalse(self.mm.is_module_enabled_persist('busy'))

    async def test_shutdown_during_setup_with_slow_cleanup(self):
        self.busy.setup.side_effect = self._block
        self.busy.teardown.side_effect = self._block
        await self._shutdown_during(self.mm.enable)
        self.busy.teardown.assert_awaited_once()

    async def _ignore_cancellation(self, ctx):
        try:
            return await self._block()
        except asyncio.CancelledError:
            return True

    async def test_setup_cannot_publish_after_shutdown(self):
        self.busy.setup.side_effect = self._ignore_cancellation
        self.busy.teardown_on_shutdown = AsyncMock()
        self.assertFalse(await self._shutdown_during(self.mm.enable))
        self.busy.teardown_on_shutdown.assert_awaited_once()
        self.busy.teardown.assert_not_awaited()
        self.assertFalse(self.mm.is_module_enabled_persist('busy'))

    async def test_user_cancellation_is_propagated_even_if_setup_returns(self):
        self.busy.setup.side_effect = self._ignore_cancellation
        task = asyncio.create_task(self.mm.enable('busy'))
        await asyncio.wait_for(self.started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.busy.teardown.assert_awaited_once()
        self.assertFalse(self.mm.is_enabled('busy'))
        self.assertFalse(self.mm.is_module_enabled_persist('busy'))

    async def test_shutdown_during_disable_does_not_repeat_teardown(self):
        self.assertTrue(await self.mm.enable('busy'))
        self.busy.teardown.side_effect = self._block
        await self._shutdown_during(self.mm.disable)
        self.busy.teardown.assert_awaited_once()

    async def test_disable_waits_for_same_module_enable(self):
        self.busy.setup.side_effect = self._block
        async with asyncio.timeout(2):
            enabling = asyncio.create_task(self.mm.enable('busy'))
            await self.started.wait()
            disabling = asyncio.create_task(self.mm.disable('busy'))
            await asyncio.sleep(0)
            self.assertFalse(disabling.done())
            self.release.set()
            self.assertTrue(await enabling)
            self.assertTrue(await disabling)
        self.busy.setup.assert_awaited_once()
        self.busy.teardown.assert_awaited_once()
        self.assertFalse(self.mm.is_enabled('busy'))
        self.assertFalse(self.mm.is_module_enabled_persist('busy'))

    async def test_independent_modules_can_start_concurrently(self):
        self.busy.setup.side_effect = self._block
        task = asyncio.create_task(self.mm.enable('busy'))
        try:
            await asyncio.wait_for(self.started.wait(), 2)
            self.assertTrue(await asyncio.wait_for(self.mm.enable('other'), 1))
            self.assertTrue(await self.mm.disable('other'))
            self.assertFalse(task.done())
        finally:
            self.release.set()
            await task
            await self.mm.shutdown()

    async def test_shutdown_rejects_new_enable_and_keeps_saved_state(self):
        self.assertTrue(await self.mm.enable('busy'))
        await self.mm.shutdown()
        self.assertFalse(await self.mm.enable('other'))
        self.modules['other'].setup.assert_not_awaited()
        self.assertFalse(self.mm.is_enabled('busy'))
        restored = manager.ModuleManager(self.root, HookManager())
        self.assertTrue(restored.is_module_enabled_persist('busy'))
        self.assertFalse(restored.is_module_enabled_persist('other'))
