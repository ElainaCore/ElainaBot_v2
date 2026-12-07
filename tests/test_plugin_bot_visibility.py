import asyncio
from types import SimpleNamespace

import pytest
import yaml

from core import application
from core.base.config import cfg
from core.bot.registry import BotRegistry
from core.message.event import Event
from core.plugin import _dispatch
from core.plugin.bot_scope import PluginContextExecutor, plugin_bot_scope
from core.plugin.manager import PluginManager
from web.api import handle_ext_route

PLUGIN = """
import asyncio
from core.application import get_app
from core.base.config import cfg
from core.plugin.decorators import handler, interceptor, on_load, on_unload
from core.plugin.web_pages import register_route
from web.auth import require_auth

observations = []
config_events = []

def observe(phase):
    app = get_app()
    registry = app.bot_registry
    ids = ('101', '202')
    observations.append((phase, {
        'bot lookup': {i for i in ids if app.get_bot(i) is not None},
        'registry mapping': set(registry.bots),
        'registry iteration': {b.appid for b in registry},
        'registry length': len(registry),
        'config list': {str(b['appid']) for b in cfg.get_bot_configs()},
        'whole config': {str(b['appid']) for b in cfg.get('bot')['bots']},
        'config lookup': {i for i in ids if cfg.get_bot_config(i)},
        'setting lookup': {i for i in ids if cfg.get_bot_setting(i, 'name')},
    }))

observe('import')

def config_changed(data):
    config_events.append({str(b['appid']) for b in data['bots']})
    observe('config change')

@on_load
def load():
    observe('load')
    cfg.on_change('bot', config_changed)

@on_unload
async def unload():
    cfg.off_change('bot', config_changed)
    observe('unload')

@interceptor()
async def intercept(event):
    observe('interceptor')

def fallback(event):
    observe('fallback')
    return False

@handler('probe', fallback=fallback)
def probe(event, match):
    observe('handler')

@register_route('GET', '/api/ext/visibility-probe', auth=False)
async def route(request):
    observe('route')

@require_auth
async def legacy_route(request):
    await asyncio.get_running_loop().run_in_executor(None, observe, 'legacy route worker')
"""


def assert_observations(plugin, phases, visible):
    assert [phase for phase, _ in plugin.observations] == phases
    for phase, observation in plugin.observations:
        for api, result in observation.items():
            assert result == (len(visible) if api == 'registry length' else visible), (phase, api)
    plugin.observations.clear()


@pytest.fixture
def manager(tmp_path, monkeypatch):
    (tmp_path / 'bot.yaml').write_text('bots:\n- {appid: 101, name: first}\n- {appid: 202, name: second}\n')
    monkeypatch.setattr(cfg, '__dict__', {'_ready': False})
    cfg.init(tmp_path)
    assert cfg.get_bot_setting('202', 'name') == 'second'  # 先用框架视角填充两个配置缓存。
    app = application.Application()
    app._bot_registry = BotRegistry(str(tmp_path))
    app._bot_registry._bots = {i: SimpleNamespace(appid=i, log_service=None) for i in ('101', '202')}
    monkeypatch.setattr(application, '_app', app)
    monkeypatch.setattr(_dispatch._DispatchMixin, '_cached_app', app)

    manager = PluginManager(tmp_path / 'plugins')
    app._plugin_manager = manager
    return manager


@pytest.mark.parametrize('filename', ['sample.py', 'main.py'])
async def test_plugin_observes_only_selected_bots(tmp_path, monkeypatch, manager, filename):
    directory = tmp_path / 'plugins' / 'visibility_probe'
    directory.mkdir(parents=True)
    (directory / filename).write_text(PLUGIN, encoding='utf-8')
    pending = []

    def spawn(coro):
        task = asyncio.create_task(coro)
        pending.append(task)
        return task

    monkeypatch.setattr(_dispatch, 'spawn', spawn)
    monkeypatch.setattr('web.auth.authorize_request', lambda request: None)
    asyncio.get_running_loop().set_default_executor(PluginContextExecutor())
    name = directory.name
    key = f'{name}/sample' if filename == 'sample.py' else name
    manager.set_plugin_bots({name: ['202'], key: [101]})
    await manager.reload(name)
    plugin = manager.plugins[name].module

    async def dispatch(appid):
        event = Event.from_websocket(appid, {'t': 'C2C_MESSAGE_CREATE', 'd': {'content': 'probe', 'author': {'user_openid': 'user'}}})
        await manager.dispatch(event, None)
        await asyncio.gather(*pending)
        pending.clear()

    request = SimpleNamespace(method='GET', path='/api/ext/visibility-probe')
    try:
        assert_observations(plugin, ['import', 'load'], {'101'})
        await dispatch('202')
        assert_observations(plugin, [], set())
        await dispatch('101')
        assert_observations(plugin, ['interceptor', 'fallback', 'handler'], {'101'})
        assert len(application.get_app().bot_registry) == 2
        assert cfg.get_bot_setting('202', 'name') == 'second'

        manager.set_plugin_bots({key: ['202']})
        assert PluginManager(tmp_path / 'plugins').get_plugin_bots() == {key: ['202']}
        await handle_ext_route(request)
        await plugin.legacy_route(request)
        assert_observations(plugin, ['route', 'legacy route worker'], {'202'})
        framework_events = []
        cfg.on_change('bot', lambda data: framework_events.append({str(b['appid']) for b in data['bots']}))
        cfg._fire_callbacks('bot', cfg.get('bot'))
        assert_observations(plugin, ['config change'], {'202'})
        assert plugin.config_events == [{'202'}]
        assert framework_events == [{'101', '202'}]
        manager.set_plugin_bots({key: []})
        await handle_ext_route(request)
        assert_observations(plugin, ['route'], {'101', '202'})
        manager.set_plugin_bots({key: ['missing']})
    finally:
        await manager.unload(name)
    assert_observations(plugin, ['unload'], set())


