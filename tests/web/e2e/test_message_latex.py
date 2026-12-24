"""使用本地 Playwright 浏览器检查发布的消息面板。"""

import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

SAMPLE = (
    r'${\textcolor{#e9c46a}{✧}\quad\rotatebox{-17}{\textcolor{#e9c46a}{丰收}}\quad\rotatebox{164}{\textcolor{#7fb5b0}{平安}}}$'
    '\\\n\\\n'
    r'$\rotatebox{90}{\textcolor{#8ab17d}{顺遂}}$'
)


pytestmark = pytest.mark.e2e


@pytest.fixture
async def panel(e2e_client):
    playwright = pytest.importorskip('playwright.async_api')
    messages = []

    async def mock_api(route):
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

            async def show(*contents):
                messages[:] = contents
                await page.goto(str(e2e_client.make_url('/web/messages')))
                await page.locator('.chat-select').first.click()
                return page.locator('.message-bubble')

            yield page, show
        finally:
            await browser.close()


async def test_message_rotatebox(panel):
    _, show = panel
    bubbles = await show(SAMPLE, r'$\rotatebox{90) scale(3)}{x}$ $\bbox[2px]{\frac{1}{2}}$')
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


async def test_message_latex_boxes(panel):
    page, show = panel
    source = (
        r'$\raisebox{.5em}{甲}\raisebox{-0.25em}{乙}\quad\scalebox{2}[.5]{缩放}\reflectbox{镜像}$' '\n\n'
        r'$\resizebox{4em}{!}{字}$ $\resizebox*{!}{2em}{$\frac{1}{2}$}$' '\n\n'
        r'$\colorbox{yellow}{\scalebox{1.2}{\textcolor[HTML]{0088FF}{中文}}}\quad\textcolor{red!50!blue}{混色}$'
    )
    bubble = (await show(source)).first
    rows = bubble.locator('.md-latex-rendered')
    await rows.nth(3).wait_for(timeout=5000)
    assert not page.workers
    assert await rows.first.locator('g[transform="translate(0,500)"]').count()
    assert await rows.first.locator('g[transform="translate(0,-250)"]').count()
    assert await rows.first.locator('g[transform*="scale(2,0.5)"]').count()
    assert await rows.first.locator('g[transform*="scale(-1,1)"]').count()
    for idx, dimension, expected in [(1, 2, 4000), (2, 3, 2000)]:
        box = await rows.nth(idx).locator('svg').first.get_attribute('viewBox')
        assert float(box.split()[dimension]) == pytest.approx(expected, abs=1)
    assert await rows.last.locator('[fill="#0088FF"]').text_content() == '中文'
    assert await rows.last.locator('[fill="#800080"]').text_content() == '混色'
    await page.locator('.message-editor').fill(source)
    await page.get_by_role('button', name='预览', exact=True).click()
    await page.locator('.composer-preview .md-latex-rendered').nth(3).wait_for(timeout=5000)
    await page.get_by_role('button', name='编辑', exact=True).click()
    assert await page.locator('.message-editor').input_value() == source


async def test_message_tikz_local_render_and_fallback(panel):
    page, show = panel
    requests = []
    page.on('request', lambda request: requests.append(urlsplit(request.url).path))
    source = (
        r'\begin{tikzpicture}\draw[teal,->] (0,0) -- (2,1) node[right]{终点};\end{tikzpicture}' '\n\n'
        r'$\tikz{\fill[red] (0,0) circle (4pt);}$' '\n\n'
        r'\begin{tikzcd}A\arrow{r}&B\end{tikzcd}' '\n\n'
        r'\begin{tikzpicture}\badcmd (0,0);\end{tikzpicture}'
    )
    bubble = (await show(source)).first
    await bubble.locator('.md-latex-error').wait_for(timeout=12000)
    assert 'badcmd' in await bubble.locator('.md-latex-error').text_content()
    assert len(page.workers) == 1
    images = await bubble.locator('.md-latex-rendered img').evaluate_all('nodes => nodes.map(n => [n.naturalWidth, n.src])')
    assert len(images) == 3
    for width, src in images:
        assert width > 0 and src.startswith('data:image/svg+xml')
        svg = unquote(src)
        assert '<path ' in svg
        assert all(tag not in svg for tag in ('<script', '<style', '<foreignObject', 'xlink:href='))
    assert '终点' in unquote(images[0][1])
    assert 'fill="red"' in unquote(images[1][1])
    assert 'tikz-arrowed-path' in unquote(images[2][1])
    assert '/web/assets/messageLatex.js' not in requests
    async with page.workers[0].expect_event('close', timeout=5000):
        await page.locator('.nav-item').first.click()
    assert not page.workers


async def test_message_mixed_renderers(panel):
    page, show = panel
    bubble = (await show(r'$x^2$ $\tikz{\draw (0,0) -- (1,1);}$ $\frac{1}{2}$')).first
    await bubble.locator('.md-latex-rendered img').wait_for(timeout=12000)
    await bubble.locator('.md-latex-rendered svg').nth(1).wait_for(timeout=5000)
    assert await bubble.locator('.md-latex-rendered').count() == 3
    assert not await bubble.locator('.md-latex-error').count()
    assert len(page.workers) == 1


async def test_message_latex_errors_stay_local(panel):
    _, show = panel
    source = (
        r'$\raisebox{foo}{x}$ $\scalebox{Infinity}{y}$ $\resizebox{1em) scale(3)}{!}{z}$' '\n\n'
        r'$\href{https://example.org/}{链接}\quad\SI{9.8}{\metre\per\second\squared}\quad\longdiv{123}$' '\n\n'
        r'$\sout{删除}\quad\uwave{波浪}\quad\textcircled{福}\quad\ce{H2O}$' '\n\n'
        r'$$\begin{aligned}a&=b\\c&=d\end{aligned}$$'
    )
    bubble = (await show(source)).first
    await bubble.locator('.md-latex-rendered').nth(2).wait_for(timeout=5000)
    assert await bubble.locator('.md-latex-error').count() == 3
    assert not await bubble.locator('a,script,foreignObject,[href]').count()
    assert await bubble.locator('[data-mml-node="menclose"] path[stroke-width]').count()
