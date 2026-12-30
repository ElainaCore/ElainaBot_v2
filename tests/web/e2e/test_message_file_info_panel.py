"""验证发布版消息面板的 file_info 表单和本地语音解码，外部请求全部拦截。"""

import io
import math
import struct
import sys
import wave
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from core.message.silk import _find_converter, audio_to_silk
from tests.test_message_paste import PNG

pytestmark = pytest.mark.e2e


def tone():
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as stream:
        stream.setparams((1, 2, 24000, 0, 'NONE', ''))
        stream.writeframes(b''.join(struct.pack('<h', int(3600 * math.sin(i * math.pi / 24))) for i in range(12000)))
    return buf.getvalue()


async def test_direct_and_cached_audio(e2e_client):
    playwright = pytest.importorskip('playwright.async_api')
    if not _find_converter():
        pytest.skip('无本地 SILK 转换器')
    voice = audio_to_silk(tone())
    requests, sends, errors = [], [], []
    image_path = '/api/media/' + 'a' * 32 + '.png'
    audio_path = '/api/media/' + 'b' * 32 + '.silk'
    labels = ['说明\n[图片]' + image_path, '[语音]' + audio_path, '[语音]/api/media/' + 'c' * 32 + '.silk']
    origin = urlsplit(str(e2e_client.make_url('/'))).netloc

    async def mock(route):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != origin:
            return await route.abort()
        requests.append(url.path)
        if not url.path.startswith('/api/'):
            return await route.continue_()
        if url.path == image_path:
            return await route.fulfill(body=PNG, content_type='image/png')
        if url.path == audio_path:
            return await route.fulfill(body=voice, content_type='application/octet-stream')
        if url.path.startswith('/api/media/'):
            return await route.fulfill(status=404)
        if url.path == '/api/message/send':
            headers = f'Content-Type: {request.headers["content-type"]}\r\n\r\n'.encode()
            form = BytesParser().parsebytes(headers + request.post_data_buffer)
            sends.append({part.get_param('name', header='content-disposition'): part.get_payload(decode=True) for part in form.get_payload()})
        responses = {
            '/api/bots': {'bots': [{'appid': 'bot', 'name': 'bot'}]},
            '/api/message/chats': {'chats': [{'appid': 'bot', 'chat_id': 'group'}], 'total': 1},
            '/api/message/history': {'messages': [
                dict(id=i, message_id=str(i), content=label, appid='bot', is_self=True, source='web_panel', timestamp='2026-01-01 12:00:00')
                for i, label in enumerate(labels, 1)
            ] + [dict(id=4, message_id='4', content='请发给我', user_id='member-4', nickname='小白',
                      appid='bot', is_self=False, timestamp='2026-01-01 12:00:01')]},
        }
        return await route.fulfill(json={'success': True, 'data': responses.get(url.path, {})})

    async with playwright.async_playwright() as engine:
        channel = None
        if not Path(engine.chromium.executable_path).exists():
            if sys.platform != 'win32':
                pytest.skip('Playwright Chromium 未安装')
            channel = 'msedge'
        browser = await engine.chromium.launch(channel=channel, args=['--mute-audio'])
        try:
            page = await browser.new_page()
            page.set_default_timeout(7000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            await page.route('**/*', mock)
            await page.goto(str(e2e_client.make_url('/web/messages')))
            await page.locator('.chat-select').first.click()
            await page.wait_for_function('document.querySelector(".message-bubble img.md-image")?.naturalWidth === 1')
            assert not any(path.endswith('.wasm') for path in requests)
            await page.get_by_role('button', name='播放语音').first.click()
            await page.wait_for_function('document.querySelector("audio")?.duration > 0.3')
            assert await page.locator('audio').evaluate('a => a.src.startsWith("blob:") && a.duration < 0.7')
            await page.get_by_role('button', name='播放语音').click()
            await page.get_by_text('文件已过期或无法播放', exact=False).wait_for()
            await page.get_by_role('button', name='媒体', exact=True).click()
            await page.get_by_role('button', name='file_info 直发').click()
            info = page.get_by_label('file_info', exact=True)
            await info.fill('{"msg_type":7,"msg_id":"old","media":{"file_info":"test+/=","file_type":3}}')
            assert await info.input_value() == 'test+/='
            assert await page.get_by_label('媒体类型').input_value() == '3'
            await page.get_by_role('button', name='发送', exact=True).click()
            await page.wait_for_function('document.querySelector("[aria-label=file_info]").value === ""')
            assert sends[0]['file_info'] == b'test+/=' and sends[0]['content'] == b''
            assert sends[0]['msg_id'] != b'old' and 'media' not in sends[0]
            await page.set_viewport_size({'width': 375, 'height': 740})
            # 等待 Vue 处理窄屏切换，避免把旧视口里的编辑器当成可见。
            await page.locator('.chat-history-panel').wait_for(state='hidden')
            await page.locator('.chat-select').first.click()
            await page.get_by_role('button', name='file_info 直发').click()
            await info.fill('abc+123==')
            await page.locator('.timeline-avatar:enabled').click(delay=620)
            assert await page.get_by_label('媒体说明', exact=True).input_value() == '<@member-4>'
            assert await info.input_value() == 'abc+123==' and len(sends) == 1
            await page.get_by_label('关联预览文件').set_input_files({'name': 'sample.png', 'mimeType': 'image/png', 'buffer': PNG})
            assert await page.locator('.composer-card').evaluate('el => el.scrollWidth <= el.clientWidth + 1')
            await page.get_by_role('button', name='发送', exact=True).click()
            await page.wait_for_function('document.querySelector("[aria-label=file_info]").value === ""')
            assert sends[1]['preview'] == PNG and 'media' not in sends[1]
            assert sends[1]['content'] == b'<@member-4>'
            assert sends[1]['media_file_type'] == b'1'
            assert not errors
        finally:
            await browser.close()
