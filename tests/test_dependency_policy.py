import json
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.base import pip_helper as deps
from core.base.config import cfg


def test_version_ranges_markers_and_extras(monkeypatch):
    installed = {
        'httpx': SimpleNamespace(version='0.28.1', requires=[]),
        'service': SimpleNamespace(version='2.0', requires=['httpx>=0.29; extra == "client"']),
    }

    def distribution(name):
        if name not in installed:
            raise PackageNotFoundError(name)
        return installed[name]

    monkeypatch.setattr(deps._metadata, 'distribution', distribution)
    specs = ['httpx~=0.28.0', 'httpx>=0.29,<1', 'service[client]', 'missing; python_version < "3"']
    assert deps._missing_specs(specs) == ['httpx>=0.29,<1', 'service[client]']
    installed['httpx'].version = '0.29.1'
    assert deps._missing_specs(specs) == ['httpx~=0.28.0']


@pytest.mark.parametrize('setting', ['false', '"false"', '"${TEST_AUTO_INSTALL:true}"'])
def test_disabled_policy_covers_launchers_and_runtime(tmp_path, monkeypatch, setting, caplog):
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config/settings.yaml').write_text(f'pip:\n  auto_install: {setting}\n', encoding='utf8')
    (tmp_path / 'requirements.txt').write_text('test-core-absent>=1\n', encoding='utf8')
    plugin = tmp_path / 'plugins/example'
    plugin.mkdir(parents=True)
    (plugin / 'requirements.txt').write_text('test-extension-absent==1\n', encoding='utf8')
    monkeypatch.setenv('TEST_AUTO_INSTALL', 'false')
    monkeypatch.setattr(cfg, '_ready', False)
    monkeypatch.setattr(deps, '_ROOT_DIR', str(tmp_path))
    install = Mock(side_effect=AssertionError('pip.auto_install is disabled'))
    monkeypatch.setattr(deps, '_install_packages', install)
    assert not deps._prepare_launcher_dependencies()
    with pytest.raises(RuntimeError, match='框架依赖未就绪'):
        deps.ensure_framework_dependencies()
    assert not deps._install_requirements_sync('example', str(plugin), False)
    assert not deps._ensure_specs('Windows 桌面面板', ['test-panel-absent'])
    install.assert_not_called()
    assert 'test-core-absent' in caplog.text and 'test-extension-absent' in caplog.text


def test_desktop_version_conflict_never_upgrades_running_environment(monkeypatch, caplog):
    dist = SimpleNamespace(version='0.28.1')
    monkeypatch.setattr(deps._metadata, 'distribution', lambda _: dist)
    monkeypatch.setattr(deps, '_auto_install_enabled', lambda: True)
    install = Mock(return_value=True)
    monkeypatch.setattr(deps, '_install_packages', install)
    specs = ['httpx>=0.29', 'httpx<1']
    assert not deps._ensure_specs('Windows 桌面面板', specs, protect_versions=True)
    install.assert_not_called()
    assert '请手动更新' in caplog.text and 'httpx' in caplog.text


@pytest.mark.parametrize('kind', ['plugins', 'modules'])
@pytest.mark.parametrize('declaration', ['addon>=2', 'addon<1'])
@pytest.mark.parametrize('auto', [True, False])
def test_extension_version_adjustment_respects_install_policy(tmp_path, monkeypatch, kind, declaration, auto):
    (tmp_path / 'requirements.txt').write_text('framework[extra]>=2,<4\nother<3\n')
    addon = tmp_path / kind / 'example'
    addon.mkdir(parents=True)
    manifest = addon / 'requirements.txt'
    manifest.write_text(declaration)
    monkeypatch.setattr(deps, '_ROOT_DIR', str(tmp_path))
    monkeypatch.setattr(deps, '_ACTIVE_ENV', None)
    monkeypatch.setattr(deps, '_auto_install_enabled', lambda: auto)
    monkeypatch.setattr(deps._metadata, 'distribution', lambda _: SimpleNamespace(version='1'))
    commands = []

    def install(cmd, *args, **kwargs):
        commands.append(cmd)
        assert cmd[-4::2] == ['-c', '-r'] and cmd[-1] == str(manifest)
        assert Path(cmd[-3]).read_text().splitlines() == ['framework<4', 'other<3']
        assert '--upgrade' not in cmd
        return 0, ''

    monkeypatch.setattr(deps, '_pip_install_sync', install)
    assert deps._install_requirements_sync('example', str(addon), False) is auto
    assert len(commands) == int(auto)


