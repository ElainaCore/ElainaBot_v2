"""向上阅读聊天记录时，翻页、图片加载和新消息都应保留阅读位置。"""

import asyncio
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.e2e


async def test_scroll_to_older_messages(e2e_client, auth_cookies):
    playwright = pytest.importorskip('playwright.async_api')
    origin = str(e2e_client.make_url('/'))
    requests, errors = [], []
    release = asyncio.Event()
    short = False

    async def respond(route):
        url = urlsplit(route.request.url)
        if url.netloc != urlsplit(origin).netloc:
            return await route.abort()
        if not url.path.startswith('/api/'):
            return await route.continue_()
        data = {
            '/api/bots': {'bots': [{'appid': 'bot', 'name': '伊蕾娜'}]},
            '/api/message/chats': {'chats': [{'appid': 'bot', 'chat_id': 'group', 'group_name': '测试群'}], 'total': 1},
        }.get(url.path, {})
        if url.path == '/api/message/history':
            cursor = route.request.post_data_json.get('cursor', '')
            requests.append(cursor)
            if cursor == 'older':
                await release.wait()
            if cursor == 'oldest' and requests.count('oldest') == 1:
                return await route.fulfill(status=503, json={'message': '暂时不可用'})
            start = {'': 120, 'older': 60, 'oldest': 0}[cursor]
            messages = [
                dict(id=i, appid='bot', user_id='u', nickname='小花', message_id=f'm{i}', content=f'消息 {i}',
                     timestamp=f'2026-12-25 13:{i // 60:02d}:{i % 60:02d}')
                for i in range(start, start + (1 if short else 60))
            ]
            data = dict(messages=messages, has_more=start > 0, next_cursor={120: 'older', 60: 'oldest', 0: ''}[start])
        await route.fulfill(json={'success': True, 'data': data})

    async with playwright.async_playwright() as engine:
        channel = None
        if not Path(engine.chromium.executable_path).exists():
            if sys.platform != 'win32':
                pytest.skip('Playwright Chromium 未安装')
            channel = 'msedge'
        browser = await engine.chromium.launch(channel=channel)
        try:
            page = await browser.new_page(base_url=origin, has_touch=True)
            page.set_default_timeout(6000)
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            await page.context.add_cookies([{'name': name, 'value': value, 'url': origin} for name, value in auth_cookies.items()])
            await page.route('**/*', respond)
            await page.route_web_socket('**/ws/panel', lambda socket: None)
            await page.goto('/web/messages')
            await page.locator('.chat-select').first.click()
            body = page.locator('.history-body')
            await body.get_by_text('消息 179', exact=True).wait_for()
            await body.hover()
            await body.evaluate('el => el.scrollTop = 0')
            first = body.locator('[data-timeline-key="bot:m120"] .message-row')
            await first.wait_for()
            assert await body.locator('.history-start button').count() == 0
            assert requests == ['']
            before = (await first.bounding_box())['y']
            await page.mouse.wheel(0, -120)
            await body.get_by_text('正在加载更早消息…').wait_for()
            await page.mouse.wheel(0, -120)
            release.set()
            await body.get_by_text('消息 119', exact=True).wait_for()
            await page.wait_for_function("() => document.querySelector('.history-body').scrollTop > 1000")
            # 等待触顶回弹结束，避免只验证恢复位置后的第一帧。
            await page.wait_for_timeout(450)
            assert abs((await first.bounding_box())['y'] - before) < 2
            assert requests == ['', 'older']

            await body.evaluate('el => el.scrollTop = 0')
            await body.get_by_text('消息 60', exact=True).wait_for()
            await body.press('PageUp')
            await body.get_by_text('继续上滑重试', exact=False).wait_for()
            await body.press('ArrowUp')
            await body.get_by_text('消息 59', exact=True).wait_for()
            await body.evaluate('el => el.scrollTop = 0')
            await body.get_by_text('没有更早的消息了').wait_for()
            await body.press('PageUp')
            assert requests == ['', 'older', 'oldest', 'oldest']

            # 短列表没有可滚动的距离，必须能通过触摸手势继续加载。
            short = True
            requests.clear()
            await page.set_viewport_size({'width': 375, 'height': 800})
            await page.reload()
            await page.locator('.chat-select').first.click()
            await first.wait_for()
            assert await body.evaluate('el => el.scrollHeight === el.clientHeight')
            assert requests == ['']
            await body.dispatch_event('touchstart', {'touches': [{'identifier': 1, 'clientX': 100, 'clientY': 150}]})
            await body.dispatch_event('touchmove', {'touches': [{'identifier': 1, 'clientX': 100, 'clientY': 160}]})
            assert requests == ['']
            for y in (205, 230, 260):
                await body.dispatch_event('touchmove', {'touches': [{'identifier': 1, 'clientX': 100, 'clientY': y}]})
            await body.dispatch_event('touchend', {'touches': []})
            await body.get_by_text('消息 60', exact=True).wait_for()
            assert requests == ['', 'older']
            assert not errors
        finally:
            release.set()
            await browser.close()


