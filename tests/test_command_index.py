"""对比指令索引与未筛选的匹配链，含重载、原始优先级和斜杠重试。"""

import gc
import re
import weakref
from types import SimpleNamespace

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
        _rule(r'^' + 'a' * 65 + '$'), _rule(r'^/命令1\b'), _rule(r'^点歌(.*)$'),
    ]
    rules.extend([_rule('ping', fallback=True), _rule(r'(?s)^(.+)$', fallback=True)])
    index = _command_index(rules)
    assert index is not None
    event = SimpleNamespace()
    for text in ('', ' ', '/命令1', '命令1', '/命令10', '#命令1', '命令1X', '/命令1 参数', '/命令1\n',
                 '//命令1', '///命令1', '/#help', 'help', '/help test', 'help用户', 'ping', 'Ping', 'ping字',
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