def test_extension_fallback_does_not_reinstall_framework(tmp_path, monkeypatch):
    root = tmp_path / 'requirements.txt'
    root.write_text('framework>=1')
    addon = tmp_path / 'plugins' / 'test'
    addon.mkdir(parents=True)
    manifest = addon / 'requirements.txt'
    manifest.write_text('addon>=2')
    monkeypatch.setattr(deps, '_ROOT_DIR', str(tmp_path))
    monkeypatch.setattr(deps, '_DEPS_DIR', str(tmp_path / '.pydeps'))
    monkeypatch.setattr(deps, '_ACTIVE_ENV', None)
    monkeypatch.setattr(deps, '_auto_install_enabled', lambda: True)
    monkeypatch.setattr(deps, '_mirror_attempts', lambda: [None])
    monkeypatch.setattr(deps._metadata, 'distribution', lambda _: SimpleNamespace(version='1'))
    monkeypatch.setattr(deps, '_ensure_deps_dir_on_path', Mock())
    install = Mock(side_effect=[(1, 'permission denied'), (0, '')])
    monkeypatch.setattr(deps, '_pip_install_sync', install)
    assert deps._install_requirements_sync('example', str(addon), False)
    normal, fallback = (call.args[0] for call in install.call_args_list)
    assert '--upgrade' not in normal and '--upgrade' in fallback and '--target' in fallback
    assert fallback[-4] == '-c' and fallback[-2:] == ['-r', str(manifest)]
    assert str(root) not in fallback


def test_extension_conflict_preserves_panel_environment_and_reports_failure(tmp_path, monkeypatch):
    addon = tmp_path / 'modules' / 'test'
    addon.mkdir(parents=True)
    (addon / 'requirements.txt').write_text('addon>=2')
    active = tmp_path / 'env'
    active.mkdir()
    monkeypatch.setattr(deps, '_ROOT_DIR', str(tmp_path))
    monkeypatch.setattr(deps, '_ACTIVE_ENV', active)
    monkeypatch.setattr(deps, '_auto_install_enabled', lambda: True)
    monkeypatch.setattr(deps, '_mirror_attempts', lambda: [None])
    monkeypatch.setattr(deps._metadata, 'distribution', lambda _: SimpleNamespace(version='1'))

    def protected(*, path):
        assert path == [str(active)]
        return [SimpleNamespace(name='framework', version='3')]

    monkeypatch.setattr(deps._metadata, 'distributions', protected)
    attempts = []

    def install(cmd, *args, **kwargs):
        attempts.append(cmd)
        assert cmd[-2] == '-c'
        assert Path(cmd[-1]).read_text() == 'framework==3'
        return 1, 'dependency conflict'

    monkeypatch.setattr(deps, '_pip_install_sync', install)
    assert not deps._install_requirements_sync('example', str(addon), False)
    assert len(attempts) == 1


def test_clean_venv_reads_default_and_disabled_policy(tmp_path):
    example = Path(__file__).resolve().parents[1] / 'config/settings.example.yaml'
    assert deps._bootstrap_auto_install(example)
    path = tmp_path / 'settings.yml'
    path.write_text('pip:\n  auto_install: false\n', encoding='utf8')
    assert not deps._bootstrap_auto_install(path)
    path.write_text('pip: {auto_install: false}\n', encoding='utf8')
    assert not deps._bootstrap_auto_install(path)


def test_manual_install_with_nested_manifest_and_constraints(tmp_path, monkeypatch):
    requirements = tmp_path / 'requirements.txt'
    requirements.write_text('-r deps.txt\n-c constraints.txt\n--no-index\n', encoding='utf8')
    (tmp_path / 'deps.txt').write_text('service>=2\n', encoding='utf8')
    constraints = tmp_path / 'constraints.txt'
    constraints.write_text('service<3\nunused==6\n')
    monkeypatch.setattr(deps._metadata, 'distribution', lambda _: SimpleNamespace(version='2.1'))
    monkeypatch.setattr(deps, '_auto_install_enabled', lambda: False)
    assert deps.all_requirements_met(str(requirements))
    assert deps._install_requirements_sync('extension', str(tmp_path), False)
    constraints.write_text('service<2\n')
    assert not deps._install_requirements_sync('extension', str(tmp_path), False)


