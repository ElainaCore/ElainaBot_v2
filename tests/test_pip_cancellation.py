"""只执行本地 Python 测试进程，验证异步依赖安装的取消与回收。"""

import asyncio
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import psutil

from core.base import pip_helper
from core.module.hook import HookManager
from core.module.manager import ModuleManager


class PipCancellationTests(IsolatedAsyncioTestCase):
    async def test_shutdown_reaps_installer_before_module_rollback(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        folder = root / 'slow_install'
        folder.mkdir()
        (folder / 'main.py').write_text('', encoding='utf-8')
        (folder / 'requirements.txt').write_text('elaina-test-missing-package', encoding='utf-8')
        marker = root / 'started'
        # Windows 的虚拟环境可能先启动 python.exe 包装进程，记录实际运行任务的 PID。
        code = 'import os, pathlib, sys, time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(8)'
        command = [sys.executable, '-B', '-c', code, str(marker)]
        self.enterContext(patch.object(pip_helper, '_auto_install_enabled', return_value=True))
        self.enterContext(patch.object(pip_helper, '_mirror_attempts', return_value=[None, '']))
        self.enterContext(patch('core.base.pip_helper.importlib.util.find_spec', return_value=True))
        build = self.enterContext(patch.object(pip_helper, '_build_cmd', return_value=command))
        mm = ModuleManager(root, HookManager())
        mm.discover_module(folder.name)
        task = asyncio.create_task(mm.enable(folder.name))
        try:
            async with asyncio.timeout(3):
                while not marker.exists() or not marker.stat().st_size:
                    await asyncio.sleep(0.02)
            pid = int(marker.read_text(encoding='utf-8'))
            self.assertTrue(psutil.pid_exists(pid))
            await asyncio.wait_for(mm.shutdown(), 3)
            self.assertFalse(psutil.pid_exists(pid))
            self.assertFalse(await task)
            self.assertFalse(mm.is_enabled(folder.name))
            build.assert_called_once()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_cancelling_queued_install_does_not_wait_for_unrelated_worker(self):
        release = threading.Event()
        executor = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.enterContext(patch.object(pip_helper, '_executor', return_value=executor))
        install = self.enterContext(patch.object(pip_helper, '_install_requirements_sync'))
        other = executor.submit(release.wait, 5)
        try:
            queued = asyncio.create_task(pip_helper.install_requirements('queued', 'unused'))
            await asyncio.sleep(0)
            queued.cancel()
            done, _ = await asyncio.wait((queued,), timeout=1)
            self.assertIn(queued, done)
            self.assertTrue(queued.cancelled())
            self.assertFalse(other.done())
        finally:
            release.set()
            await asyncio.wrap_future(other)
        install.assert_not_called()

    async def test_completed_process_preserves_status_and_stderr(self):
        command = [sys.executable, '-c', 'import sys; print("diagnostic", file=sys.stderr); sys.exit(7)']
        result = await asyncio.to_thread(pip_helper._pip_install_sync, command, 'probe', cancel=threading.Event())
        self.assertEqual(result, (7, 'diagnostic'))

    async def test_worker_error_cannot_replace_callers_cancellation(self):
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def worker(name, path, no_cache, cancel):
            loop.call_soon_threadsafe(started.set)
            if not cancel.wait(3):
                raise AssertionError('installer did not receive cancellation')
            raise OSError('cleanup failed')

        with patch.object(pip_helper, '_install_requirements_sync', worker):
            job = asyncio.create_task(pip_helper.install_requirements('busy', 'unused'))
            await asyncio.wait_for(started.wait(), 2)
            job.cancel('request cancelled')
            with self.assertRaisesRegex(asyncio.CancelledError, 'request cancelled') as caught:
                await job
        self.assertIsInstance(caught.exception.__cause__, OSError)
