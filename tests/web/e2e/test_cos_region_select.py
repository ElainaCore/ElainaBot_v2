"""发布版模块配置编辑器通过实际面板接口读取和保存 COS 地域。"""

import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

pytestmark = pytest.mark.e2e

REGIONS = {
    'ap-beijing-1', 'ap-beijing', 'ap-nanjing', 'ap-shanghai', 'ap-guangzhou', 'ap-chengdu', 'ap-chongqing',
    'ap-shenzhen-fsi', 'ap-shanghai-fsi', 'ap-beijing-fsi', 'ap-hongkong', 'ap-singapore', 'ap-jakarta',
    'ap-seoul', 'ap-bangkok', 'ap-tokyo', 'ap-osaka', 'me-saudi-arabia', 'na-siliconvalley', 'na-ashburn',
    'sa-saopaulo', 'eu-frankfurt',
}


async def test_image_hosting_cos_regions(e2e_client, api_config_dir, auth_cookies):
    playwright = pytest.importorskip('playwright.async_api')
    origin = str(e2e_client.make_url('/'))
    for module in ('image_hosting', 'other'):
        folder = Path(api_config_dir) / 'modules' / module
        (folder / 'data').mkdir(parents=True)
        (folder / 'main.py').write_text(f"__module_meta__ = {{'name': '{module}'}}", encoding='utf-8')
        (folder / 'data/config.yaml').write_text(
            'qq_file:\n  enabled: true\n  target_id: group\ncos:\n  enabled: false\n  region: ap-guangzhou\n', encoding='utf-8',
        )
    config = Path(api_config_dir) / 'modules/image_hosting/data/config.yaml'
    errors = []

    async def route_request(route):
        url = urlsplit(route.request.url)
        if url.netloc != urlsplit(origin).netloc:
            return await route.abort()
        if url.path.startswith('/api/') and url.path not in {'/api/modules/scan', '/api/config-file/read', '/api/config-file/save'}:
            return await route.fulfill(json={'success': True, 'data': {}})
        return await route.continue_()

    async with playwright.async_playwright() as engine:
        channel = None
        if not Path(engine.chromium.executable_path).exists():
            if sys.platform != 'win32':
                pytest.skip('Playwright Chromium 未安装')
            channel = 'msedge'
        browser = await engine.chromium.launch(channel=channel)
        try:
            page = await browser.new_page()
            await page.context.add_cookies([{'name': name, 'value': value, 'url': origin} for name, value in auth_cookies.items()])
            page.set_default_timeout(6000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            await page.route('**/*', route_request)
            await page.goto(origin + 'web/plugins')
            image = page.locator('.module-entry').filter(has_text='image_hosting').get_by_title('配置', exact=True)
            await image.click()
            host = page.get_by_label('分片上传 Host', exact=True)
            region = page.get_by_label('COS 存储桶地域', exact=True)
            assert await host.input_value() == '默认'
            assert await region.input_value() == 'ap-guangzhou'
            assert set(await host.locator('optgroup option').evaluate_all('options => options.map(o => o.value)')) == {f'cos.{code}.myqcloud.com' for code in REGIONS}
            assert set(await region.locator('optgroup option').evaluate_all('options => options.map(o => o.value)')) == REGIONS
            await host.select_option('COS同地区')
            await region.select_option('ap-shanghai')
            assert 'ap-shanghai' in await host.locator('option:checked').inner_text()
            await host.select_option('cos.me-saudi-arabia.myqcloud.com')
            await page.get_by_role('button', name='源码', exact=True).click()
            source = page.locator('.cfg-editor')
            raw = await source.input_value()
            assert yaml.safe_load(raw)['qq_file']['upload_host'] == 'cos.me-saudi-arabia.myqcloud.com'
            await source.fill(raw.replace('cos.me-saudi-arabia.myqcloud.com', 'ap-beijing-1'))
            await page.get_by_role('button', name='可视化', exact=True).click()
            assert await host.input_value() == 'cos.ap-beijing-1.myqcloud.com'
            await page.set_viewport_size({'width': 375, 'height': 740})
            assert await page.locator('.cfg-visual').evaluate('el => el.scrollWidth <= el.clientWidth + 1')
            await host.select_option('cos.ap-guangzhou.myqcloud.com')
            async with page.expect_response('**/api/config-file/save') as saved:
                await page.get_by_role('button', name='保存', exact=True).click()
            assert (await (await saved.value).json())['success']
            data = yaml.safe_load(config.read_text('utf-8'))
            assert data['qq_file'] == {'enabled': True, 'target_id': 'group', 'upload_host': 'cos.ap-guangzhou.myqcloud.com'}
            assert data['cos'] == {'enabled': False, 'region': 'ap-shanghai'}
            await page.locator('.cfg-modal .close-btn').click()
            await image.click()
            assert await host.input_value() == 'cos.ap-guangzhou.myqcloud.com'
            await page.locator('.cfg-modal .close-btn').click()
            await page.locator('.module-entry').filter(has_text='other').get_by_title('配置', exact=True).click()
            await page.locator('.cfg-visual').wait_for()
            assert not await page.locator('.cfg-visual select').count()
            assert not errors
        finally:
            await browser.close()
