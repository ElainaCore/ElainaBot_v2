"""框架启动策略和重启生命周期的回归测试。"""

import asyncio
import os
import subprocess
import sys
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core import application
from core.base import pip_helper
from core.base.cache import ExpiringCache
from web.tools._updater.framework import FrameworkUpdater


def test_entry_preserves_ssl_defaults():
    probe = """
import ssl
factory = ssl.create_default_context
import main
assert ssl.create_default_context is factory
ctx = ssl.create_default_context()
assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED
"""
    subprocess.run([sys.executable, '-B', '-c', probe], check=True, timeout=15)


@pytest.mark.parametrize('platform, disabled', [('win32', True), ('linux', False)])
def test_panel_transfer_policy_after_aiohttp_import(monkeypatch, platform, disabled):
    import aiohttp.web_fileresponse as file_response

    from web import setup

    monkeypatch.delenv('AIOHTTP_NOSENDFILE', raising=False)
    monkeypatch.setattr(file_response, 'NOSENDFILE', False)
    monkeypatch.setattr(setup.sys, 'platform', platform)
    setup._disable_sendfile_on_windows()
    assert file_response.NOSENDFILE is disabled
    assert os.environ.get('AIOHTTP_NOSENDFILE') == ('1' if disabled else None)


@pytest.mark.parametrize('auto', [True, False])
def test_bootstrap_and_launcher_reuse_installed_framework_versions(auto, monkeypatch, tmp_path, caplog):
    manifest = tmp_path / 'requirements.txt'
    manifest.write_text('sample>=2.0\nunchanged>=1.0\n')
    monkeypatch.setattr(pip_helper, '_ROOT_DIR', str(tmp_path))
    monkeypatch.setattr(pip_helper, '_auto_install_enabled', lambda: auto)
    monkeypatch.setattr(pip_helper._metadata, 'distribution', lambda name: SimpleNamespace(version='1.0'))
    install = Mock(return_value=True)
    monkeypatch.setattr(pip_helper, '_install_packages', install)
    assert pip_helper._prepare_launcher_dependencies()
    assert 'sample 已安装' not in caplog.text
    pip_helper.ensure_framework_dependencies()
    install.assert_not_called()
    assert caplog.text.count('sample 已安装 1.0') == 1
    assert 'unchanged' not in caplog.text
    assert not pip_helper.all_requirements_met(str(manifest))
    caplog.clear()
    assert pip_helper._prepare_launcher_dependencies(setup_only=True)
    assert caplog.text.count('sample 已安装 1.0') == 1
    install.assert_not_called()


def test_cache_accounting_preserves_legacy_byte_weights():
    for capacity in (100, 1024**2 - 1, 1024**2, 2 * 1024**2):
        expected = 1 if capacity >= 1024**2 else 384
        assert ExpiringCache(capacity, max_entries=10).budget.unit_bytes == expected
        assert ExpiringCache(capacity).budget.unit_bytes == 384
        assert ExpiringCache(capacity, max_entries=10, unit_bytes=64).budget.unit_bytes == 64
        cache = ExpiringCache(capacity, max_entries=2, unit_bytes=1)
        assert cache.budget.unit_bytes == 1
        cache.put('a', 1, 5, weight=capacity)
        cache.put('b', 2, 5)
        assert cache.get('a') is None and cache.get('b') == 2


@pytest.fixture
async def runtime(monkeypatch):
    app = application.Application()
    ready = asyncio.Event()
    monkeypatch.setattr(application.cfg, 'init', Mock())
    monkeypatch.setattr(asyncio.get_running_loop(), 'set_default_executor', Mock())
    monkeypatch.setattr(application, 'PluginContextExecutor', Mock())
    monkeypatch.setattr(app, '_install_signal_handlers', ready.set)
    monkeypatch.setattr(app, '_start_services', AsyncMock())
    return app, ready


async def test_upload_restart_on_background_thread(runtime, tmp_path):
    archive = tmp_path / 'update.zip'
    with zipfile.ZipFile(archive, 'w') as bundle:
        bundle.writestr('release/example.txt', 'updated')
    updater = FrameworkUpdater(str(tmp_path))
    loop = asyncio.get_running_loop()
    app, ready = runtime
    assert not app.request_restart()
    previous = loop.get_debug()
    loop.set_debug(True)
    waiter = asyncio.create_task(app.start())
    try:
        await asyncio.wait_for(ready.wait(), 2)
        result = await asyncio.to_thread(updater.update_from_upload, archive, 'v2', skip_backup=True, auto_restart=True)
        assert result['success'] and (tmp_path / 'example.txt').read_text() == 'updated'
        assert await asyncio.wait_for(waiter, 2) is True
        assert not app.request_restart()
    finally:
        loop.set_debug(previous)
        if not waiter.done():
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)


async def test_restart_during_startup_and_external_shutdown(runtime, monkeypatch):
    app, ready = runtime

    async def startup():
        assert application.get_app() is app
        assert await asyncio.to_thread(application.request_restart)

    monkeypatch.setattr(app, '_start_services', startup)
    assert await asyncio.wait_for(app.start(), 2) is True
    assert not application.request_restart()
    assert application.get_app() is None

    ready.clear()

    async def start_again():
        assert application.get_app() is app

    monkeypatch.setattr(app, '_start_services', start_again)
    second = asyncio.create_task(app.start())
    await asyncio.wait_for(ready.wait(), 2)
    await app.shutdown()
    assert await asyncio.wait_for(second, 2) is False
    assert application.get_app() is None


async def test_failed_startup_releases_application(runtime, monkeypatch):
    app, _ = runtime

    async def fail():
        raise RuntimeError('port busy')

    monkeypatch.setattr(app, '_start_services', fail)
    with pytest.raises(RuntimeError, match='port busy'):
        await app.start()
    assert not app.request_restart()
    assert application.get_app() is None


async def test_existing_extensions_can_still_request_exit(runtime):
    app, ready = runtime
    task = asyncio.create_task(app.start())
    await asyncio.wait_for(ready.wait(), 2)
    assert app._stop_event is not None and not app._stop_event.is_set()
    app._restart_requested = True
    app._stop_event.set()
    assert await asyncio.wait_for(task, 2) is True
