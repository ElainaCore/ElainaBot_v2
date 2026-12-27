"""面板手动更新与当前进程隔离；测试不访问包索引。"""

import asyncio
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

from core.base import pip_helper as pip
from web.tools._updater import dependencies as updates
from web.tools._updater import handlers
from web.tools._updater.framework import FrameworkUpdater

URL = '/api/update/dependencies'


async def test_update_auth_required(api_client):
    assert (await api_client.get(URL)).status == 401
    assert (await api_client.post(URL)).status == 401


async def test_manual_update_returns_immediately_and_shares_framework_lock(api_client, auth_cookies, monkeypatch):
    updater = handlers._get_updater()
    entered = threading.Event()
    release = threading.Event()

    def prepare(root, cancel):
        assert root == updater.base_dir
        entered.set()
        assert release.wait(5)
        return True

    monkeypatch.setattr(updates, 'prepare_dependencies', prepare)
    monkeypatch.setattr(pip, '_auto_install_enabled', lambda: False)
    payload = {'package': 'ignored', 'auto_restart': True}
    try:
        response = await api_client.post(URL, cookies=auth_cookies, json=payload)
        assert response.status == 202
        assert (await response.json())['data']['is_updating']
        assert await asyncio.to_thread(entered.wait, 2)
        state = await (await api_client.get(URL, cookies=auth_cookies)).json()
        assert state['data']['stage'] == 'running'
        assert (await api_client.post(URL, cookies=auth_cookies)).status == 409
        assert (await api_client.post('/api/update/start', cookies=auth_cookies)).status == 409
        assert (await api_client.get('/api/update/version', cookies=auth_cookies)).status == 200
    finally:
        release.set()
        if updater.dependencies._job:
            await asyncio.wait_for(updater.dependencies._job, 2)
    state = await (await api_client.get(URL, cookies=auth_cookies)).json()
    assert state['data']['stage'] == 'completed' and state['data']['restart_required']
    assert updater.progress['stage'] == 'idle'
    with updater.reserve_update():
        assert (await api_client.post(URL, cookies=auth_cookies)).status == 409


async def test_shutdown_cancels_inflight_pip_and_releases_lock(tmp_path, monkeypatch):
    def wait(root, cancel):
        assert cancel.wait(3)
        raise asyncio.CancelledError

    monkeypatch.setattr(updates, 'prepare_dependencies', wait)
    updater = FrameworkUpdater(str(tmp_path))
    updater.dependencies.start(updater.reserve_update())
    await asyncio.wait_for(updater.dependencies.stop(None), 2)
    assert not updater.is_update_reserved()
    assert updater.dependencies.status['stage'] == 'failed'


@pytest.fixture
def installation(tmp_path, monkeypatch):
    manifest = tmp_path / 'requirements.txt'
    manifest.write_text('elaina-sample>=1\n', encoding='utf-8')
    monkeypatch.setattr(pip, '_ACTIVE_ENV', None)
    monkeypatch.setattr(pip, '_mirror_attempts', lambda: [None])
    monkeypatch.setattr(pip, '_auto_install_enabled', lambda: False)

    def install(cmd, name, summary, *, cancel):
        assert '--upgrade' in cmd and cmd[-2:] == ['-r', str(manifest)]
        target = Path(cmd[cmd.index('--target') + 1])
        assert target.is_relative_to(pip.framework_env_root(tmp_path))
        assert not target.exists()
        info = target / 'elaina_sample-2.0.dist-info'
        info.mkdir(parents=True)
        (info / 'METADATA').write_text('Name: elaina-sample\nVersion: 2.0\n', encoding='utf-8')
        (target / 'elaina_sample.py').write_text('value = 2\n', encoding='utf-8')
        return 0, ''

    monkeypatch.setattr(pip, '_pip_install_sync', install)
    monkeypatch.setattr(updates, '_PROBE', 'import sys; sys.path.insert(0, sys.argv[1]); import elaina_sample; assert elaina_sample.value == 2')
    return tmp_path


