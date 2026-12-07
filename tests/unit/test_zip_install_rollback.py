import asyncio
import io
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from web.tools import _zipsafe
from web.tools._plugin_mgr import module


def archive(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return data.getvalue()


@pytest.mark.parametrize('failed_steps', [{1}, {2}, {2, 3}, set()], ids=['move-old', 'install', 'restore', 'success'])
def test_directory_swap_preserves_old_files_on_failure(tmp_path, monkeypatch, failed_steps):
    target = tmp_path / 'addon'
    target.mkdir()
    (target / 'old.txt').write_bytes(b'original')
    rename = os.rename
    step = 0

    def rename_with_failure(src, dst):
        nonlocal step
        step += 1
        if step in failed_steps:
            raise PermissionError(f'move {step} failed')
        return rename(src, dst)

    monkeypatch.setattr(_zipsafe.os, 'rename', rename_with_failure)
    with zipfile.ZipFile(io.BytesIO(archive({'package/new.txt': 'updated'}))) as zf:
        if not failed_steps:
            _zipsafe.replace_dir_from_zip(zf, str(target), 'package')
            assert (target / 'new.txt').read_bytes() == b'updated'
            assert not (target / 'old.txt').exists()
        elif 3 in failed_steps:
            with pytest.raises(RuntimeError) as exc:
                _zipsafe.replace_dir_from_zip(zf, str(target), 'package')
            (backup,) = tmp_path.glob('__update-old-*/addon')
            assert (backup / 'old.txt').read_bytes() == b'original'
            assert str(backup) in str(exc.value)
            assert not target.exists()
        else:
            with pytest.raises(PermissionError):
                _zipsafe.replace_dir_from_zip(zf, str(target), 'package')
            assert (target / 'old.txt').read_bytes() == b'original'
            assert not (target / 'new.txt').exists()
    assert not [path for path in tmp_path.glob('__update-*') if not path.name.startswith('__update-old-')]
    if 3 not in failed_steps:
        assert not list(tmp_path.glob('__update-old-*'))


def upload_module(files):
    read_chunk = AsyncMock(side_effect=[archive(files), b''])
    field = SimpleNamespace(name='file', filename='addon.zip', read_chunk=read_chunk)
    reader = SimpleNamespace(next=AsyncMock(return_value=field))
    return asyncio.run(module.handle_module_upload(SimpleNamespace(multipart=AsyncMock(return_value=reader))))


def test_module_rejects_missing_entry_before_stopping_or_swapping(tmp_path, monkeypatch):
    target = tmp_path / 'addon'
    target.mkdir()
    (target / 'main.py').write_bytes(b'# original')
    manager = SimpleNamespace(disable=AsyncMock())
    monkeypatch.setattr(module, 'modules_dir', lambda: str(tmp_path))
    monkeypatch.setattr(module, 'get_mm', lambda: manager)

    response = upload_module({'assets/config.json': '{}', 'helper.py': '# missing entry'})
    assert response.status == 400
    manager.disable.assert_not_called()
    assert (target / 'main.py').read_bytes() == b'# original'
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize('prefix, manifest', [('', False), ('package/', True)])
def test_module_selects_directory_with_main_py(tmp_path, monkeypatch, prefix, manifest):
    files = {prefix + 'main.py': '# valid entry', prefix + 'helpers/util.py': '# helper'}
    if manifest:
        files[prefix + 'module.json'] = '{"name": "existing-name"}'
    else:
        files[prefix + 'config.json'] = '{}'
    monkeypatch.setattr(module, 'modules_dir', lambda: str(tmp_path))
    monkeypatch.setattr(module, 'get_mm', lambda: None)
    response = upload_module(files)
    name = 'existing-name' if manifest else 'addon'

    assert response.status == 200
    assert json.loads(response.text)['module_name'] == name
    assert (tmp_path / name / 'main.py').read_bytes() == b'# valid entry'
    assert (tmp_path / name / 'helpers' / 'util.py').is_file()


def test_module_restarts_old_instance_after_failed_install(tmp_path, monkeypatch):
    target = tmp_path / 'addon'
    target.mkdir()
    (target / 'main.py').write_bytes(b'# original')
    manager = SimpleNamespace(disable=AsyncMock(return_value=True), enable=AsyncMock(return_value=True))
    monkeypatch.setattr(module, 'modules_dir', lambda: str(tmp_path))
    monkeypatch.setattr(module, 'get_mm', lambda: manager)
    rename = os.rename

    def fail_install(src, dst):
        if Path(src).parent == tmp_path and Path(dst) == target:
            raise PermissionError('install failed')
        return rename(src, dst)

    monkeypatch.setattr(_zipsafe.os, 'rename', fail_install)
    response = upload_module({'main.py': '# update', 'config.json': '{}'})
    assert response.status == 500
    manager.enable.assert_awaited_once_with('addon', _skip_deps=True, _persist=False)
    assert (target / 'main.py').read_bytes() == b'# original'
