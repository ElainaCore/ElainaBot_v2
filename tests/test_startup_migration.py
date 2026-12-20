import gzip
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


def test_migrate_panel_keeps_modified_and_unpacked_assets(tmp_path, migrate):
    marker = tmp_path / 'data/migrations/deprecated-files-v3'
    marker.parent.mkdir(parents=True)
    marker.touch()
    assets = tmp_path / 'web/dist/assets'
    assets.mkdir(parents=True)
    (tmp_path / 'web/deprecated_files.json').write_text('{}')
    for name in ['vendor.js', 'OpenAPI.css', 'charts.js', 'naive-ui.js', 'custom.js']:
        (assets / name).write_bytes(b'original\n')
        if name != 'naive-ui.js':
            (assets / (name + '.gz')).write_bytes(gzip.compress(b'original\n'))
    (assets / 'charts.js').write_bytes(b'custom')
    migrate(tmp_path)
    assert not (assets / 'vendor.js').exists()
    assert not (assets / 'OpenAPI.css').exists()
    assert gzip.decompress((assets / 'vendor.js.gz').read_bytes()) == b'original\n'
    assert (assets / 'charts.js').read_bytes() == b'custom'
    assert (assets / 'naive-ui.js').is_file()
    assert (assets / 'custom.js').is_file()


def test_migrate_panel_retries_corrupt_asset(tmp_path, migrate):
    assets = tmp_path / 'web/dist/assets'
    assets.mkdir(parents=True)
    (tmp_path / 'web/deprecated_files.json').write_text('{}')
    plain = assets / 'vendor.js'
    plain.write_bytes(b'original')
    packed = assets / 'vendor.js.gz'
    packed.write_bytes(gzip.compress(b'original')[:-6])
    migrate(tmp_path)
    assert plain.read_bytes() == b'original'
    packed.write_bytes(gzip.compress(b'original'))
    migrate(tmp_path)
    assert not plain.exists()
