import gzip
import hashlib
import json
import runpy
import ssl
import sys
from pathlib import Path

import pytest

ENTRY = Path(__file__).resolve().parents[1] / 'main.py'


@pytest.fixture
def migrate():
    return runpy.run_path(str(ENTRY))['_migrate_deprecated_files']


def test_reading_entry_helpers_preserves_host_settings(monkeypatch):
    factory = ssl.create_default_context
    paths = [p for p in sys.path if p != str(ENTRY.parent)]
    monkeypatch.setattr(sys, 'path', paths.copy())
    monkeypatch.setattr(sys, 'dont_write_bytecode', False)

    runpy.run_path(str(ENTRY))

    assert sys.path == paths
    assert sys.dont_write_bytecode is False
    assert ssl.create_default_context is factory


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


@pytest.mark.parametrize('content', [b'original', b'updated', b'custom'])
def test_migration_accepts_known_versions_after_v2(tmp_path, migrate, content):
    marker = tmp_path / 'data/migrations/deprecated-files-v2'
    marker.parent.mkdir(parents=True)
    marker.touch()
    old = tmp_path / 'modules/image_hosting/beds/chatglm.py'
    old.parent.mkdir(parents=True)
    old.write_bytes(content)
    hashes = [hashlib.sha256(value).hexdigest() for value in (b'original', b'updated')]
    manifest = {old.relative_to(tmp_path).as_posix(): hashes}
    (tmp_path / 'web').mkdir()
    (tmp_path / 'web/deprecated_files.json').write_text(json.dumps(manifest))
    migrate(tmp_path)
    assert old.exists() == (content == b'custom')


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


@pytest.mark.parametrize('truncated', [False, True])
def test_migration_preserves_current_panel_assets_with_old_gzip(tmp_path, migrate, truncated):
    """升级时即便遗留同名压缩包，仍须保留现用的 JS 和 CSS，清理清单中的旧文件。"""
    assets = tmp_path / 'web/dist/assets'
    assets.mkdir(parents=True)
    plain = assets / 'vendor.js'
    plain.write_bytes(b'original')
    packed = gzip.compress(plain.read_bytes())
    (assets / 'vendor.js.gz').write_bytes(packed[:-6] if truncated else packed)
    (assets / 'Plugins.css').write_bytes(b'custom')
    stale = assets / 'index2.js'
    stale.write_bytes(b'old')
    manifest = {'web/dist/assets/index2.js': hashlib.sha256(stale.read_bytes()).hexdigest()}
    (tmp_path / 'web/deprecated_files.json').write_text(json.dumps(manifest))
    migrate(tmp_path)
    assert plain.read_bytes() == b'original'
    assert (assets / 'Plugins.css').read_bytes() == b'custom'
    assert not stale.exists()
