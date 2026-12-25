"""会话详情中的群人数、授权状态及群成员卡片。"""

import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.e2e


async def test_group_details_and_member_cards(e2e_client, auth_cookies):
    playwright = pytest.importorskip('playwright.async_api')
    origin = str(e2e_client.make_url('/'))
    chat = dict(appid='123', chat_id='group', group_name='测试群', group_member_num=258,
                bot_member_role='admin', recv_msg_setting='all', allow_proactive_msg=True, is_full_access=True)
    member = dict(appid='123', user_id='ABCD0123456789EF12', nickname='小花')

    async def respond(route):
        url = urlsplit(route.request.url)
        if url.netloc != urlsplit(origin).netloc:
            return await route.abort()
        if not url.path.startswith('/api/'):
            return await route.continue_()
        data = {
            '/api/bots': {'bots': [{'appid': '123', 'name': '伊蕾娜'}]},
            '/api/message/chats': {'chats': [chat], 'total': 1},
            '/api/message/group-members': {'members': [member]},
        }.get(url.path, {})
        await route.fulfill(json={'success': True, 'data': data})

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
            await page.context.add_cookies([{'name': name, 'value': value, 'url': origin} for name, value in auth_cookies.items()])
            await page.route('**/*', respond)
            await page.route_web_socket('**/ws/panel', lambda socket: None)
            for width in (1440, 375):
                await page.set_viewport_size({'width': width, 'height': 820})
                await page.goto('/web/messages')
                await page.locator('.chat-select').first.click()
                await page.get_by_role('button', name='会话详情', exact=True).click()
                details = page.locator('.conversation-details')
                assert await details.locator('.details-profile strong').text_content() == '测试群（258 人）'
                assert '群成员人数' not in await details.locator('dl').inner_text()
                assert '123：伊蕾娜' in await details.inner_text()
                assert await details.locator('.permission-row').first.text_content() == '机器人身份管理员'
                assert await details.locator('.details-status').all_inner_texts() == ['全量接入', '主动接入']
                await details.get_by_text('查看该群用户').click()
                card = page.locator('.group-member-card')
                assert await card.locator('.group-member-name').inner_text() == '小花'
                assert await card.locator('.group-member-id').inner_text() == 'ABCD***EF12'
                assert member['user_id'] not in await card.inner_text()
                await card.click()
                await page.get_by_role('button', name='会话详情', exact=True).click()
                await details.get_by_role('button', name='复制用户ID', exact=True).wait_for()
                assert await details.locator('dt').first.inner_text() == '用户ID'
                assert await details.locator('dd').first.inner_text() == member['user_id']
                assert await details.locator('.details-member-count').count() == 0
        finally:
            await browser.close()