async def test_concurrent_plugins_and_tasks_keep_their_own_bindings(tmp_path, manager):
    source = """
import asyncio
from core.application import get_app
from core.plugin.decorators import handler, on_load

entered = asyncio.Event()
finish_handler = asyncio.Event()
handler_done = asyncio.Event()
finish_background = asyncio.Event()
seen = set()

@on_load
async def start():
    async def read_later():
        await finish_background.wait()
        return set(get_app().bot_registry.bots)
    global background
    background = asyncio.create_task(read_later())

@handler('.*', event_types=['INTERACTION_CREATE'])
async def handle(event, match):
    entered.set()
    await finish_handler.wait()
    seen.update(get_app().bot_registry.bots)
    handler_done.set()
"""
    bindings = {'visibility_first': ['101'], 'visibility_second': ['202']}
    manager.set_plugin_bots(bindings)
    plugins = []
    dispatches = []
    try:
        for name, (appid,) in bindings.items():
            path = tmp_path / 'plugins' / name
            path.mkdir(parents=True)
            (path / 'sample.py').write_text(source, encoding='utf-8')
            await manager.reload(name)
            plugins.append(manager.plugins[name].module)
            event = Event.from_websocket(appid, {'t': 'INTERACTION_CREATE', 'd': {'user_openid': 'user'}})
            dispatches.append(asyncio.create_task(manager.dispatch(event, None)))
        await asyncio.wait_for(asyncio.gather(*(p.entered.wait() for p in plugins)), 3)
        for plugin in plugins:
            plugin.finish_handler.set()
        await asyncio.gather(*dispatches)
        await asyncio.wait_for(asyncio.gather(*(p.handler_done.wait() for p in plugins)), 3)
        assert [p.seen for p in plugins] == [{'101'}, {'202'}]

        manager.set_plugin_bots({'visibility_first': ['202']})
        for plugin in plugins:
            plugin.finish_background.set()
        assert await asyncio.gather(*(p.background for p in plugins)) == [{'202'}, {'101', '202'}]
    finally:
        for plugin in plugins:
            plugin.finish_handler.set()
            plugin.finish_background.set()
        await asyncio.gather(*dispatches, *(p.background for p in plugins))
        for name in bindings:
            await manager.unload(name)


@pytest.mark.parametrize('delivery', ['emit', 'pipeline', 'connection'])
async def test_plugin_observer_receives_only_selected_bot(manager, delivery):
    app = application.get_app()
    hooks = app.hook_manager
    manager.set_plugin_bots({'observer': ['101']})
    subscriptions = []

    def register(records):
        async def observe(event):
            records.append((event.appid, set(app.bot_registry.bots)))
            return event

        if delivery == 'connection':
            subscriptions.append(hooks.connection_status.subscribe(observe))
        else:
            hooks.register('probe', observe)

    framework, plugin = [], []
    register(framework)
    with plugin_bot_scope(manager, 'observer'):
        register(plugin)
    for appid in ('101', '202'):
        event = SimpleNamespace(appid=appid)
        if delivery == 'connection':
            hooks.connection_status._register(appid, 'websocket')
        elif delivery == 'pipeline':
            assert await hooks.pipeline('probe', event) is event
        else:
            await hooks.emit('probe', event)
    await asyncio.gather(*(task for sub in subscriptions for task in sub._drainers.values()))
    assert plugin == [('101', {'101'})]
    assert sorted(framework) == [('101', {'101', '202'}), ('202', {'101', '202'})]


def test_plugin_bot_config_write_preserves_hidden_bot(manager, tmp_path):
    manager.set_plugin_bots({'editor': ['101']})
    with plugin_bot_scope(manager, 'editor'):
        cfg.set_value('bot', 'bots', [{'appid': 101, 'name': 'updated'}])
        with pytest.raises(ValueError):
            cfg.set_value('bot', 'bots', [{'appid': 202, 'name': 'hidden'}])
        assert not cfg.set_bot_setting('202', 'name', 'hidden')
    expected = [{'appid': 101, 'name': 'updated'}, {'appid': 202, 'name': 'second'}]
    assert cfg.get_bot_configs() == expected
    assert yaml.safe_load((tmp_path / 'bot.yaml').read_text(encoding='utf-8'))['bots'] == expected
