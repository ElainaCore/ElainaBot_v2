"""发布版面板通过实际配置接口读取并保存模块和插件的选择器。"""

import json
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

pytestmark = pytest.mark.e2e

REGIONS = {
    'ap-beijing-1', 'ap-beijing', 'ap-nanjing', 'ap-shanghai', 'ap-guangzhou', 'ap-chengdu', 'ap-chongqing',
    'ap-hongkong', 'ap-singapore', 'ap-jakarta',
    'ap-seoul', 'ap-bangkok', 'ap-tokyo', 'ap-osaka', 'me-saudi-arabia', 'na-siliconvalley', 'na-ashburn',
    'sa-saopaulo', 'eu-frankfurt',
}


@pytest.fixture
async def config_page(e2e_client, auth_cookies):
    playwright = pytest.importorskip('playwright.async_api')
    origin = str(e2e_client.make_url('/'))
    errors = []

    async def route_request(route):
        url = urlsplit(route.request.url)
        if url.netloc != urlsplit(origin).netloc:
            return await route.abort()
        if url.path.startswith('/api/') and url.path not in {
            '/api/modules/scan', '/api/plugins/scan-dirs', '/api/plugins/config-files', '/api/config-file/read', '/api/config-file/save',
        }:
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
            page = await browser.new_page(base_url=origin)
            await page.context.add_cookies([{'name': name, 'value': value, 'url': origin} for name, value in auth_cookies.items()])
            page.set_default_timeout(6000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            await page.route('**/*', route_request)
            yield page
            assert not errors
        finally:
            await browser.close()


async def test_image_hosting_cos_regions(config_page, api_config_dir):
    page = config_page
    for module in ('image_hosting', 'other'):
        folder = Path(api_config_dir) / 'modules' / module
        (folder / 'data').mkdir(parents=True)
        (folder / 'main.py').write_text(f"__module_meta__ = {{'name': '{module}'}}", encoding='utf-8')
        (folder / 'data/config.yaml').write_text(
            'qq_file:\n  enabled: true\n  target_id: group\ncos:\n  enabled: false\n  region: ap-guangzhou\n', encoding='utf-8',
        )
    config = Path(api_config_dir) / 'modules/image_hosting/data/config.yaml'
    declaration = Path(__file__).resolve().parents[3] / 'modules/image_hosting/config.options.yaml'
    shutil.copyfile(declaration, config.parents[1] / declaration.name)
    await page.goto('/web/plugins')
    image = page.locator('.module-entry').filter(has_text='image_hosting').get_by_title('配置', exact=True)
    await image.click()
    host = page.get_by_label('分片上传 Host', exact=True)
    region = page.get_by_label('COS 存储桶地域', exact=True)
    assert await host.input_value() == '默认'
    assert await region.input_value() == 'ap-guangzhou'
    expected_hosts = {f'cos.{code}.myqcloud.com' for code in REGIONS} | {'默认', 'COS同地区', 'cos.accelerate.myqcloud.com'}
    assert set(await host.locator('option').evaluate_all('options => options.map(o => o.value)')) == expected_hosts
    assert set(await region.locator('option').evaluate_all('options => options.map(o => o.value)')) == REGIONS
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


@pytest.mark.parametrize('ext', ['yaml', 'json'])
async def test_plugin_config_select(config_page, api_config_dir, ext):
    page = config_page
    folder = Path(api_config_dir) / 'plugins' / 'demo'
    (folder / 'data').mkdir(parents=True)
    (folder / 'main.py').write_text("raise RuntimeError('面板不应导入插件')", encoding='utf-8')
    config = folder / 'data' / f'prefs.{ext}'
    data = {'prefs': {'mode': 'old-custom', 'level': 1, 'active': False, 'text': 'editable'}}
    if ext == 'yaml':
        config.write_text('# 偏好设置\n' + yaml.safe_dump(data), encoding='utf-8')
    else:
        config.write_text(json.dumps(data), encoding='utf-8')
    fields = {
        'prefs.mode': ['slow', 'fast'],
        'prefs.level': {'label': '等级', 'options': [{'value': 1, 'label': '数字'}, {'value': '1', 'label': '文本'}]},
        'prefs.active': [True, False],
        'prefs.size': {'default': 2, 'options': [1, 2, 3]},
    }
    (folder / 'config.options.yaml').write_text(yaml.safe_dump({config.name: fields}), encoding='utf-8')

    await page.goto('/web/plugins')
    button = page.locator('.plugin-entry').filter(has_text='demo').get_by_title('配置', exact=True)
    await button.click()
    mode = page.get_by_label('mode', exact=True)
    level = page.get_by_label('等级', exact=True)
    active = page.get_by_label('active', exact=True)
    size = page.get_by_label('size', exact=True)
    assert await mode.input_value() == 'old-custom'
    assert await level.locator('option:checked').inner_text() == '数字'
    assert await size.input_value() == '2'
    assert await page.locator('.cfg-visual input[type="text"]').input_value() == 'editable'
    await level.select_option(label='文本')
    await active.select_option('true')
    await page.get_by_role('button', name='源码', exact=True).click()
    raw = await page.locator('.cfg-editor').input_value()
    parsed = (yaml.safe_load if ext == 'yaml' else json.loads)(raw)
    assert parsed == {'prefs': {'mode': 'old-custom', 'level': '1', 'active': True, 'text': 'editable'}}
    await page.get_by_role('button', name='可视化', exact=True).click()
    assert await level.locator('option:checked').inner_text() == '文本'
    await size.select_option('3')
    await mode.select_option('fast')
    async with page.expect_response('**/api/config-file/save') as saved:
        await page.get_by_role('button', name='保存', exact=True).click()
    assert (await (await saved.value).json())['success']
    raw = config.read_text('utf-8')
    if ext == 'yaml':
        assert '# 偏好设置' in raw
    saved_data = (yaml.safe_load if ext == 'yaml' else json.loads)(raw)
    assert saved_data == {'prefs': {'mode': 'fast', 'level': '1', 'active': True, 'size': 3, 'text': 'editable'}}
    await page.locator('.cfg-modal .close-btn').click()
    await button.click()
    assert await level.locator('option:checked').inner_text() == '文本'
    assert await size.input_value() == '3'
    assert await mode.input_value() == 'fast'
