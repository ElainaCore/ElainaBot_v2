"""市场更新和卸载时的数据保留，以及系统面板的 CPU 采样。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from web.tools._market import install, shared
from web.tools._stats import system


@pytest.fixture
def legacy_plugin(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, '_base_dir', str(tmp_path))
    monkeypatch.setattr(install, 'get_app', lambda: None)
    plugin = tmp_path / 'plugins' / 'sample'
    plugin.mkdir(parents=True)
    (plugin / 'main.py').write_text('# old')
    (plugin / 'prefs.json').write_bytes(b'{"custom":true}')
    return plugin


@pytest.mark.parametrize('update', [True, False], ids=['update', 'keep-data-uninstall'])
@pytest.mark.parametrize('conflict', [True, False], ids=['existing-data', 'root-only'])
async def test_preserve_unloaded_plugin(legacy_plugin, update, conflict):
    plugin = legacy_plugin
    data = plugin / 'data'
    if conflict:
        data.mkdir()
        (data / 'prefs.json').write_bytes(b'{"current":true}')
    if update:
        stage = plugin.parent / '__update-test'
        stage.mkdir()
        (stage / 'main.py').write_text('# new')
        await install._activate_stage(stage, plugin)
        assert (plugin / 'main.py').read_text() == '# new'
        assert not (plugin / 'prefs.json').exists()
        assert plugin.name in install._get_installed_names()
    else:
        request = SimpleNamespace(json=AsyncMock(return_value={'name': plugin.name, 'keep_data': True}))
        response = await install.handle_market_uninstall(request)
        assert json.loads(response.body)['success']
        assert not (plugin / 'main.py').exists()
        assert (plugin / 'prefs.json').read_bytes() == b'{"custom":true}'
        assert plugin.name not in install._get_installed_names()

    if conflict:
        assert (data / 'prefs.json').read_bytes() == b'{"current":true}'
    else:
        assert not data.exists()


async def test_reinstall_after_keep_data_preserves_unmigrated_settings(legacy_plugin):
    plugin = legacy_plugin
    request = SimpleNamespace(json=AsyncMock(return_value={'name': plugin.name, 'keep_data': True}))
    response = await install.handle_market_uninstall(request)
    assert json.loads(response.body)['success']

    stage = plugin.parent / '__update-test'
    stage.mkdir()
    (stage / 'main.py').write_text('# new')
    await install._activate_stage(stage, plugin)

    assert (plugin / 'prefs.json').read_bytes() == b'{"custom":true}'
    assert plugin.name in install._get_installed_names()


async def test_update_uses_packaged_resources_and_removes_old_code(legacy_plugin):
    plugin = legacy_plugin
    (plugin / 'catalog.json').write_bytes(b'{"version":1}')
    (plugin / 'obsolete.py').touch()
    stage = plugin.parent / '__update-test'
    stage.mkdir()
    (stage / 'main.py').write_text('# new')
    (stage / 'catalog.json').write_bytes(b'{"version":2}')
    for root in (plugin, stage):
        (root / 'config').mkdir()
        (root / 'config' / 'local.json').write_text(root.name)

    await install._activate_stage(stage, plugin)

    assert (plugin / 'catalog.json').read_bytes() == b'{"version":2}'
    assert (plugin / 'config' / 'local.json').read_text() == plugin.name
    assert not (plugin / 'prefs.json').exists()
    assert not (plugin / 'obsolete.py').exists()


async def test_update_rollback_keeps_original_layout(legacy_plugin, monkeypatch):
    stage = legacy_plugin.parent / '__update-test'
    stage.mkdir()
    (stage / 'main.py').write_text('# new')
    pm = SimpleNamespace(plugins={}, is_load_disabled=lambda name: False, reload=AsyncMock(side_effect=RuntimeError('load failed')))
    monkeypatch.setattr(install, 'get_app', lambda: SimpleNamespace(plugin_manager=pm))
    with pytest.raises(RuntimeError, match='load failed'):
        await install._activate_stage(stage, legacy_plugin)
    assert (legacy_plugin / 'main.py').read_text() == '# old'
    assert (legacy_plugin / 'prefs.json').read_bytes() == b'{"custom":true}'
    assert not (legacy_plugin / 'data').exists()


async def test_uninstall_without_retention(legacy_plugin):
    request = SimpleNamespace(json=AsyncMock(return_value={'name': legacy_plugin.name, 'keep_data': False}))
    response = await install.handle_market_uninstall(request)
    assert json.loads(response.body)['success']
    assert not legacy_plugin.exists()


def test_update_does_not_copy_module_root_json(legacy_plugin):
    stage = legacy_plugin.parent / '__update-test'
    stage.mkdir()
    install._preserve_local(stage, legacy_plugin, module=True)
    assert not (stage / 'data').exists()
    assert not (stage / 'prefs.json').exists()


def test_module_data_alone_is_not_an_installation(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, '_base_dir', str(tmp_path))
    module = tmp_path / 'modules' / 'demo'
    (module / 'config').mkdir(parents=True)
    assert install._get_installed_module_names() == set()
    (module / 'main.py').touch()
    assert install._get_installed_module_names() == {'demo'}


@pytest.fixture
def samples(monkeypatch):
    readings = Mock()
    readings.cpu_count.return_value = 8
    readings.cpu_percent.return_value = 0.3
    readings.Process.return_value.cpu_percent.return_value = 0.0
    readings.Process.return_value.memory_info.return_value.rss = 1024
    readings.virtual_memory.return_value = SimpleNamespace(total=2048, used=1024, percent=50)
    readings.disk_usage.return_value = SimpleNamespace(total=1024, used=1024, free=0, percent=100)
    readings.boot_time.return_value = 0
    monkeypatch.setattr(system, 'psutil', readings)
    monkeypatch.setattr(system, '_cpu_model_cache', 'CPU')
    monkeypatch.setattr(system, '_bot_manager', None)
    return readings


def test_cpu_preserves_real_samples(samples):
    info = system.get_system_info()
    assert info['framework_cpu_percent'] == 0
    assert info['cpu_percent'] == 0.3
    assert info['cpu_cores'] == 8
    samples.Process.return_value.cpu_percent.return_value = 165.4
    assert system.get_system_info()['framework_cpu_percent'] == 165.4


def test_cpu_failures_are_independent(samples):
    samples.cpu_percent.side_effect = OSError
    samples.cpu_count.side_effect = OSError
    info = system.get_system_info()
    assert info['cpu_percent'] is None
    assert info['cpu_cores'] is None
    assert info['framework_cpu_percent'] == 0
    samples.cpu_percent.side_effect = None
    samples.Process.return_value.cpu_percent.return_value = float('nan')
    info = system.get_system_info()
    assert info['framework_cpu_percent'] is None
    assert info['cpu_percent'] == 0.3
