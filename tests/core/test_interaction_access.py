"""按钮权限、订阅范围和默认 ACK 的分发回归。"""

import asyncio

import pytest

from core.base.config import cfg
from core.message.event import INTERACTION_CREATE, Event
from core.plugin import decorators
from core.plugin.manager import PluginManager


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('settings', 'actor', 'owner_only', 'explicit', 'content', 'handled', 'expected_ack'),
    [
        ({}, 'member', False, False, 'choice', True, 1),
        ({}, 'member', True, False, 'choice', True, 0),
        ({'message.interaction_explicit_only': True}, 'member', True, True, 'choice', True, 0),
        ({'maintenance.enabled': True}, 'member', False, True, 'choice', True, 0),
        ({'maintenance.enabled': True}, 'owner', True, True, 'choice', True, 1),
        ({'blacklist.user_list': {'owner': 'blocked'}}, 'owner', True, True, 'choice', True, 0),
        ({'blacklist.group_list': {'group': 'blocked'}}, 'member', False, False, 'choice', True, 0),
        ({'message.interaction_explicit_only': True}, 'owner', False, False, 'choice', False, 0),
        ({'message.interaction_explicit_only': True}, 'owner', False, True, 'choice', True, 1),
        ({}, 'owner', False, True, '/choice', False, 0),
    ],
)
async def test_dispatch_interaction(tmp_path, monkeypatch, settings, actor, owner_only, explicit, content, handled, expected_ack):
    monkeypatch.setattr(cfg, 'get_bot_config', lambda appid: {'owner_ids': ['owner']})
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default=None: settings.get(key, default))
    monkeypatch.setattr(decorators, '_pending_handlers', [])
    handled_by = []

    @decorators.handler('^choice$', owner_only=owner_only, event_types=[INTERACTION_CREATE] if explicit else None)
    async def choose(event, match):
        handled_by.append(event.user_id)
        event.set_callback_code(1)

    manager = PluginManager(str(tmp_path / 'plugins'))
    manager._all_handlers = list(decorators._pending_handlers)
    manager._apply_bot_bindings()
    manager._build_dispatch_index()
    event = Event()
    event.appid = 'bot'
    event.event_type = INTERACTION_CREATE
    event.is_group = True
    event.group_id = 'group'
    event.user_id = actor
    event.content = content
    event.start_ack_countdown()
    try:
        assert await manager.dispatch(event, None) is handled
        await asyncio.sleep(0)
        assert await asyncio.wait_for(event.wait_ack_code(), timeout=0.5) == expected_ack
        assert handled_by == ([actor] if expected_ack else [])
    finally:
        event.finish_dispatch()
