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
    assert not deps._ensure_specs('Windows 桌面面板', ['test-panel-absent'])
    install.assert_not_called()
    assert 'test-core-absent' in caplog.text and 'test-extension-absent' in caplog.text


def test_outdated_distribution_requests_upgrade(monkeypatch):
    dist = SimpleNamespace(version='0.28.1')
    monkeypatch.setattr(deps._metadata, 'distribution', lambda _: dist)
    monkeypatch.setattr(deps, '_auto_install_enabled', lambda: True)
    install = Mock(return_value=True)
    monkeypatch.setattr(deps, '_install_packages', install)
    specs = ['httpx>=0.29', 'httpx<1']
    assert deps._ensure_specs('extension', specs)
    install.assert_called_once_with('extension', specs, ['httpx>=0.29'], False)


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


def test_all_launcher_manifests_resolved_together(tmp_path, monkeypatch):
    paths = [tmp_path / p / 'requirements.txt' for p in ('', 'plugins/a', 'plugins/b')]
    for path, spec in zip(paths, ('framework==1', 'shared<2', 'shared>=2'), strict=True):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(spec)
    monkeypatch.setattr(deps, '_ROOT_DIR', str(tmp_path))
    monkeypatch.setattr(deps, '_auto_install_enabled', lambda: True)
    monkeypatch.setattr(deps._metadata, 'distribution', Mock(side_effect=PackageNotFoundError))
    install = Mock(return_value=False)
    monkeypatch.setattr(deps, '_install_packages', install)
    assert not deps._prepare_launcher_dependencies()
    install.assert_called_once()
    args = install.call_args.args[1]
    assert set(args[1::2]) == set(map(str, paths)) and args[::2] == ['-r'] * 3
