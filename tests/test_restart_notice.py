"""验证系统插件重启完成通知使用原机器人的消息设置。"""

import re
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.base.config import cfg
from core.message._http import MSG_TYPE_MARKDOWN, MSG_TYPE_TEXT, _HttpMixin
from core.message.sender import MessageSender


@pytest.mark.parametrize('use_markdown', [True, False])
@pytest.mark.parametrize(('group_id', 'endpoint'), [('group', '/v2/groups/group/messages'), ('c2c', '/v2/users/user/messages')])
async def test_restart_notice_format(system_app, monkeypatch, use_markdown, group_id, endpoint):
    admin = system_app.admin
    settings = {'message.use_markdown': use_markdown, 'message.markdown_suffix': '全局后缀'}
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default: settings.get(key, default))
    monkeypatch.setattr(cfg, 'get', lambda name, key, default=None: default)
    request = AsyncMock(return_value=(True, {'id': 'sent'}))
    monkeypatch.setattr(_HttpMixin, '_request', request)
    bot = SimpleNamespace(sender=MessageSender(SimpleNamespace(appid='bot')))
    app = SimpleNamespace(_bots={'bot': bot})
    monkeypatch.setattr('core.application.get_app', lambda: app)

    await admin._send_restart_notice(
        {
            'appid': 'bot',
            'user_id': 'user',
            'group_id': group_id,
            'message_id': 'original',
            'restart_time': datetime.now().isoformat(),
        }
    )

    request.assert_awaited_once()
    assert request.await_args.args == ('POST', endpoint)
    payload = request.await_args.kwargs['json']
    assert payload['msg_id'] == 'original'
    assert payload['msg_type'] == (MSG_TYPE_MARKDOWN if use_markdown else MSG_TYPE_TEXT)
    assert ('content' if use_markdown else 'markdown') not in payload
    content = payload['markdown']['content'] if use_markdown else payload['content']
    prefix = r'<@user>\n' if use_markdown else ''
    assert re.fullmatch(prefix + r'✅ 重启完成！\n🕒 耗时: \d+ms', content)


async def test_restart_notice_waits_for_original_bot(system_app, monkeypatch):
    admin = system_app.admin
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default: appid == 'original')
    first = SimpleNamespace(sender=AsyncMock())
    original = SimpleNamespace(sender=AsyncMock())
    app = SimpleNamespace(_bots={'first': first})
    monkeypatch.setattr('core.application.get_app', lambda: app)

    async def start_original_bot(delay):
        app._bots['original'] = original

    monkeypatch.setattr(admin, 'asyncio', SimpleNamespace(sleep=start_original_bot))
    await admin._send_restart_notice(
        {
            'appid': 'original',
            'user_id': 'user',
            'group_id': 'group',
            'message_id': 'message',
            'restart_time': datetime.now().isoformat(),
        }
    )
    first.sender.send_to_group.assert_not_awaited()
    original.sender.send_to_group.assert_awaited_once()
    assert original.sender.send_to_group.await_args.args[1].startswith('<@user>\n')
