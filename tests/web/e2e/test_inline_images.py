"""Markdown 图片与按需加载按钮的行内尺寸。"""

import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from tests.test_message_paste import PNG

pytestmark = pytest.mark.e2e


async def test_inline_image_sizes(e2e_client):
    playwright = pytest.importorskip('playwright.async_api')
    origin = urlsplit(str(e2e_client.make_url('/'))).netloc
    requests = []
    cos = 'album-123.cos.ap-shanghai.myqcloud.com'
    qq = 'gchat.qpic.cn'
    thumbs = [f"{i}: ![图片 #35px #35px](https://{cos}/{i}.jpg)  <qqbot-cmd-input text='查看{i}' show='x1' />" for i in range(1, 5)]
    content = '  |  '.join(thumbs[:2]) + '\n' + '  |  '.join(thumbs[2:])
    content += f'\n左 ![横图 #96px #42px](https://{qq}/inline.jpg) 右\n![大图 #2400px #600px](https://{qq}/banner.jpg)'
    portrait = 'https://t.lala.fan/imgs/jltj/%E5%90%BE%E7%8E%8B.jpg'
    content += '\n' + r'![#640px #901px]\(https\://t.lala.fan/imgs/jltj/%E5%90%BE%E7%8E%8B.jpg)'
    content += '\n' + rf'左 ![缩略图 #32px #32px]\(https\://{qq}/small.jpg\) 右 ![]\(https://{qq}/empty.jpg)'
    content += '\n' + r'`![#20px #20px]\(https\://t.lala.fan/literal.jpg)`'

    async def mock(route):
        url = urlsplit(route.request.url)
        if url.hostname in (cos, qq, 't.lala.fan'):
            requests.append(url.path)
            return await route.fulfill(body=PNG, content_type='image/png')
        if url.netloc != origin:
            return await route.abort()
        if not url.path.startswith('/api/'):
            return await route.continue_()
        data = {
            '/api/bots': {'bots': [{'appid': 'bot', 'name': 'bot'}]},
            '/api/message/chats': {'chats': [{'appid': 'bot', 'chat_id': 'group'}], 'total': 1},
            '/api/message/history': {'messages': [
                dict(id=1, message_id='1', appid='bot', content=content, is_self=True, timestamp='2026-01-01 12:00:00')
            ]},
        }
        await route.fulfill(json={'success': True, 'data': data.get(url.path, {})})

    async with playwright.async_playwright() as engine:
        channel = None
        if not Path(engine.chromium.executable_path).exists():
            if sys.platform != 'win32':
                pytest.skip('Playwright Chromium 未安装')
            channel = 'msedge'
        browser = await engine.chromium.launch(channel=channel)
        try:
            page = await browser.new_page()
            page.set_default_timeout(5000)
            await page.route('**/*', mock)
            for width in (1480, 375):
                requests.clear()
                await page.set_viewport_size({'width': width, 'height': 820})
                await page.goto(str(e2e_client.make_url('/web/messages')))
                await page.locator('.chat-select').first.click()
                bubble = page.locator('.message-bubble').first
                buttons = bubble.locator('.md-image-placeholder')
                await buttons.first.wait_for()
                await bubble.locator('img.md-image').evaluate_all('images => Promise.all(images.map(i => i.decode()))')
                assert await buttons.count() == 4 and not set(requests).intersection({'/1.jpg', '/2.jpg', '/3.jpg', '/4.jpg'})
                # 长图会让首个缩略图移出视口。先滚到按钮，避免点击时的自动滚动影响坐标比较。
                await buttons.first.scroll_into_view_if_needed()
                measure = 'els => els.map(el=>[el.getBoundingClientRect().x,el.getBoundingClientRect().y,el.offsetWidth,el.offsetHeight])'
                elements = bubble.locator('.md-image-placeholder,img.md-image')
                before = await elements.evaluate_all(measure)
                assert all(s[2:] == [35, 35] for s in before[:4])
                assert before[0][1] == before[1][1] < before[2][1] == before[3][1]
                assert before[4][2:] == [96, 42]
                assert 0 < before[5][2] <= 400 and abs(before[5][2] - before[5][3] * 4) <= 2
                assert len(before) == 9
                assert await elements.nth(6).get_attribute('src') == portrait
                assert await elements.nth(6).get_attribute('alt') == '消息图片'
                assert await elements.nth(6).get_attribute('width') == '640'
                assert await elements.nth(6).get_attribute('height') == '901'
                assert 0 < before[6][2] <= 400 and abs(before[6][2] * 901 / 640 - before[6][3]) <= 2
                assert before[7][2:] == [32, 32] and await elements.nth(7).get_attribute('alt') == '缩略图'
                assert await elements.nth(8).get_attribute('alt') == '消息图片'
                assert '/literal.jpg' not in requests and 'literal.jpg' in await bubble.locator('code').inner_text()
                assert await bubble.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
                await buttons.first.click()
                await bubble.locator('img[alt="图片"]').evaluate('image => image.decode()')
                assert await elements.evaluate_all(measure) == before
                assert await buttons.count() == 3 and requests.count('/1.jpg') == 1
                assert not set(requests).intersection({'/2.jpg', '/3.jpg', '/4.jpg'})
        finally:
            await browser.close()
