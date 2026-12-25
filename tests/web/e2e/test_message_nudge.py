"""发布版面板的戳一戳展示、搜索、实时推送与机器人开关。"""

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

pytestmark = pytest.mark.e2e


async def test_nudge_panel(e2e_client, auth_cookies, api_config_dir):
    playwright = pytest.importorskip('playwright.async_api')
    origin = str(e2e_client.make_url('/'))
    errors, sockets = [], []
    summary = dict(from_name='小花', to_name='伊蕾娜', action='戳一戳', is_you=True)
    message = dict(id=1, appid='bot', user_id='user', message_id='n1', nickname='小华', content='小华戳了戳你',
                   timestamp='2026-12-25 15:35:00', direction='receive', nudge=summary, raw_available=True)

    async def respond(route):
        url = urlsplit(route.request.url)
        if url.netloc != urlsplit(origin).netloc:
            return await route.abort()
        if not url.path.startswith('/api/') or url.path in ('/api/config', '/api/config/save'):
            return await route.continue_()
        if url.path == '/api/message/history' and 'raw_id' in route.request.post_data_json:
            return await route.fulfill(json={'success': True, 'data': {'raw_message': '{"d":{"message_type":104}}'}})
        if url.path == '/api/plugins/scan-dirs':
            plugin = dict(directory='demo', enabled=True, files=[], commands=[dict(name='问好', pattern='问好')],
                          nudge_handlers=[dict(name='回应轻触', self_only=True), dict(name='群内互动', self_only=False, group_only=True)])
            return await route.fulfill(json={'success': True, 'dirs': [plugin]})
        results = {
            '/api/bots': {'bots': [{'appid': 'bot', 'name': '伊蕾娜'}]},
            '/api/message/chats': {'chats': [{'appid': 'bot', 'chat_id': 'group', 'group_name': '机器人测试群'}], 'total': 1},
            '/api/message/history': {'messages': [message, dict(message, id=2, message_id='text', nudge=None)]},
            '/api/logs/recent': {'message': [message]},
        }
        await route.fulfill(json={'success': True, 'data': results.get(url.path, {})})

    async with playwright.async_playwright() as engine:
        channel = None
        if not Path(engine.chromium.executable_path).exists():
            if sys.platform != 'win32':
                pytest.skip('Playwright Chromium 未安装')
            channel = 'msedge'
        browser = await engine.chromium.launch(channel=channel)
        try:
            page = await browser.new_page(base_url=origin)
            page.set_default_timeout(6000)
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            await page.context.add_cookies([{'name': name, 'value': value, 'url': origin} for name, value in auth_cookies.items()])
            await page.route('**/*', respond)
            await page.route_web_socket('**/ws/panel', lambda socket: sockets.append(socket))
            await page.goto('/web/messages')
            await page.locator('.chat-select').first.click()
            notice = page.locator('.nudge-notice').first
            assert '伊蕾娜（我）' in await notice.inner_text()
            assert await page.locator('.message-bubble').count() == 1
            await notice.hover()
            await page.locator('.nudge-row').get_by_label('查看原始数据').click()
            await page.get_by_text('"message_type": 104', exact=False).wait_for()
            await page.get_by_label('关闭原始数据').click()
            live = dict(message, group_id='group', message_id='n2', log_type='message', timestamp='2026-12-25 15:36:00',
                        nudge=dict(summary, to_name='小白', is_you=False, action='拍了拍'))
            sockets[0].send(json.dumps({'type': 'new_log', 'data': live}))
            await page.locator('.nudge-notice').nth(1).wait_for()
            await page.get_by_role('button', name='收到', exact=True).click()
            assert await page.locator('.nudge-notice').count() == 2
            await page.get_by_label('搜索已加载消息', exact=True).click()
            await page.get_by_label('搜索已加载消息内容').fill('小白')
            assert await page.locator('.nudge-notice').count() == 1
            assert '拍了拍' in await notice.inner_text() and '（我）' not in await notice.inner_text()
            await page.set_viewport_size({'width': 375, 'height': 740})
            await page.reload()
            await page.locator('.chat-select').first.click()
            await notice.wait_for()
            assert await notice.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
            await page.goto('/web/logs')
            await page.get_by_text('小花 → 伊蕾娜（我）').wait_for()
            await page.goto('/web/plugins')
            await page.get_by_label('搜索插件或模块').fill('戳一戳')
            await page.locator('.plugin-entry-head').first.click()
            await page.get_by_text('回应轻触 · 仅戳我').wait_for()
            await page.get_by_text('群内互动 · 全部目标').wait_for()
            await page.get_by_label('搜索插件或模块').fill('轻触')
            await page.get_by_text('问好', exact=True).wait_for()
            await page.goto('/web/config')
            default_nudge = page.get_by_role('switch', name='戳一戳触发无指令回复', exact=True)
            assert not await default_nudge.is_checked()
            assert await page.get_by_role('switch', name='响应戳一戳', exact=True).count() == 0
            await default_nudge.check()
            async with page.expect_response('**/api/config/save') as saved:
                await page.get_by_role('button', name='保存配置').click()
            assert (await (await saved.value).json())['success']
            config = yaml.safe_load((Path(api_config_dir) / 'config/bot.yaml').read_text(encoding='utf-8'))
            assert 'nudge_enabled' not in config['bots'][0]['message']
            assert config['bots'][0]['message']['default_response_on_nudge'] is True
            await page.reload()
            assert await default_nudge.is_checked()
            assert not errors
        finally:
            await browser.close()
