import json
import os
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from web.tools._updater.framework import FrameworkUpdater


def _archive(path, entries):
    with zipfile.ZipFile(path, 'w') as archive:
        for name, content in entries.items():
            archive.writestr('release/' + name, content)
    return path


@pytest.fixture
def install(tmp_path):
    root = tmp_path / 'installation'
    root.mkdir()
    updater = FrameworkUpdater(str(root))
    updater.version_file.write_text('{"version": "old"}')
    return FrameworkUpdater(str(root))


def test_failed_second_replacement_restores_files_and_allows_retry(install, tmp_path, monkeypatch):
    root = install.base_dir
    for name in ('first.txt', 'second.txt'):
        (root / name).write_text('old')
    archive = _archive(tmp_path / 'update.zip', {'first.txt': 'v2', 'second.txt': 'v2'})
    replaced = []
    real_replace = os.replace

    def lock_second(src, dst):
        if Path(dst).parent == root and Path(src).parent.name == 'new':
            if replaced:
                raise PermissionError('file in use')
            replaced.append(dst)
        return real_replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'replace', lock_second)
        result = install.update_from_upload(archive, 'v2', skip_backup=True)

    assert len(replaced) == 1
    assert not result['success'] and result['updated'] == 0
    assert 'file in use' in result['message']
    assert all((root / name).read_text() == 'old' for name in ('first.txt', 'second.txt'))
    assert install.current_version == json.loads(install.version_file.read_text())['version'] == 'old'
    assert not list(root.rglob('.elaina-update-*'))

    result = install.update_from_upload(archive, 'v2', skip_backup=True)
    assert result['success'] and result['updated'] == 2
    assert all((root / name).read_text() == 'v2' for name in ('first.txt', 'second.txt'))
    assert install.current_version == json.loads(install.version_file.read_text())['version'] == 'v2'


def test_unwritable_version_record_rolls_back_new_files_and_directories(install, tmp_path, monkeypatch):
    root = install.base_dir
    (root / 'original').write_text('old')
    (root / 'config').mkdir()
    (root / 'config' / 'keep.yaml').write_text('local')
    archive = _archive(tmp_path / 'update.zip', {
        'original': 'changed', 'nested/deeper/added.py': '', 'config/keep.yaml': 'modified',
    })
    real_replace = os.replace

    def lock_version(src, dst):
        if dst == install.version_file:
            assert (root / 'nested/deeper/added.py').is_file()
            raise PermissionError('version file locked')
        return real_replace(src, dst)

    monkeypatch.setattr(os, 'replace', lock_version)
    result = install.apply_update(archive, 'v2', skip_backup=True)
    assert not result['success'] and result['skipped'] == 1
    assert 'version file locked' in result['message']
    assert (root / 'original').read_text() == 'old'
    assert (root / 'config/keep.yaml').read_text() == 'local'
    assert not (root / 'nested').exists()
    assert json.loads(install.version_file.read_text()) == {'version': 'old'}


def test_blocked_restore_reports_path_and_preserves_original(install, tmp_path, monkeypatch):
    root = install.base_dir
    (root / 'original').write_text('old')
    archive = _archive(tmp_path / 'update.zip', {'original': 'new'})
    real_replace = os.replace

    def lock_restore(src, dst):
        if dst == install.version_file or (dst == root / 'original' and Path(src).parent.name == 'old'):
            raise PermissionError('locked')
        return real_replace(src, dst)

    monkeypatch.setattr(os, 'replace', lock_restore)
    result = install.apply_update(archive, 'v2', skip_backup=True)
    assert not result['success']
    saved, = root.glob('.elaina-update-*/old/original')
    assert saved.read_text() == 'old' and str(saved) in result['message']
    assert json.loads(install.version_file.read_text()) == {'version': 'old'}


@pytest.mark.skipif(os.name != 'nt', reason='Windows file locking and read-only attributes')
@pytest.mark.parametrize('condition', ['open-handle', 'read-only'])
def test_windows_file_in_use_preserves_old_install(install, tmp_path, condition):
    root = install.base_dir
    target = root / 'occupied.txt'
    target.write_text('old')
    archive = _archive(tmp_path / 'update.zip', {'occupied.txt': 'new'})
    if condition == 'read-only':
        target.chmod(0o444)
    handle = target.open('rb') if condition == 'open-handle' else None
    try:
        result = install.update_from_upload(archive, 'new', skip_backup=True)
        assert not result['success']
        assert target.read_text() == 'old'
        assert not list(root.rglob('.elaina-update-*'))
        assert install.current_version == 'old'
        if condition == 'read-only':
            assert not os.access(target, os.W_OK)
    finally:
        if handle is not None:
            handle.close()
        target.chmod(0o666)
    assert install.update_from_upload(archive, 'new', skip_backup=True)['success']


async def test_online_update_only_restarts_after_a_successful_install(install, tmp_path, monkeypatch):
    root = install.base_dir
    blocked = root / 'entry'
    blocked.mkdir()
    archive = _archive(tmp_path / 'release.zip', {'entry': 'updated'})
    monkeypatch.setattr('web.tools._updater.framework.detect_environment', lambda: {'writable': True})
    monkeypatch.setattr(install, 'download_update', AsyncMock(return_value=archive))
    restart = Mock()
    monkeypatch.setattr(install, '_trigger_restart', restart)
    assert not (await install.update_to_version('v2', auto_restart=True))['success']
    assert blocked.is_dir() and install.current_version == 'old'
    restart.assert_not_called()

    blocked.rmdir()
    result = await install.update_to_version('v2', auto_restart=True)
    assert result['success'] and result['updated'] == 1
    assert install.current_version == 'v2' and blocked.read_text() == 'updated'
    restart.assert_called_once_with()


@pytest.mark.parametrize('image_version', ['12345678', None], ids=['stamped-image', 'legacy-image'])
async def test_docker_recreation_reads_version_from_code_layer(tmp_path, monkeypatch, image_version):
    monkeypatch.setattr('web.tools._updater.framework.is_docker', lambda: True)
    root = tmp_path / 'app'
    (root / 'data').mkdir(parents=True)
    (root / 'data/version.json').write_text('{"version":"deadbeef"}')
    stamp = root / '.elaina-version.json'
    if image_version:
        stamp.write_text(json.dumps({'version': image_version}))
    updater = FrameworkUpdater(str(root))
    assert updater.get_version_info()['version'] == (image_version or 'unknown')
    bundle = _archive(tmp_path / 'update.zip', {'main.py': 'updated'})
    assert updater.update_from_upload(bundle, 'abcdef12', skip_backup=True)['success']
    assert FrameworkUpdater(str(root)).current_version == 'abcdef12'
    # Recreate from the original image while retaining the data volume.
    (root / 'main.py').unlink()
    if image_version:
        stamp.write_text(json.dumps({'version': image_version}))
    else:
        stamp.unlink()
    rebuilt = FrameworkUpdater(str(root))
    assert rebuilt.get_version_info()['version'] == (image_version or 'unknown')
    monkeypatch.setattr(rebuilt, '_main_commits', AsyncMock(return_value=[{'sha': 'abcdef12'}]))
    assert (await rebuilt.check_for_updates())['has_update']
