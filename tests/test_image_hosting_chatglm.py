"""智谱上传、失败降级和已下线图床的覆盖安装回归测试。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from modules.image_hosting import beds
from modules.image_hosting.beds import chatglm
from modules.image_hosting.beds._common import detect_mime
from modules.image_hosting.main import ImageHosting

_PNG = b'\x89PNG\r\n\x1a\n' + b'sample'
_URL = 'https://images.example.com/image.png'


def test_retired_files_are_never_imported(monkeypatch):
    stale = [SimpleNamespace(name=name) for name in ('xingye', 'nature')]
    monkeypatch.setattr(beds.pkgutil, 'iter_modules', lambda path: stale)
    load = Mock()
    monkeypatch.setattr(beds.importlib, 'import_module', load)
    assert beds.discover_beds() == []
    load.assert_not_called()


@pytest.mark.parametrize(('data', 'mime'), [
    (_PNG, 'image/png'),
    (b'\xff\xd8\xff', 'image/jpeg'),
    (b'GIF89a', 'image/gif'),
    (b'RIFF1234WEBP', 'image/webp'),
])
def test_mime_without_magic(data, mime):
    assert detect_mime(data) == mime


@pytest.mark.parametrize('status', [404, 410])
async def test_missing_endpoint_skips_then_recovers(monkeypatch, status, caplog):
    clock = Mock(return_value=1000)
    monkeypatch.setattr(chatglm, 'time', SimpleNamespace(monotonic=clock))
    post = Mock(side_effect=[
        httpx.Response(status, text='Not Found'),
        httpx.Response(200, json={'status': 0, 'result': {'file_url': _URL}}),
    ])
    monkeypatch.setattr(httpx, 'post', post)
    bed = chatglm.Bed({'enabled': True})
    spare = SimpleNamespace(is_available=lambda: True, upload=AsyncMock(return_value='https://backup.example.com/a'))
    hosting = ImageHosting({}, None, {'chatglm': bed, 'backup': spare})

    assert await hosting.upload_any(_PNG) == 'https://backup.example.com/a'
    assert f'HTTP {status}' in caplog.text
    assert not hosting.status()['chatglm']
    assert (await hosting.upload_chatglm(_PNG))[0] is False
    assert await hosting.upload_any(_PNG) == 'https://backup.example.com/a'
    assert post.call_count == 1
    assert post.call_args.kwargs['files']['file'] == ('image.png', _PNG, 'image/png')
    assert 'Accept-Encoding' not in post.call_args.kwargs['headers']

    clock.return_value += 600
    assert hosting.is_chatglm_available()
    assert await hosting.upload_any(_PNG) == _URL
    assert post.call_count == 2
    assert spare.upload.await_count == 2


@pytest.mark.parametrize(('response', 'reason'), [
    (httpx.Response(503), 'HTTP 503'),
    (httpx.Response(200, text='not json'), 'JSON'),
    (httpx.Response(200, json=[]), '格式'),
    (httpx.Response(200, json={'code': 401, 'result': {'file_url': _URL}}), 'code=401'),
    (httpx.Response(200, json={'status': 1, 'result': {'file_url': _URL}}), 'status=1'),
    (httpx.Response(200, json={'result': None}), 'file_url'),
    (httpx.Response(200, json={'result': {'file_url': 'http://'}}), 'file_url'),
    (httpx.Response(200, json={'result': {'file_url': 'javascript:alert(1)'}}), 'file_url'),
    (httpx.ReadTimeout('sensitive'), '超时'),
    (httpx.ConnectError('sensitive'), '请求失败'),
])
async def test_upload_error_is_actionable(monkeypatch, response, reason, caplog):
    post = Mock(side_effect=[response])
    monkeypatch.setattr(httpx, 'post', post)
    bed = chatglm.Bed({'enabled': True})
    success, message = await bed.upload(_PNG)
    assert success is False
    assert reason in message
    assert reason in caplog.text
    assert 'sensitive' not in caplog.text
    assert bed.is_available()


async def test_disabled_and_invalid_inputs_make_no_request(monkeypatch):
    post = Mock()
    monkeypatch.setattr(httpx, 'post', post)
    assert (await chatglm.Bed({}).upload(_PNG))[0] is False
    bed = chatglm.Bed({'enabled': True})
    for data in (None, b'', b'a' * (20 * 1024 * 1024 + 1)):
        assert (await bed.upload(data))[0] is False
    post.assert_not_called()
