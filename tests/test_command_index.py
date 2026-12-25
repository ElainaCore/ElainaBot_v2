"""对比指令索引与未筛选的匹配链，含重载、原始优先级和斜杠重试。"""

import gc
import re
import weakref
from types import SimpleNamespace

from core.base.config import cfg
from core.message.event import GROUP_MESSAGE_CREATE, INTERACTION_CREATE, Event
from core.plugin._dispatch import _command_candidates, _command_index, _DispatchMixin


def _rule(pattern, *, flags=0, **kwargs):
    rule = dict(compiled=re.compile(pattern, flags), _allowed_bots=None, _smask=0, priority=1, event_types=[],
                group_only=False, direct_only=False, channel_only=False, owner_only=False, name=pattern)
    rule.update(kwargs)
    return rule


def _rules():
    return [_rule(rf'^/命令{i}\b') for i in range(24)]


def test_command_candidates_preserve_matches_fallback_and_scope():
    manager = _DispatchMixin()
    calls = []
    rules = _rules()
    rules[2:2] = [
        _rule(r'^ping$'), _rule(r'^/ping$'), _rule(r'^(?:#|/)?命令1$', flags=re.DOTALL),
        _rule(r'^/?help$'), _rule(r'^#help$'), _rule(r'^help\s+(.+)$'),
        _rule(r'^/命令1\b', _allowed_bots={'other'}),
        _rule(r'^/命令1\b', _smask=1, ignore_at_check=True),
        _rule(r'^/命令1\b', fallback=True),
        _rule(r'^/never$', fallback=lambda event: calls.append('predicate') or False),
        _rule(r'^Ping$', flags=re.IGNORECASE), _rule(r'^ping$', flags=re.MULTILINE),
        _rule(r'^ping\b', flags=re.ASCII), _rule(r'^ping$|cmd'), _rule(r'^help\s*(.*)$'),
        _rule(r'^help\s+(\S+)\s+(\d+)$'), _rule(r'^help +(\S+)$'), _rule(r'^help\s+\d+|cmd'),
        _rule(r'^/help\b.*$', ignore_at_check=True), _rule(r'^/?(?:help|帮助|help)\s+(\S+)$'),
        _rule(r'(?s)^/(?:ai|陪伴)\s+(.+)$'), _rule(r'^(?:#|/)?(?:帮助|说明)\s*$'),
        _rule(r'^(?:find|查找)\s+(\d+)$', fallback=True), _rule(r'^help\s+(\d+)|查找'),
        _rule(r'^get\s*(\d+)$'), _rule(r'^help\s+(\S+)$', flags=re.IGNORECASE),
        _rule(r'^' + 'a' * 65 + '$'), _rule(r'^/命令1\b'), _rule(r'^点歌(.*)$'),
    ]
    rules.extend([_rule('ping', fallback=True), _rule(r'(?s)^(.+)$', fallback=True)])
    index = _command_index(rules)
    assert index is not None
    event = SimpleNamespace()
    for text in ('', ' ', '/命令1', '命令1', '/命令10', '#命令1', '命令1X', '/命令1 参数', '/命令1\n',
                 '//命令1', '///命令1', '/#help', 'help', '/help test', 'help用户', 'ping', 'Ping', 'ping字',
                 'help x 8', '/help:x', 'HELP x', 'help\ttest', 'help x', '查找 4', 'find 2', 'get123',
                 '帮助 1', '/帮助', '/#说明', '#说明  ', '陪伴 hi\nhello', '/ai 你好', '无关查找', 'xxcmd',
                 'a' * 65, 'a' * 20000, 'ping\n', 'abc\nping', 'cmd', '点歌你好', '😄', 'none', 'never'):
        candidates = _command_candidates(index, text)
        for stage in (None, False, True):
            for scene, only_ignored in ((0, False), (1, False), (1, True)):
                results = []
                for handlers in (rules, candidates):
                    calls.clear()
                    matches = manager._iter_matches(handlers, text, event, 'bot', scene, only_ignored, stage)
                    results.append(([(id(h), m.string, m.span(), m.groups(), s) for h, m, s in matches], calls.copy()))
                assert results[0] == results[1], (text, stage, scene, only_ignored)


