from types import SimpleNamespace

from core.base.python_source import read_dict_assignment
from web.tools._bots import iter_bots
from web.tools._market.install import _clear_dir_except_persistent


def test_iter_bots_filters_explicit_manager():
    bots = {'1001': object(), '1002': object()}
    manager = SimpleNamespace(_bots=bots)

    assert iter_bots(None) == []
    assert iter_bots(manager, '1001') == [('1001', bots['1001'])]
    assert iter_bots(manager) == list(bots.items())


def test_read_dict_assignment(tmp_path):
    source = tmp_path / 'plugin.py'
    source.write_text("__plugin_meta__ = {'name': 'demo', 'version': 2}\n", encoding='utf-8')

    assert read_dict_assignment(str(source), '__plugin_meta__') == {'name': 'demo', 'version': 2}
    assert read_dict_assignment(str(source), '__module_meta__') is None

    source.write_text("__plugin_meta__ = ['demo']\n", encoding='utf-8')
    assert read_dict_assignment(str(source), '__plugin_meta__') is None

    source.write_text('__plugin_meta__ = unknown_name\n', encoding='utf-8')
    assert read_dict_assignment(str(source), '__plugin_meta__') is None

    source.write_text('__plugin_meta__ = {\n', encoding='utf-8')
    assert read_dict_assignment(str(source), '__plugin_meta__') is None


def test_clear_dir_except_persistent(tmp_path):
    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    (data_dir / 'config.json').write_text('{}', encoding='utf-8')
    config_dir = tmp_path / 'config'
    config_dir.mkdir()
    (config_dir / 'config.toml').write_text('[plugin]\nenabled = true\n', encoding='utf-8')
    (tmp_path / 'main.py').write_text('', encoding='utf-8')
    cache_dir = tmp_path / 'cache'
    cache_dir.mkdir()
    (cache_dir / 'state').write_text('', encoding='utf-8')

    _clear_dir_except_persistent(str(tmp_path))

    assert {path.name for path in tmp_path.iterdir()} == {'config', 'data'}
    assert (data_dir / 'config.json').is_file()
    assert (config_dir / 'config.toml').is_file()

    _clear_dir_except_persistent(str(tmp_path / 'missing'))


def test_clear_directory_keeps_local_json_in_place(tmp_path):
    (tmp_path / 'prefs.JSON').write_bytes(b'{"custom": true}')
    (tmp_path / 'asset.json').mkdir()
    (tmp_path / 'old.py').touch()

    assert _clear_dir_except_persistent(tmp_path)

    assert [p.name for p in tmp_path.iterdir()] == ['prefs.JSON']
    assert (tmp_path / 'prefs.JSON').read_bytes() == b'{"custom": true}'


def test_module_retention_excludes_root_json(tmp_path):
    (tmp_path / 'config').mkdir()
    (tmp_path / 'prefs.json').touch()

    assert _clear_dir_except_persistent(tmp_path, module=True)

    assert [p.name for p in tmp_path.iterdir()] == ['config']