def test_new_environment_visible_only_on_next_start(installation):
    root = installation
    original_paths = list(sys.path)
    assert updates.prepare_dependencies(root, threading.Event())
    chosen = pip.selected_framework_env(root)
    assert chosen.is_dir() and sys.path == original_paths
    assert str(chosen) not in pip._subprocess_env().get('PYTHONPATH', '').split(os.pathsep)
    # 在独立进程中模拟启动器，验证手动更新版优先于旧的免 root 安装目录。
    helper = root / 'core/base/pip_helper.py'
    helper.parent.mkdir(parents=True)
    shutil.copy2(pip.__file__, helper)
    (root / '.pydeps/elaina_sample.py').write_text('value = 1\n', encoding='utf-8')
    probe = """
import os, runpy, sys
scope = runpy.run_path(sys.argv[1])
import elaina_sample
assert elaina_sample.value == 2
assert scope['_subprocess_env']()['PYTHONPATH'].split(os.pathsep)[0] == sys.argv[2]
"""
    subprocess.run([sys.executable, '-B', '-c', probe, str(helper), str(chosen)], check=True, timeout=15)


@pytest.mark.parametrize('failure', ['pip', 'import', 'publish'])
async def test_failure_preserves_previously_selected_environment(installation, monkeypatch, failure):
    root = installation
    assert updates.prepare_dependencies(root, threading.Event())
    selected = pip.selected_framework_env(root)
    if failure == 'pip':
        monkeypatch.setattr(pip, '_pip_install_sync', Mock(return_value=(1, 'failed')))
    elif failure == 'import':
        monkeypatch.setattr(updates, '_PROBE', 'raise ImportError("incomplete")')
    else:
        monkeypatch.setattr(updates.os, 'replace', Mock(side_effect=PermissionError('busy')))
    updater = FrameworkUpdater(str(root))
    updater.dependencies.start(updater.reserve_update())
    await asyncio.wait_for(updater.dependencies._job, 5)
    assert updater.dependencies.status['stage'] == 'failed'
    assert pip.selected_framework_env(root) == selected
    assert {p.name for p in selected.parent.iterdir()} == {'current', selected.name}
    assert not updater.is_update_reserved()


def test_no_change_or_downgrade_never_replaces_active_files(installation, monkeypatch):
    root = installation
    monkeypatch.setattr(updates.metadata, 'version', lambda name: '2.0')
    assert not updates.prepare_dependencies(root, threading.Event())
    assert pip.selected_framework_env(root) is None
    monkeypatch.setattr(updates.metadata, 'version', lambda name: '3.0')
    with pytest.raises(updates.DependencyUpdateError, match='降至'):
        updates.prepare_dependencies(root, threading.Event())
    assert pip.selected_framework_env(root) is None


def test_update_does_not_overwrite_or_back_up_dependency_environments(tmp_path):
    updater = FrameworkUpdater(str(tmp_path))
    directory = pip.framework_env_root(tmp_path)
    directory.mkdir(parents=True)
    (directory / 'current').write_text('../outside')
    assert pip.selected_framework_env(tmp_path) is None
    assert updater._should_skip('.pydeps/.framework/current')
    assert all('.pydeps' not in file.parts for file, _ in updater._backup_files('log'))


def test_followup_update_keeps_in_use_environment_and_discards_stale_versions(installation, monkeypatch):
    root = installation
    assert updates.prepare_dependencies(root, threading.Event())
    active = pip.selected_framework_env(root)
    monkeypatch.setattr(pip, '_ACTIVE_ENV', active)
    assert updates.prepare_dependencies(root, threading.Event())
    previous = pip.selected_framework_env(root)
    assert active != previous and active.is_dir()

    # 同一次运行期间再次手动更新，运行中的旧文件仍可被延迟导入。
    assert updates.prepare_dependencies(root, threading.Event())
    selected = pip.selected_framework_env(root)
    assert selected != previous and not previous.exists()
    assert active.is_dir() and selected.is_dir()

    monkeypatch.setattr(updates.metadata, 'version', lambda name: '2.0')
    assert not updates.prepare_dependencies(root, threading.Event())
    assert pip.selected_framework_env(root) == active
    assert active.is_dir() and not selected.exists()


def test_manual_update_checks_every_package_before_publishing(installation, monkeypatch):
    install = updates._install

    def with_older_indirect_package(*args):
        target = install(*args)
        info = target / 'later-1.0.dist-info'
        info.mkdir()
        (info / 'METADATA').write_text('Name: later\nVersion: 1.0\n')
        return target

    monkeypatch.setattr(updates, '_install', with_older_indirect_package)
    monkeypatch.setattr(updates.metadata, 'version', lambda name: '3.0' if name == 'later' else '1.0')
    with pytest.raises(updates.DependencyUpdateError, match='later'):
        updates.prepare_dependencies(installation, threading.Event())
    assert pip.selected_framework_env(installation) is None
