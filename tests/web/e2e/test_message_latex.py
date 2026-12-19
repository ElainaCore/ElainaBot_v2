"""使用本地 Playwright 浏览器检查发布的消息面板。"""

import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

SAMPLE = (
    r'${\textcolor{#e9c46a}{✧}\quad\rotatebox{-17}{\textcolor{#e9c46a}{丰收}}\quad\rotatebox{164}{\textcolor{#7fb5b0}{平安}}}$'
    '\\\n\\\n'
    r'$\rotatebox{90}{\textcolor{#8ab17d}{顺遂}}$'
)


@pytest.mark.e2e
async def test_message_rotatebox(e2e_client):
    playwright = pytest.importorskip('playwright.async_api')
    messages = [SAMPLE, r'$\rotatebox{90) scale(3)}{x}$ $\bbox[2px]{\frac{1}{2}}$']
    responses = {
        '/api/bots': {'bots': [{'appid': 'bot', 'name': 'bot'}]},
        '/api/message/chats': {'chats': [{'appid': 'bot', 'chat_id': 'group'}], 'total': 1},
        '/api/message/history': {
            'messages': [
                {'id': i, 'message_id': str(i), 'content': content, 'appid': 'bot', 'user_id': 'user', 'timestamp': '2026-01-01 12:00:00'}
                for i, content in enumerate(messages, 1)
            ],
        },
    }

    async def mock_api(route):
        await route.fulfill(json={'success': True, 'data': responses.get(urlsplit(route.request.url).path, {})})

    async with playwright.async_playwright() as engine:
        channel = None
        if not Path(engine.chromium.executable_path).exists():
            if sys.platform != 'win32':
                pytest.skip('Playwright Chromium 未安装')
            channel = 'msedge'
        browser = await engine.chromium.launch(channel=channel)
        try:
            page = await browser.new_page()
            await page.route('**/api/**', mock_api)
            await page.goto(str(e2e_client.make_url('/web/messages')))
            await page.locator('.chat-select').first.click()
            bubbles = page.locator('.message-bubble')
            first = bubbles.first
            await first.locator('.md-latex-rendered').nth(1).wait_for(timeout=5000)
            rotated = first.locator('g[transform*="rotate("]')
            assert await rotated.all_text_contents() == ['丰收', '平安', '顺遂']
            for i, (angle, color) in enumerate([(-17, '#e9c46a'), (164, '#7fb5b0'), (90, '#8ab17d')]):
                group = rotated.nth(i)
                assert f'rotate({angle})' in await group.get_attribute('transform')
                assert await group.locator('g[fill]').first.get_attribute('fill') == color
            vertical = await first.locator('svg').last.bounding_box()
            assert vertical['height'] > vertical['width']
            assert await bubbles.last.locator('.md-latex-error').text_content() == r'$\rotatebox{90) scale(3)}{x}$'
            assert await bubbles.last.locator('.md-latex-rendered svg').count() == 1
        finally:
            await browser.close()
