"""发布版群文件卡片按需加载，下载与播放是独立操作。"""

import io
import json
import sys
import wave
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from aiohttp import web

from core.storage.log import LogService
from tests.test_message_paste import PNG
from web.tools._message import group_files, shared

pytestmark = pytest.mark.e2e


async def test_group_file_cards(e2e_client, auth_cookies, tmp_path, monkeypatch):
    playwright = pytest.importorskip('playwright.async_api')
    origin = str(e2e_client.make_url('/'))
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as stream:
        stream.setparams((1, 2, 24000, 0, 'NONE', ''))
        stream.writeframes(bytes(24000 * 2 * 6))
    sound = buf.getvalue()
    base = 'https://njc-download.ftn.qq.com/ftn_handler/'
    photo = dict(content_type='file', filename='相片.PNG', size=len(PNG), url=base + 'image')
    audio = dict(content_type='file', filename='会议录音.WAV', size=len(sound), url=base + 'audio?key=x%2By')
    user = dict(appid='app', user_id='member', timestamp=f'{date.today()} 10:20:30')
    sockets, previews, downloads = [], [], []
    logs = LogService(tmp_path, 'app')
    bot = SimpleNamespace(appid='app', name='bot', log_service=logs)
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'app': bot}))
    logs.add_sync('message', dict(user, group_id='group', message_id='first', direction='receive', group_files=[photo, audio]))
    assert await logs._flush_type('message')

    async def download(request, file):
        downloads.append(file)
        return web.Response(body=sound, content_type='application/octet-stream')

    monkeypatch.setattr(group_files, '_stream_file', download)

    async def respond(route):
        request = route.request
        url = urlsplit(request.url)
        if request.url in (photo['url'], audio['url']):
            previews.append(request.url)
            return await route.fulfill(body=PNG if request.url == photo['url'] else sound, content_type='application/octet-stream')
        if url.netloc != urlsplit(origin).netloc:
            return await route.abort()
        if not url.path.startswith('/api/') or url.path in ('/api/message/history', '/api/message/group-file'):
            return await route.continue_()
        data = {
            '/api/bots': {'bots': [{'appid': 'app', 'name': 'bot'}]},
            '/api/message/chats': {'chats': [{'appid': 'app', 'chat_id': 'group'}], 'total': 1},
        }.get(url.path, {})
        return await route.fulfill(json={'success': True, 'data': data})

    async with playwright.async_playwright() as engine:
        channel = None
        if not Path(engine.chromium.executable_path).exists():
            if sys.platform != 'win32':
                pytest.skip('Playwright Chromium 未安装')
            channel = 'msedge'
        browser = await engine.chromium.launch(channel=channel, args=['--mute-audio'])
        try:
            page = await browser.new_page(base_url=origin, viewport={'width': 375, 'height': 800})
            page.set_default_timeout(7000)
            await page.context.add_cookies([dict(name=name, value=value, url=origin) for name, value in auth_cookies.items()])
            await page.route('**/*', respond)
            await page.route_web_socket('**/ws/panel', lambda socket: sockets.append(socket))
            await page.goto('/web/messages')
            await page.locator('.chat-select').first.click()
            play = page.get_by_role('button', name='播放音频 会议录音.WAV')
            await play.wait_for()
            assert not previews and not downloads
            assert not await page.locator('.message-row').filter(has_text='ftn_handler').count()
            async with page.expect_download() as pending:
                await page.get_by_role('link', name='下载 会议录音.WAV').click()
            saved = await pending.value
            assert saved.suggested_filename == audio['filename']
            assert (await saved.path()).read_bytes() == sound
            assert not previews and downloads == [audio]
            await play.click()
            await page.wait_for_function("document.querySelector('.group-file audio')?.currentTime > 0")
            await page.get_by_role('button', name='暂停音频 会议录音.WAV').click()
            await play.wait_for()
            assert await page.locator('.group-file audio').evaluate('a => a.paused')
            await page.get_by_role('button', name='预览图片 相片.PNG').click()
            await page.wait_for_function("document.querySelector('.message-lightbox img')?.naturalWidth === 1")
            await page.keyboard.press('Escape')
            assert set(previews) == {photo['url'], audio['url']} and len(downloads) == 1
            raw = json.dumps({'d': {'attachments': [dict(audio, filename='现场.mp3')]}})
            live = dict(user, group_id='group', message_id='next', log_type='message', raw_message=raw)
            sockets[-1].send(json.dumps({'type': 'new_log', 'data': live}))
            await page.get_by_role('button', name='播放音频 现场.mp3').wait_for()
            assert await page.locator('.group-file').evaluate_all('els => els.every(e => e.getBoundingClientRect().right <= innerWidth)')
        finally:
            await browser.close()
            await logs.shutdown()