async def test_scroll_up_during_image_load(e2e_client, auth_cookies):
    playwright = pytest.importorskip('playwright.async_api')
    origin = str(e2e_client.make_url('/'))
    release_image = asyncio.Event()
    sockets = []
    chat = dict(appid='bot', chat_id='u', nickname='小花')
    # 多屏长短消息交替，打开会话时也要在虚拟列表测高后定位到最后一条。
    messages = [
        dict(id=i, appid='bot', user_id='u', message_id=f'm{i}', timestamp=f'2026-12-25 13:00:{i:02d}',
             content=f'消息 {i}' if i % 2 else '钓鱼结果\n' * 8)
        for i in range(25)
    ]
    messages[-1].update(is_self=True, content=f'钓到了一条鱼！\n\n![鱼 #512px #512px]({origin}fish.svg)')

    async def respond(route):
        url = urlsplit(route.request.url)
        if url.netloc != urlsplit(origin).netloc:
            return await route.abort()
        if url.path == '/fish.svg':
            await release_image.wait()
            return await route.fulfill(content_type='image/svg+xml', body='<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512"/>')
        if not url.path.startswith('/api/'):
            return await route.continue_()
        data = {
            '/api/bots': {'bots': [{'appid': 'bot', 'name': '伊蕾娜'}]},
            '/api/message/chats': {'chats': [chat], 'total': 1},
            '/api/message/history': {'messages': messages, 'has_more': False},
        }.get(url.path, {})
        await route.fulfill(json={'success': True, 'data': data})

    def send_live(i):
        live = dict(appid='bot', user_id='u', log_type='message', message_id=f'm{i}', content=f'新消息 {i}',
                    timestamp=f'2026-12-25 13:00:{i:02d}')
        sockets[-1].send(json.dumps({'type': 'new_log', 'data': live}))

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
            await page.route_web_socket('**/ws/panel', sockets.append)
            await page.goto('/web/messages')
            await page.get_by_role('button', name='私聊', exact=True).click()
            await page.locator('.chat-select').first.click()
            body = page.locator('.history-body')
            row = body.locator('[data-timeline-key="bot:m24"] .message-row')
            await row.wait_for()
            await body.hover()
            bottom = await body.evaluate('el => el.scrollHeight - el.clientHeight')
            assert abs(await body.evaluate('el => el.scrollTop') - bottom) <= 1
            await page.mouse.wheel(0, -48)
            await page.wait_for_function("y => document.querySelector('.history-body').scrollTop <= y - 47", arg=bottom)
            before = (await row.bounding_box())['y']
            release_image.set()
            await row.locator('img.md-image').evaluate('img => img.decode()')
            assert abs((await row.bounding_box())['y'] - before) < 2

            send_live(25)
            jump = page.get_by_role('button', name='1 条新消息')
            await jump.wait_for()
            assert abs((await row.bounding_box())['y'] - before) < 2

            await jump.click()
            await body.get_by_text('新消息 25', exact=True).wait_for()
            send_live(26)
            await body.get_by_text('新消息 26', exact=True).wait_for()
            assert await body.evaluate('el => el.scrollHeight - el.scrollTop - el.clientHeight <= 1')

            # 同一帧内图片先于 scroll 事件加载，回调也要尊重刚刚发生的上滑。
            await body.evaluate("""el => {
                el.scrollTop -= 32
                el.querySelector('img.md-image').dispatchEvent(new Event('load'))
            }""")
            await page.get_by_role('button', name='回到最新').wait_for()
            assert await body.evaluate('el => el.scrollHeight - el.scrollTop - el.clientHeight >= 31')
        finally:
            release_image.set()
            await browser.close()