def test_installed_archive_checked_without_network(monkeypatch):
    url = 'https://example.invalid/packages/example.whl'
    dist = SimpleNamespace(version='2', read_text=lambda _: json.dumps({'url': url, 'archive_info': {'hashes': {'sha256': 'abcd'}}}))
    monkeypatch.setattr(deps._metadata, 'distribution', lambda _: dist)
    assert deps._missing_specs([f'example @ {url}#sha256=abcd']) == []
    wrong = f'example @ {url}#sha256=other'
    assert deps._missing_specs([wrong]) == [wrong]


def test_only_explicit_setup_resolves_all_extension_manifests(tmp_path, monkeypatch):
    paths = [tmp_path / p / 'requirements.txt' for p in ('plugins/a', 'modules/b')]
    for path, spec in zip(paths, ('shared<2', 'shared>=2'), strict=True):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(spec)
    monkeypatch.setattr(deps, '_ROOT_DIR', str(tmp_path))
    monkeypatch.setattr(deps, '_auto_install_enabled', lambda: True)
    monkeypatch.setattr(deps._metadata, 'distribution', Mock(side_effect=PackageNotFoundError))
    install = Mock(return_value=False)
    monkeypatch.setattr(deps, '_install_packages', install)
    assert deps._prepare_launcher_dependencies()
    install.assert_not_called()
    assert not deps._prepare_launcher_dependencies(setup_only=True)
    install.assert_called_once()
    args = install.call_args.args[1]
    assert set(args[1:-2:2]) == set(map(str, paths)) and args[:-2:2] == ['-r'] * 2
    assert args[-2] == '-c'


@pytest.mark.parametrize('spec', ['sample==2', 'sample>=2,!=1', 'sample<1', 'sample~=2.0'])
def test_framework_rejects_strict_conflicts_without_installing(tmp_path, monkeypatch, spec):
    (tmp_path / 'requirements.txt').write_text(spec, encoding='utf8')
    monkeypatch.setattr(deps, '_ROOT_DIR', str(tmp_path))
    monkeypatch.setattr(deps._metadata, 'distribution', lambda _: SimpleNamespace(version='1'))
    monkeypatch.setattr(deps, '_auto_install_enabled', lambda: True)
    install = Mock()
    monkeypatch.setattr(deps, '_install_packages', install)
    assert not deps._prepare_launcher_dependencies()
    with pytest.raises(RuntimeError, match='框架依赖未就绪'):
        deps.ensure_framework_dependencies()
    install.assert_not_called()


def test_framework_missing_install_keeps_old_versions_and_pip_options(tmp_path, monkeypatch):
    manifest = tmp_path / 'requirements.txt'
    manifest.write_text('--no-index\n-r nested.txt\n-c versions.txt\n', encoding='utf8')
    nested = tmp_path / 'nested.txt'
    nested.write_text('a_pkg[extra]>2,<4  # keep local version\nabsent>=1 --hash=sha256:abcd\n', encoding='utf8')
    constraint = tmp_path / 'versions.txt'
    constraint.write_text('absent<3\n', encoding='utf8')
    original = {path: path.read_bytes() for path in tmp_path.iterdir()}
    active = SimpleNamespace(name='a_pkg', version='1', requires=[])
    hidden = SimpleNamespace(name='a-pkg', version='2', requires=[])
    transitive = SimpleNamespace(name='dependency', version='1.1', requires=[])

    def distribution(name):
        if name == 'a_pkg':
            return active
        raise PackageNotFoundError(name)

    monkeypatch.setattr(deps, '_ROOT_DIR', str(tmp_path))
    monkeypatch.setattr(deps, '_auto_install_enabled', lambda: True)
    monkeypatch.setattr(deps._metadata, 'distribution', distribution)
    monkeypatch.setattr(deps._metadata, 'distributions', lambda: [active, hidden, transitive])
    paths = []

    def install(name, args, specs, no_cache, *, cancel=None, replace_target=False):
        assert not replace_target
        assert args[::2] == ['-r', '-c']
        requirements, pins = map(Path, args[1::2])
        paths.extend((requirements, pins))
        text = requirements.read_text(encoding='utf8')
        assert '--no-index' in text and 'absent>=1 --hash=sha256:abcd' in text
        assert str(constraint.resolve()) in text
        assert 'a_pkg[extra]' in text.splitlines()
        assert set(pins.read_text(encoding='utf8').splitlines()) == {'a-pkg==1', 'dependency==1.1'}
        assert '--upgrade' not in deps._build_cmd(args, None, False, target='private')
        return True

    monkeypatch.setattr(deps, '_install_packages', install)
    deps.ensure_framework_dependencies()
    assert paths and all(not path.exists() for path in paths)
    assert original == {path: path.read_bytes() for path in tmp_path.iterdir()}
