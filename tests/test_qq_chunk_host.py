"""QQ 图床和普通分片共用 COS 上传 Host，不改动签名、下载直链或分片确认。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core import application
from core.message import media
from core.module.manager import ModuleContext
from modules.image_hosting import main
from modules.image_hosting.beds import _common
from modules.image_hosting.beds.qq_file import Bed

_HOST = 'qq-upload-123.cos.accelerate.myqcloud.com'
_URL = f'https://{_HOST}/a%2Fb+1?q-signature=a%2Bb%3D&k=1&k=2'
_REGIONAL = _URL.replace('accelerate', 'ap-shanghai')
_SIGNED = '&q-header-list=content-length%3Bhost'
_ENDPOINT = '/v2/groups/group/files'
_OK = SimpleNamespace(status_code=200)


def _sender(url=_URL, responses=(_OK, _OK)):
    parts = [{'index': i, 'presigned_url': f'{url}&part={i}'} for i in (1, 2)]
    prepare = {'upload_id': 'id', 'block_size': 3, 'parts': parts}
    result = {'file_info': 'file', 'raw_url': _URL, 'ttl': 60}
    return SimpleNamespace(
        _appid='bot',
        _client=SimpleNamespace(put=AsyncMock(side_effect=responses)),
        post_json=AsyncMock(side_effect=[(True, prepare), (True, {}), (True, {}), (True, result)]),
    )


def _hosting(host, enabled=True):
    cfg = {'qq_file': {'enabled': enabled, 'upload_host': host}, 'cos': {'enabled': False, 'region': 'ap-shanghai'}}
    return main.ImageHosting(cfg, None, {'qq_file': Bed(cfg['qq_file'])})


@pytest.mark.parametrize('host', ['COS同地区', 'ap-shanghai', 'cos.ap-shanghai.myqcloud.com', 'qq-upload-123.cos.ap-shanghai.myqcloud.com'])
async def test_image_hosting_rewrites_only_part_puts(host):
    sender = _sender()
    result = await _hosting(host).upload_qq_file(b'abcde', sender=sender, target_id='group')
    assert result['url'] == _URL + '&response-content-type=image%2Fjpeg'
    assert result['ttl'] == 60
    puts = sender._client.put.await_args_list
    assert [call.args[0] for call in puts] == [f'{_REGIONAL}&part={i}' for i in (1, 2)]
    assert [call.kwargs['content'] for call in puts] == [b'abc', b'de']
    assert puts[0].kwargs['headers'] == {'Content-Length': '3'}


@pytest.mark.parametrize(('host', 'url'), [
    ('默认', _URL), ('default', _URL), (None, _URL), ('', _URL),
    ('other-123.cos.ap-shanghai.myqcloud.com', _URL), ('cos.ap-shanghai.myqcloud.com.evil.test', _URL),
    ('ap-shanghai', 'https://elsewhere.test/upload?key=x'), ('ap-shanghai', _URL.replace('accelerate', 'ap-beijing')),
    ('ap-shanghai', _REGIONAL), ('ap-shanghai', _URL.replace('https:', 'http:')),
])
async def test_default_or_incompatible_host_keeps_original_url(host, url):
    sender = _sender(url)
    assert (await _hosting(host).upload_qq_file(b'abcde', sender=sender, target_id='group'))['success']
    assert [call.args[0] for call in sender._client.put.await_args_list] == [f'{url}&part={i}' for i in (1, 2)]


@pytest.mark.parametrize('failure', [TimeoutError(), SimpleNamespace(status_code=403)])
async def test_preferred_host_failure_replays_only_the_affected_put(monkeypatch, failure):
    sender = _sender(_URL + _SIGNED, (failure, _OK, _OK))
    modules = {'image_hosting': _hosting('COS同地区')}
    monkeypatch.setattr(application, '_app', SimpleNamespace(module_manager=modules))
    monkeypatch.setattr(media, 'CHUNK_THRESHOLD', 1)
    assert await media.upload_media_bytes(sender, b'abcde', 1, _ENDPOINT) == 'file'
    first, fallback, last = sender._client.put.await_args_list
    assert first.args[0] == _REGIONAL + _SIGNED + '&part=1'
    assert first.kwargs['headers']['Host'] == _HOST
    assert fallback.args[0] == _URL + _SIGNED + '&part=1'
    assert fallback.kwargs['content'] == first.kwargs['content'] == b'abc'
    assert fallback.kwargs['headers'] == {'Content-Length': '3'}
    assert last.args[0] == _URL + _SIGNED + '&part=2'
    assert [call.args[0].split('/')[-1] for call in sender.post_json.await_args_list] == ['upload_prepare', 'upload_part_finish', 'upload_part_finish', 'files']


async def test_local_file_follows_current_module_on_reload_or_disable(monkeypatch, tmp_path):
    modules = {}
    monkeypatch.setattr(application, '_app', SimpleNamespace(module_manager=modules))
    path = tmp_path / 'source'
    path.write_bytes(b'abcde')
    for instance, expected in [
        (None, _URL), (_hosting('COS同地区'), _REGIONAL), (_hosting('默认'), _URL),
        (_hosting('ap-shanghai'), _REGIONAL), (_hosting('ap-shanghai', False), _URL), (None, _URL),
    ]:
        modules['image_hosting'] = instance
        sender = _sender()
        assert await media.chunked_upload(sender, path, 4, _ENDPOINT) == 'file'
        assert sender._client.put.await_args_list[0].args[0] == expected + '&part=1'


async def test_existing_qq_file_section_gains_default_and_preserves_settings(tmp_path, monkeypatch):
    ctx = ModuleContext('image_hosting', str(tmp_path), None)
    old = {'enabled': True, 'target_id': 'group', 'target_type': 'group', 'priority': 12}
    ctx.save_config({'qq_file': old})
    monkeypatch.setattr(_common, '_executor', None)
    hosting = await main.setup(ctx)
    try:
        assert ctx.read_config()['qq_file'] == {**old, 'upload_host': '默认'}
        assert hosting.qq_file_upload_host == '默认'
    finally:
        await main.teardown()
