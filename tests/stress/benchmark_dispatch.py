"""离线分发基准。叠加 tests 后在仓库根目录运行 python -m tests.stress.benchmark_dispatch。"""

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from pathlib import Path

from core.base.config import cfg
from core.message.event import C2C_MESSAGE_CREATE, GROUP_MEMBER_ADD, GROUP_MESSAGE_CREATE, INTERACTION_CREATE, Event
from core.plugin import decorators
from core.plugin.context import PluginInfo
from core.plugin.manager import PluginManager


async def command(event, match):
    pass


async def poke(event):
    pass


def make_manager(root, count):
    pm = PluginManager(root / 'plugins')
    plugin = PluginInfo('bench', root)
    pm._plugins[plugin.name] = plugin
    start = len(decorators._pending_handlers)
    try:
        for i in range(count):
            # 短指令、带参数指令和通用正则，保留不能使用首词索引的规则。
            pattern = (
                rf'^cmd{i}$', rf'^cmd{i}\s+(\S+)$', rf'^cmd{i}\s+(\d+)\s+(\d+)$',
                rf'^(?:find{i}|查找{i})\s+(.+)$', rf'^echo{i}(.*)$',
            )[i % 5]
            decorators.handler(pattern)(command)
        decorators.handler('^button$', event_types=[INTERACTION_CREATE])(command)
        decorators.on_nudge()(poke)
        plugin.handlers = decorators._pending_handlers[start:]
    finally:
        del decorators._pending_handlers[start:]
    pm._rebuild_handler_list()
    return pm


def cases():
    group = {'group_openid': 'group', 'author': {'member_openid': 'u'}}
    direct = {'author': {'user_openid': 'u'}}
    yield 'text_miss', C2C_MESSAGE_CREATE, {**direct, 'content': '你好'}, False, False
    yield 'quote_command', C2C_MESSAGE_CREATE, {**direct, 'message_type': 103, 'content': '/cmd1 value'}, False, True
    yield 'group_filtered', GROUP_MESSAGE_CREATE, {**group, 'content': '你好'}, False, False
    yield 'group_nudge_self', GROUP_MESSAGE_CREATE, {**group, 'message_type': 104, 'nudge': {'to': {'is_you': True}}}, False, True
    yield 'group_nudge_other', GROUP_MESSAGE_CREATE, {**group, 'message_type': 104, 'nudge': {'to': {'is_you': False}}}, False, False
    yield 'button_explicit', INTERACTION_CREATE, {'type': 11, 'user_openid': 'u', 'data': {'resolved': {'button_data': 'button'}}}, False, True
    yield 'notice_explicit', GROUP_MEMBER_ADD, {**group, 'member_openid': 'u'}, True, False


async def benchmark(root, args):
    (root / 'bot.yaml').write_text(
        'bots:\n  - appid: bench\n    non_at_message: {enabled: false}\n    message: {interaction_explicit_only: true}\n',
        encoding='utf-8',
    )
    cfg.init(root)
    pm = make_manager(root, args.handlers)
    timings = {}
    for label, et, data, explicit, expected in cases():
        payload = {'t': et, 'd': data}
        samples = []
        for _ in range(args.rounds + 1):
            # 只计时分发和空处理器执行，不包含解析、网络、文件读写。
            events = [Event.from_websocket('bench', payload) for _ in range(args.events)]
            handled = 0
            start = time.perf_counter_ns()
            for event in events:
                handled += await pm.dispatch(event, None, explicit_only=explicit, wait_handlers=True)
            samples.append((time.perf_counter_ns() - start) / args.events / 1000)
            if handled != args.events * expected:
                raise AssertionError(f'{label}: {handled} handled')
        timings[label] = round(statistics.median(samples[1:]), 3)
    print(json.dumps({'handlers': args.handlers, 'events': args.events, 'rounds': args.rounds, 'median_us': timings}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='比较单次事件分发耗时，单位为微秒')
    parser.add_argument('--handlers', type=int, default=200)
    parser.add_argument('--events', type=int, default=2000)
    parser.add_argument('--rounds', type=int, default=5)
    options = parser.parse_args()
    if options.handlers < 2 or options.events < 1 or options.rounds < 1:
        parser.error('至少需要两个处理器，每轮至少一条事件，至少一轮')
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(benchmark(Path(tmp), options))
