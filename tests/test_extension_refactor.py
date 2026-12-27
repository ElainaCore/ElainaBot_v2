"""插件监视与注册、模块 Hook 归属回归。"""

import asyncio

import pytest

from core.module.hook import HookManager
from core.module.manager import ModuleManager
from core.plugin.manager import PluginManager


@pytest.fixture
async def plugin(tmp_path):
    root = tmp_path / 'plugins'
    directory = root / 'extension_probe'
    directory.mkdir(parents=True)
    manager = PluginManager(root)
    try:
        yield manager, directory
    finally:
        await manager.unload_all()


def write_handler(path, name):
    path.write_text(f"""
from core.plugin.decorators import handler

@handler('^probe$', name={name!r})
async def probe(event, match):
    pass
""", encoding='utf-8')


@pytest.mark.parametrize('source', ['main.py', 'commands.py', 'ordinary.py'])
async def test_bad_edit_keeps_old_plugin_until_next_edit(plugin, source):
    manager, directory = plugin
    if source == 'commands.py':
        (directory / 'main.py').write_text('from . import commands\n', encoding='utf-8')
    path = directory / source
    write_handler(path, 'first')
    await manager.load_all()
    first = manager.plugins[directory.name]

    path.write_text('def broken(', encoding='utf-8')
    await manager._reload_changed_plugins()
    assert manager.plugins[directory.name] is first
    assert manager.get_command_list()[0]['name'] == 'first'
    assert not manager._detect_changed_plugins()

    write_handler(path, 'corrected')
    await manager._reload_changed_plugins()
    assert manager.plugins[directory.name] is not first
    assert manager.get_command_list()[0]['name'] == 'corrected'
    assert not manager._detect_changed_plugins()


@pytest.mark.parametrize('failure', ['raise ValueError("failed import")', ''])
async def test_watch_survives_missing_or_failed_import(plugin, failure):
    manager, directory = plugin
    path = directory / 'main.py'
    write_handler(path, 'first')
    await manager.load_all()
    if failure:
        path.write_text(failure, encoding='utf-8')
    else:
        path.unlink()
    await manager._reload_changed_plugins()
    assert directory.name not in manager.plugins
    assert not manager._detect_changed_plugins()

    write_handler(path, 'back')
    await manager._reload_changed_plugins()
    assert manager.get_command_list()[0]['name'] == 'back'


async def test_manual_unload_cancels_pending_reload(plugin):
    manager, directory = plugin
    path = directory / 'main.py'
    write_handler(path, 'first')
    await manager.load_all()
    write_handler(path, 'edited')
    observed = manager._detect_changed_plugins()[directory.name]
    assert await manager.unload(directory.name)
    assert not await manager.reload(directory.name, _observed=observed)
    assert not manager._detect_changed_plugins()
    assert not manager.plugins


async def test_startup_syntax_error_recovers_after_edit(plugin):
    manager, directory = plugin
    path = directory / 'main.py'
    path.write_text('def broken(', encoding='utf-8')
    await manager.load_all()
    assert not manager.plugins
    assert not manager._detect_changed_plugins()
    write_handler(path, 'corrected')
    await manager._reload_changed_plugins()
    assert manager.get_command_list()[0]['name'] == 'corrected'


async def test_unloading_handler_is_removed_before_its_cleanup(plugin):
    manager, directory = plugin
    path = directory / 'main.py'
    write_handler(path, 'first')
    with path.open('a', encoding='utf-8') as stream:
        stream.write("""
import asyncio
from core.plugin.decorators import on_unload

started = asyncio.Event()
release = asyncio.Event()

@on_unload
async def stop():
    started.set()
    await release.wait()
""")
    await manager.load_all()
    module = manager.plugins[directory.name].module
    write_handler(path, 'updated')
    task = asyncio.create_task(manager._reload_changed_plugins())
    try:
        await asyncio.wait_for(module.started.wait(), timeout=2)
        assert not manager.get_command_list()
    finally:
        module.release.set()
        await task
    assert manager.get_command_list()[0]['name'] == 'updated'


async def test_disabled_submodule_keeps_lifecycle_but_skips_dispatch(plugin):
    manager, directory = plugin
    (directory / 'main.py').write_text('from . import commands\n', encoding='utf-8')
    (directory / 'commands.py').write_text("""
from pathlib import Path
from core.plugin.decorators import handler, interceptor, on_load, on_unload

def record(action):
    with Path(__file__).with_name('lifecycle.txt').open('a', encoding='utf-8') as stream:
        stream.write(action + '\\n')

@on_load
async def start():
    record('start')

@on_unload
async def stop():
    record('stop')

@handler('probe')
async def probe(event, match):
    pass

@interceptor()
async def intercept(event):
    pass
""", encoding='utf-8')
    marker = directory / 'lifecycle.txt'
    await manager.load_all()
    assert marker.read_text(encoding='utf-8').splitlines() == ['start']
    manager.disable_plugin(f'{directory.name}/commands')
    assert await manager.reload(directory.name)
    info = manager.plugins[directory.name]
    assert not info.handlers and not info.interceptors
    assert len(info.on_load_funcs) == len(info.on_unload_funcs) == 1
    assert marker.read_text(encoding='utf-8').splitlines() == ['start', 'stop', 'start']
    assert await manager.unload(directory.name)
    assert marker.read_text(encoding='utf-8').splitlines() == ['start', 'stop', 'start', 'stop']


@pytest.mark.parametrize('fail_setup', [False, True])
async def test_module_hooks_belong_to_one_context(tmp_path, fail_setup):
    hooks = HookManager()
    hooks.register('probe', lambda value: value + 'F', owner='common')
    modules = ModuleManager(tmp_path, hooks)
    for name in ('alpha', 'beta'):
        directory = tmp_path / name
        directory.mkdir()
        code = f"""
__module_meta__ = {{'name': 'common'}}

def setup(ctx):
    @ctx.hook('probe')
    async def probe(value):
        return value + {name!r}
"""
        if name == 'alpha' and fail_setup:
            code += "    raise RuntimeError('setup interrupted')\n"
        (directory / 'main.py').write_text(code, encoding='utf-8')
    modules.discover()
    try:
        assert await modules.enable('beta', _skip_deps=True)
        assert await modules.enable('alpha', _skip_deps=True) is not fail_setup
        if not fail_setup:
            assert await hooks.pipeline('probe', '') == 'Fbetaalpha'
            previous = modules.get_context('alpha')
            assert await modules.disable('alpha')
            with pytest.raises(RuntimeError):
                previous.register_hook('probe', lambda value: 'stale')
        assert modules.is_enabled('beta')
        assert await hooks.pipeline('probe', '') == 'Fbeta'
        assert [item['owner'] for item in hooks.list_hooks()['probe']] == ['common', 'common']
    finally:
        await modules.shutdown()
    assert await hooks.pipeline('probe', '') == 'F'


def test_plugin_discovery_agrees_with_monitor(tmp_path):
    from core.base.python_source import find_plugin_entry

    manager = PluginManager(tmp_path)
    directory = tmp_path / 'discovery'
    directory.mkdir()
    for filename in ('_helper.py', 'ordinary.py', 'main.py', 'index.py'):
        path = directory / filename
        path.touch()
        direct = manager._find_sources(directory)
        assert direct == manager._find_sources(directory, manager._source_snapshot(directory))
        assert direct[0] == manager._find_large_entry(directory) == find_plugin_entry(directory)
    assert direct == (str(directory / 'index.py'), [])
    assert manager._find_sources(tmp_path / 'absent') == (None, [])
