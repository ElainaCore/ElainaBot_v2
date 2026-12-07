import hashlib
import json
import runpy
import ssl
from pathlib import Path

import pytest


@pytest.fixture
def migrate(monkeypatch):
    # main.py 配置进程级 SSL；测试完成后恢复测试进程环境。
    monkeypatch.setattr(ssl, 'create_default_context', ssl.create_default_context)
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / 'main.py'))['_migrate_deprecated_files']


def test_startup_removes_only_known_files_once(tmp_path, migrate):
    (tmp_path / 'web').mkdir()
    known = b'FROM original\n'
    digest = hashlib.sha256(known).hexdigest()
    (tmp_path / 'web/deprecated_files.json').write_text(json.dumps({'Dockerfile': digest, 'install.sh': digest}))
    docker = tmp_path / 'Dockerfile'
    old = tmp_path / 'install.sh'
    docker.write_bytes(b'FROM custom\n')
    old.write_bytes(known.replace(b'\n', b'\r\n'))
    migrate(tmp_path)
    assert docker.read_bytes() == b'FROM custom\n'
    assert not old.exists()
    old.write_bytes(known)
    migrate(tmp_path)
    assert old.read_bytes() == known


def test_damaged_manifest_returns_to_startup(tmp_path, migrate, caplog):
    (tmp_path / 'web').mkdir()
    (tmp_path / 'web/deprecated_files.json').write_text('{')
    migrate(tmp_path)
    assert 'deprecated_files.json' in caplog.text


def test_locked_deprecated_file_is_retried_on_next_start(tmp_path, migrate, monkeypatch):
    (tmp_path / 'web').mkdir()
    legacy = tmp_path / 'Dockerfile'
    legacy.write_bytes(b'FROM original')
    manifest = {'Dockerfile': hashlib.sha256(legacy.read_bytes()).hexdigest()}
    (tmp_path / 'web/deprecated_files.json').write_text(json.dumps(manifest))
    with monkeypatch.context() as blocked:
        def locked(path):
            raise PermissionError(path)

        blocked.setattr(Path, 'unlink', locked)
        migrate(tmp_path)
    assert legacy.is_file()
    migrate(tmp_path)
    assert not legacy.exists()
