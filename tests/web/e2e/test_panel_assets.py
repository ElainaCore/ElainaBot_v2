"""通过实际面板路由核对发布文件、缓存和无压缩回退。"""

import gzip
from pathlib import Path

import pytest


async def test_panel_asset_urls(e2e_client, dist_dir):
    from web.setup import _missing_dist_assets

    assert not _missing_dist_assets(dist_dir)
    response = await e2e_client.get('/web/messages')
    assert response.headers['Cache-Control'] == 'no-store'
    assert await response.read() == (Path(dist_dir) / 'index.html').read_bytes()
    missing = await e2e_client.get('/web/assets/missing.js')
    assert missing.status == 404


@pytest.mark.parametrize('asset', ['vendor.js', 'naive-ui.js', 'charts.js', 'OpenAPI.js', 'OpenAPI.css', 'messageLatex.js', 'messageTikz.worker.js'])
async def test_panel_gzip_assets(e2e_client, dist_dir, asset):
    archive = (Path(dist_dir) / 'assets' / (asset + '.gz')).read_bytes()
    url = '/web/assets/' + asset
    headers = {'Accept-Encoding': 'br, GZip, deflate'}
    response = await e2e_client.get(url, headers=headers, auto_decompress=False)
    assert response.status == 200
    assert response.content_type == ('text/css' if asset.endswith('.css') else 'application/javascript')
    assert response.headers['Content-Encoding'] == 'gzip'
    assert response.headers['Vary'] == 'Accept-Encoding'
    assert 'no-cache' in response.headers['Cache-Control']
    assert await response.read() == archive

    headers['If-None-Match'] = response.headers['ETag']
    cached = await e2e_client.get(url, headers=headers)
    assert cached.status == 304
    assert cached.headers['Vary'] == 'Accept-Encoding'

    for encoding in ('identity', '*, gzip;q=0'):
        plain = await e2e_client.get(url, headers={'Accept-Encoding': encoding}, auto_decompress=False)
        assert plain.status == 200
        assert plain.content_type == response.content_type
        assert 'Content-Encoding' not in plain.headers
        assert plain.headers['Vary'] == 'Accept-Encoding'
        assert await plain.read() == gzip.decompress(archive)
