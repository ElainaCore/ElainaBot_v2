"""用框架发送器检查系统指令在两种消息格式下的实际请求。"""

import asyncio
import re
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.base.config import cfg
from core.message._http import MSG_TYPE_MARKDOWN, MSG_TYPE_MEDIA, MSG_TYPE_TEXT, _HttpMixin
from core.message.event import Event
from core.message.sender import MessageSender


@pytest.fixture(params=[True, False], ids=['markdown', 'text'])
def use_md(request, monkeypatch):
    settings = {'message.use_markdown': request.param, 'message.markdown_suffix': '全局后缀'}
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default: settings.get(key, default))
    monkeypatch.setattr(cfg, 'get', lambda name, key, default=None: default)
    monkeypatch.setattr(cfg, 'get_bot_config', lambda appid: {})
    return request.param


@pytest.fixture
def event(monkeypatch):
    data = {'id': 'original', 'author': {'user_openid': 'user'}, 'content': '保留 > 原文'}
    event = Event.from_websocket('bot', {'t': 'C2C_MESSAGE_CREATE', 'd': data})
    event._sender = MessageSender(SimpleNamespace(appid=event.appid))
    monkeypatch.setattr(_HttpMixin, '_request', AsyncMock(return_value=(True, {'id': 'sent'})))
    return event


def sent_text(use_md, *, buttons=False, mention=True):
    payload = _HttpMixin._request.await_args.kwargs['json']
    assert payload['msg_id'] == 'original'
    assert payload['msg_type'] == (MSG_TYPE_MARKDOWN if use_md else MSG_TYPE_TEXT)
    assert ('keyboard' in payload) == (use_md and buttons)
    text = payload['markdown']['content'] if use_md else payload['content']
    assert text.startswith('<@user>') == (use_md and mention)
    assert '全局后缀' not in text
    return text


async def test_basic_replies(system_app, event, use_md):
    basic = system_app.basic
    await basic.get_raw_data(event, None)
    text = sent_text(use_md)
    assert ('```' in text) == use_md
    assert '保留 > 原文' in text
    await basic.about_info(event, None)
    assert ('\n>' in sent_text(use_md)) == use_md


async def test_dm_keeps_user_content(system_app, event, use_md):
    admin = system_app.admin
    event.raw_content = 'dm<@other>\n> 测试按钮[(操作,指令)]'
    await admin.send_dm(event, None)
    assert sent_text(use_md, buttons=True, mention=False) == '<@other>\n> 测试'


async def test_login_result_uses_current_setting(system_app, event, use_md, monkeypatch):
    openapi = system_app.openapi
    session = SimpleNamespace(
        TTL=30,
        start=AsyncMock(return_value={'status': 'waiting', 'login_url': 'https://example.org/login'}),
        poll=AsyncMock(return_value={'status': 'logged_in', 'creds': {'uin': '10', 'developer_id_lite': '20', 'qticket': 'test'}}),
    )
    api = SimpleNamespace(get_bot_list=AsyncMock(return_value={'code': 0, 'data': {'apps': []}}))
    monkeypatch.setattr(openapi, 'QQScanLogin', lambda mobile: session)
    monkeypatch.setattr(openapi, '_get_api', lambda: api)
    monkeypatch.setattr(openapi, '_get_ud', lambda uid: None)
    monkeypatch.setattr(openapi.openapi_store, 'save_legacy_user', lambda *args: True)
    monkeypatch.setattr(openapi, '_last_login_time', {})
    monkeypatch.setattr(openapi, '_login_tasks', {})
    monkeypatch.setattr(openapi, 'asyncio', SimpleNamespace(get_running_loop=asyncio.get_running_loop, create_task=asyncio.create_task, sleep=AsyncMock()))

    await openapi.login(event, None)
    prompt = sent_text(use_md, buttons=True)
    assert ('登录链接' in prompt) == (not use_md)
    assert ('\n>' in prompt) == use_md

    # 指令已返回，等待登录时用户切换了 Markdown 开关。
    event._sender = None
    monkeypatch.setattr(cfg, 'get_bot_setting', lambda appid, key, default: not use_md if key == 'message.use_markdown' else default)
    await openapi._login_tasks[event.user_id][1]
    assert '登录成功' in sent_text(not use_md, buttons=True)


async def test_openapi_replies(system_app, event, use_md, monkeypatch):
    openapi = system_app.openapi
    account = {'uin': '10', 'appId': '20'}
    apps = [{'app_id': '30', 'app_name': '测试', 'app_desc': '第一行\n第二行'}]
    api = SimpleNamespace(
        get_bot_list=AsyncMock(return_value={'code': 0, 'data': {'apps': apps}}),
        get_private_messages=AsyncMock(return_value={'code': 0, 'messages': [{'content': '新通知'}]}),
        get_bot_data=AsyncMock(return_value={'retcode': 0, 'data': {'msg_data': [{}], 'group_data': [{}], 'friend_data': [{}]}}),
    )
    monkeypatch.setattr(openapi, '_get_api', lambda: api)
    monkeypatch.setattr(openapi, '_get_ud', lambda uid: account)
    monkeypatch.setattr(openapi.openapi_store, 'save_legacy_user', lambda *args: True)
    await openapi.get_botlist(event, None)
    text = sent_text(use_md, buttons=True)
    assert '30/测试' in text and '切换appid' in text
    assert ('<qqbot-cmd-input' in text) == use_md
    assert ('\n> ' in text) == use_md
    for handler, arg, expected in [
        (openapi.get_message, '', '新通知'),
        (openapi.get_botdata, '1', '消息统计'),
        (openapi.switch_appid, '99', '提供的AppID无效'),
        (openapi.switch_appid, '30', '新AppID: 30'),
    ]:
        await handler(event, re.fullmatch('(.*)', arg))
        text = sent_text(use_md, buttons=arg != '99')
        assert expected in text
        assert ('```' in text) == use_md


async def test_dau_image_and_navigation(system_app, event, use_md, monkeypatch):
    stats = system_app.stats
    monkeypatch.setattr(MessageSender, '_prepare_uploads', AsyncMock(return_value=[(0, ('file', ''))]))
    await stats._reply_dau(event, datetime(2026, 1, 2), image=('https://example.org/chart.png', 120, 60))
    if use_md:
        assert '![活跃统计 #120px #60px]' in sent_text(use_md, buttons=True)
    else:
        payload = _HttpMixin._request.await_args.kwargs['json']
        assert payload['msg_type'] == MSG_TYPE_MEDIA
        assert payload['media'] == {'file_info': 'file'}
        assert 'dau0102' in payload['content'] and '<@' not in payload['content']
        assert 'keyboard' not in payload
