"""图床发现、旧版清理和图片类型识别。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from modules.image_hosting import beds
from modules.image_hosting.beds._common import detect_mime
from modules.image_hosting.main import ImageHosting

_RETIRED = ('xingye', 'nature', 'chatglm')


def test_retired_files_are_never_imported(monkeypatch):
    stale = [SimpleNamespace(name=name) for name in _RETIRED]
    monkeypatch.setattr(beds.pkgutil, 'iter_modules', lambda path: stale)
    load = Mock()
    monkeypatch.setattr(beds.importlib, 'import_module', load)
    assert beds.discover_beds() == []
    load.assert_not_called()


def test_retired_providers_expose_no_upload_methods():
    providers = {cls.name: cls({'enabled': True}) for cls in beds.discover_beds()}
    hosting = ImageHosting({}, None, providers)
    for name in _RETIRED:
        assert name not in hosting.status()
        assert hosting.get_bed(name) is None
        assert not hasattr(hosting, f'upload_{name}')
        assert not hasattr(hosting, f'is_{name}_available')


@pytest.mark.parametrize(('data', 'mime'), [
    (b'\x89PNG\r\n\x1a\n', 'image/png'),
    (b'\xff\xd8\xff', 'image/jpeg'),
    (b'GIF89a', 'image/gif'),
    (b'RIFF1234WEBP', 'image/webp'),
])
def test_mime_without_magic(data, mime):
    assert detect_mime(data) == mime
