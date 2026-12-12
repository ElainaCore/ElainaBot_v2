import sqlite3
from contextlib import closing
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from web.tools._database import import_csv


def _zip(files):
    buffer = BytesIO()
    with ZipFile(buffer, 'w', compression=ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.fixture
async def importer(tmp_path, monkeypatch):
    appid = '123'
    manager = SimpleNamespace(get_bot=lambda _: None, _log_base=tmp_path)
    monkeypatch.setattr(import_csv.message_state, '_bot_manager', manager)
    monkeypatch.setattr(import_csv.cfg, 'get_bot_config', lambda _: {'secret': 'test'})
    monkeypatch.setattr(import_csv.cfg, 'get', lambda _name, _key, default: default)
    app = web.Application()
    app.router.add_post('/api/database/import-csv', import_csv.handle_import_csv)

    async with TestClient(TestServer(app)) as client:

        async def upload(files, *, overwrite=False):
            form = FormData({'appid': appid, 'overwrite': str(overwrite).lower()})
            for name, data in files.items():
                form.add_field('file', data, filename=name)
            async with client.post('/api/database/import-csv', data=form) as response:
                return response.status, await response.json()

        yield upload, tmp_path / appid / 'data.db'


async def test_csv_first_import_creates_database_for_configured_bot(importer):
    upload, path = importer
    assert not path.exists()

    status, body = await upload({'friends.csv': b'openid,union_openid\nfriend-1,union-1\n'})

    assert status == 200
    assert body['data'] == {'user': {'added': 1, 'kept': 0, 'deleted': 0}}
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT user_id FROM members').fetchall() == [('friend-1',)]


async def test_overwrite_uses_all_csv_and_zip_parts(importer):
    upload, path = importer
    status, _ = await upload({'groups.csv': b'group_openid\ngroup-1\nold-group\n'})
    assert status == 200
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE groups_users SET group_name='kept name' WHERE group_id='group-1'")

    status, body = await upload(
        {
            'groups.csv': b'group_openid\ngroup-1\ngroup-2\n',
            'export.ZIP': _zip(
                {
                    'nested/part_1.CSV': b'group_openid,union_group_openid,join_time\ngroup-2,union-2,0\ngroup-3,union-3,0\n',
                    'nested/part_2.csv': b'\xef\xbb\xbfuser_openid\nfriend-1\n',
                    '__MACOSX/nested/._part_2.csv': b'ignored',
                    'info.txt': b'ignored',
                }
            ),
        },
        overwrite=True,
    )

    assert status == 200
    assert body['data'] == {
        'group': {'added': 2, 'kept': 1, 'deleted': 1},
        'user': {'added': 1, 'kept': 0, 'deleted': 0},
    }
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT group_id, group_name FROM groups_users ORDER BY group_id').fetchall() == [
            ('group-1', 'kept name'),
            ('group-2', ''),
            ('group-3', ''),
        ]
        assert db.execute('SELECT user_id FROM members').fetchall() == [('friend-1',)]


@pytest.mark.parametrize(
    ('archive', 'message'),
    [
        (b'invalid archive', 'ZIP 无法读取'),
        (_zip({'info.txt': b'ignored'}), '没有可导入的 CSV'),
        (_zip({'part_1.csv': b'group_openid\nnew-group\n', 'nested/invalid.csv': b'unknown\nvalue\n'}), 'export.zip/nested/invalid.csv'),
    ],
)
async def test_invalid_zip_leaves_existing_groups_untouched(importer, archive, message):
    upload, path = importer
    status, _ = await upload({'groups.csv': b'group_openid\nold-group\n'})
    assert status == 200

    status, body = await upload({'export.zip': archive}, overwrite=True)

    assert status == 400
    assert message in body['message']
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT group_id FROM groups_users').fetchall() == [('old-group',)]


async def test_zip_checks_decompressed_csv_size(importer, monkeypatch):
    upload, _ = importer
    monkeypatch.setattr(import_csv, '_MAX_UPLOAD', 1024)
    archive = _zip({'part_1.csv': b'group_openid\n' + b'group-1\n' * 200})
    assert len(archive) < 1024

    status, body = await upload({'export.zip': archive})

    assert status == 400
    assert '按 ZIP 解压后计算' in body['message']
