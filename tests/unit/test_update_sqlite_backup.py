import sqlite3
import zipfile
from contextlib import ExitStack, closing
from pathlib import Path

from web.tools._updater.framework import FrameworkUpdater


def test_backup_captures_committed_wal_and_preserves_file_selection(tmp_path):
    project = tmp_path / '项目 # 5%'
    project.mkdir()
    updater = FrameworkUpdater(str(project))
    (project / 'config').mkdir()
    (project / 'config' / 'settings.yaml').write_text('logging:\n  dir: botlogs\n', encoding='utf-8')
    bot_dir = project / 'data' / 'botlogs' / '123'
    bot_dir.mkdir(parents=True)
    (bot_dir / 'statistics.db').write_bytes(b'excluded')
    (project / 'main.py').write_text('# unchanged', encoding='utf-8')
    (project / 'plugins').mkdir()
    (project / 'plugins' / 'local.py').touch()
    dbs = [bot_dir / 'data.db', bot_dir / 'dau.db', project / 'data' / 'cache # 3%.sqlite']
    with ExitStack() as connections:
        for db in dbs:
            conn = connections.enter_context(closing(sqlite3.connect(db)))
            assert conn.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
            conn.execute('PRAGMA wal_autocheckpoint=0')
            conn.execute('CREATE TABLE items (value TEXT)')
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            conn.execute("INSERT INTO items VALUES ('committed')")
            conn.commit()
            assert Path(str(db) + '-wal').stat().st_size > 0
            conn.execute("INSERT INTO items VALUES ('pending')")

        backup = updater.backup_current_version()
        assert backup
        with zipfile.ZipFile(backup) as archive:
            assert set(archive.namelist()) == {'config/settings.yaml', 'main.py', *(db.relative_to(project).as_posix() for db in dbs)}
            assert archive.read('main.py') == b'# unchanged'
            for db in dbs:
                restored = Path(archive.extract(db.relative_to(project).as_posix(), tmp_path / 'restore'))
                with closing(sqlite3.connect(restored.as_uri() + '?immutable=1', uri=True)) as reader:
                    assert reader.execute('PRAGMA integrity_check').fetchone() == ('ok',)
                    assert reader.execute('SELECT * FROM items').fetchall() == [('committed',)]


def test_failed_sqlite_backup_leaves_only_previous_complete_archive(tmp_path):
    updater = FrameworkUpdater(str(tmp_path))
    (tmp_path / 'main.py').write_bytes(b'# application')
    previous = Path(updater.backup_current_version())
    contents = previous.read_bytes()
    db_dir = tmp_path / 'data' / 'log' / '123'
    db_dir.mkdir(parents=True)
    (db_dir / 'data.db').write_bytes(b'not a database')

    assert updater.backup_current_version() is None
    assert list(previous.parent.iterdir()) == [previous]
    assert previous.read_bytes() == contents


def test_non_sqlite_db_and_its_companions_are_preserved(tmp_path):
    updater = FrameworkUpdater(str(tmp_path))
    files = {
        'cache.DB-wal': b'legacy writer metadata',
        'cache.DB-shm': b'legacy shared state',
        'cache.DB-journal': b'legacy log',
        'cache.DB': b'legacy database with a different file header',
        'empty.db': b'',
        'orphan.sqlite-wal': b'no corresponding primary',
    }
    for name, contents in files.items():
        (tmp_path / name).write_bytes(contents)

    backup = updater.backup_current_version()
    assert backup
    with zipfile.ZipFile(backup) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == files


def test_regular_file_write_error_aborts_backup(tmp_path, monkeypatch):
    updater = FrameworkUpdater(str(tmp_path))
    (tmp_path / 'main.py').touch()

    def fail_write(self, path, arcname):
        raise OSError('archive write failed')

    monkeypatch.setattr(zipfile.ZipFile, 'write', fail_write)
    assert updater.backup_current_version() is None
    assert list((tmp_path / 'data' / 'backup').iterdir()) == []