async def test_command_block_and_index_rebuilt_on_unload():
    manager = _DispatchMixin()
    manager._all_handlers = _rules()
    first = _rule(r'^/命令1\b', block=True, priority=3, event_types=['custom'])
    manager._all_handlers.insert(0, first)
    manager._build_dispatch_index()
    seen = []

    async def fire(matched, *args):
        seen.extend(h for h, _ in matched)

    manager._fire_chain = fire
    event = SimpleNamespace()
    assert await manager._match_handlers(manager._handlers_for('custom'), '命令1', event, 'bot',
                                         False, True, 0, 'u', 'custom', '命令1', fallback_stage=False)
    assert seen == [first]
    assert manager._handlers_for('custom', explicit_only=True) == [first]
    assert len(_command_candidates(_command_index(_rules()), '/命令1')) == 1
    first['func'] = lambda: None
    ref = weakref.ref(first['func'])
    del first
    seen.clear()
    manager._all_handlers = []
    manager._build_dispatch_index()
    gc.collect()
    assert ref() is None and not manager._command_indexes


def test_small_or_unindexable_handler_lists_skip_the_index():
    assert _command_index(_rules()[:4]) is None
    assert _command_index([_rule(r'^foo.*$') for _ in range(30)]) is None


def test_explicit_and_alias_indexes_keep_order_and_clear_on_reload():
    pm = _DispatchMixin()
    rules = [_rule(rf'^/(?:cmd{i}|指令{i}|cmd{i})\s+(\S+)$', event_types=[INTERACTION_CREATE]) for i in range(20)]
    wildcard = _rule('.*')
    pm._all_handlers = [wildcard, *rules]
    pm._build_dispatch_index()
    explicit = pm._handlers_for(INTERACTION_CREATE, explicit_only=True)
    assert explicit is pm._handlers_for(INTERACTION_CREATE, explicit_only=True)
    assert explicit == rules
    assert pm._handlers_for(INTERACTION_CREATE) == [wildcard, *rules]
    index = pm._command_indexes[id(explicit)]
    assert _command_candidates(index, '/cmd2 ok') == [rules[2]]
    assert _command_candidates(index, '/指令2 ok') == [rules[2]]
    assert not _command_candidates(index, 'unknown')
    pm._all_handlers = [wildcard]
    pm._build_dispatch_index()
    assert not pm._handlers_for(INTERACTION_CREATE, explicit_only=True)
    assert id(explicit) not in pm._command_indexes


async def test_group_restricted_routes_keep_interceptors_bindings_and_explicit_only(monkeypatch):
    settings = {'non_at_message.enabled': False, 'non_at_message.ignore_at_other_user': True}
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda app, key, default=None: settings.get(key, default))
    pm = _DispatchMixin()
    pm._check_blacklist = lambda event: None
    seen = []

    async def interceptor(event):
        seen.append('intercept')

    async def fire(matched, *args):
        seen.extend(h['name'] for h, _ in matched)

    pm._fire_chain = fire
    pm._all_interceptors = [dict(func=interceptor, is_coro=True)]
    special = _rule('.*', name='special', ignore_at_check=True, event_types=[GROUP_MESSAGE_CREATE])
    wildcard = _rule('.*', name='all', ignore_at_check=True)
    pm._all_handlers = [_rule('.*', name='normal'), wildcard, special]
    pm._build_dispatch_index()

    async def check(*expected, explicit=False, mentions=None):
        seen.clear()
        event = Event.from_websocket('bot', {'t': GROUP_MESSAGE_CREATE, 'd': {'content': 'text', 'group_openid': 'g', 'mentions': mentions}})
        assert await pm.dispatch(event, None, explicit_only=explicit, wait_handlers=True) is bool(expected)
        assert seen == ['intercept', *expected]

    await check('all', 'special')
    await check('special', explicit=True)
    special['_allowed_bots'] = {'another'}
    await check(explicit=True)
    settings['non_at_message.enabled'] = True
    await check('normal', 'all')
    await check('all', mentions=[{'id': 'other'}])
    pm._all_handlers = [_rule('.*', name='new')]
    pm._build_dispatch_index()
    await check(mentions=[{'id': 'other'}])
    await check('new', mentions=[{'bot': True, 'is_you': True}])
