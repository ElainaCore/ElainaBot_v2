"""面板直发、媒体缓存及历史恢复。QQ 请求全部使用测试替身。"""

import json
import sqlite3
from contextlib import closing
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import FormData

from core.message import media_preview
from core.message.sender import MessageSender
from core.services.media_cleanup import MediaCleanupService
from tests.test_message_paste import PNG
from web.tools._message import shared
from web.tools._message.history import _restore_media_content

INFO = 'local+test/token=='
TARGET = {'appid': 'test-preview', 'chat_id': 'g', 'chat_type': 'group'}
DIRECT = {**TARGET, 'msg_type': 7, 'media': {'file_info': INFO}, 'content': ''}


@pytest.fixture
def panel(api_client, monkeypatch, tmp_path):
    sender = MessageSender(SimpleNamespace(appid=TARGET['appid']))
    sender.bind_instance(media_dir=str(tmp_path))
    post = AsyncMock(return_value=(True, {'id': 'sent'}))
    monkeypatch.setattr(MessageSender, 'post_json', post)
    store = SimpleNamespace(add_sync=Mock(), _resolve_db_path=lambda kind, day: tmp_path / f'{kind}-{day}.db')
    bot = SimpleNamespace(appid=sender._appid, sender=sender, log_service=store)
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={sender._appid: bot}))
    push = Mock()
    monkeypatch.setattr('web.ws.push_log', push)
    media_preview._previews.clear()
    yield SimpleNamespace(sender=sender, post=post, log=store.add_sync, push=push, store=store)
    media_preview._previews.clear()


async def test_numeric_direct_send_and_voice_label(api_client, auth_cookies, panel):
    data = {**DIRECT, 'media_file_type': 3, 'msg_id': 'original', 'send_mode': 'passive', 'message_reference_id': 'ref'}
    response = await api_client.post('/api/message/send', json=data, cookies=auth_cookies)
    assert (await response.json())['success']
    panel.post.assert_awaited_once()
    endpoint, payload = panel.post.await_args.args
    assert endpoint == '/v2/groups/g/messages'
    assert payload == {
        'msg_type': 7, 'msg_seq': payload['msg_seq'], 'media': {'file_info': INFO}, 'content': '', 'msg_id': 'original',
        'message_reference': {'message_id': 'ref', 'ignore_get_message_error': True},
    }
    assert panel.log.call_args.args[1]['content'] == panel.push.call_args.args[1]['content'] == '[语音]'
    assert json.loads(panel.log.call_args.args[1]['raw_message']) == payload


@pytest.mark.parametrize('source', ['preview', 'media', 'plugin'])
async def test_local_cache_after_restart_and_cleanup(api_client, auth_cookies, panel, tmp_path, source):
    if source == 'plugin':
        panel.post.return_value = (True, {'file_info': INFO})
        assert await panel.sender.upload_media(SimpleNamespace(media_upload_endpoint='/files'), PNG, 1) == INFO
        panel.post.return_value = (True, {'id': 'new'})
    else:
        form = FormData({**TARGET, 'msg_type': 'media', 'media_file_type': '1', 'caption': '原说明'})
        if source == 'preview':
            form.add_field('file_info', INFO)
        else:
            panel.post.side_effect = [(True, {'file_info': INFO}), (True, {'id': 'uploaded'}), (True, {'id': 'new'})]
        form.add_field(source, PNG, filename='preview.png', content_type='image/png')
        response = await api_client.post('/api/message/send', data=form, cookies=auth_cookies)
        assert (await response.json())['success']
        assert panel.post.await_count == (1 if source == 'preview' else 2)
        assert panel.post.await_args.args[1]['media'] == {'file_info': INFO}
        assert panel.post.await_args.args[1]['content'] == '原说明'

    panel.post.reset_mock()
    media_preview._previews.clear()
    filename = next(tmp_path.glob('*.png'))
    assert filename.read_bytes() == PNG
    assert INFO not in next(tmp_path.glob('*.ref')).read_text()
    assert not media_preview.find_preview(SimpleNamespace(_appid='other', _media_dir=str(tmp_path)), INFO)
    label = '[图片]/api/media/' + filename.name
    row = {'direction': 'send', 'raw_message': json.dumps(DIRECT), 'content': '[media]'}
    _restore_media_content(row, panel.sender)
    assert row['content'] == label

    body = {**DIRECT, 'chat_type': 'user', 'content': '新说明', 'send_mode': 'custom_event_id', 'custom_id': 'evt'}
    response = await api_client.post('/api/message/send', json=body, cookies=auth_cookies)
    assert (await response.json())['success']
    panel.post.assert_awaited_once()
    endpoint, payload = panel.post.await_args.args
    assert endpoint == '/v2/users/g/messages'
    assert payload['event_id'] == 'evt' and payload['content'] == '新说明'
    assert panel.log.call_args.args[1]['content'] == f'新说明\n{label}'
    MediaCleanupService(str(tmp_path))._do_cleanup(float('inf'))
    assert not list(tmp_path.iterdir())
    assert not media_preview.find_preview(panel.sender, INFO)


async def test_history_voice_before_raw_is_removed(api_client, auth_cookies, panel):
    label = await panel.sender._save_media(b'local audio', 3)
    await media_preview.bind_preview(panel.sender, INFO, label)
    today = date.today().isoformat()
    with closing(sqlite3.connect(panel.store._resolve_db_path('message', today))) as db, db:
        db.execute('CREATE TABLE log (id INTEGER PRIMARY KEY, timestamp, message_id, reference_id, user_id, group_id, content, raw_message, plugin_name, direction)')
        db.executemany(
            "INSERT INTO log VALUES (NULL, ?, '', '', '', 'g', '', ?, '', 'send')",
            [(today, json.dumps(DIRECT)), (today, json.dumps({**DIRECT, 'media': {'file_info': 'unknown'}})), (today, '[recalled]')],
        )
    response = await api_client.post('/api/message/history', json={**TARGET, 'include_raw': False}, cookies=auth_cookies)
    messages = (await response.json())['data']['messages']
    assert [m['content'] for m in messages] == [label, '[媒体]', '']
    assert messages[-1]['recalled']
    assert all(not m['raw_message'] for m in messages)


async def test_plugin_voice_reused_from_panel(api_client, auth_cookies, panel, tmp_path):
    event = SimpleNamespace(
        media_upload_endpoint='/v2/groups/g/files', reply_endpoint='/v2/groups/g/messages',
        needs_msg_id=True, message_id='msg', group_id='g', error=None,
    )
    panel.post.side_effect = [(True, {'file_info': INFO}), (True, {'id': 'voice'}), (True, {'id': 'direct'})]
    voice = b'\x02#!SILK_V3abc'
    await panel.sender.reply_voice(event, voice)
    filename = next(tmp_path.glob('*.silk'))
    assert filename.read_bytes() == voice
    media_preview._previews.clear()
    response = await api_client.post('/api/message/send', json=DIRECT, cookies=auth_cookies)
    assert (await response.json())['success']
    assert panel.post.await_count == 3
    assert panel.log.call_args.args[1]['content'] == '[语音]/api/media/' + filename.name


@pytest.mark.parametrize('patch', [{'media': {}}, {'media': None}, {'media': {'file_info': 3}}, {'media': {'file_info': '  '}}, {'media_file_type': 9}])
async def test_invalid_file_info_does_not_send(api_client, auth_cookies, panel, patch):
    response = await api_client.post('/api/message/send', json={**DIRECT, **patch}, cookies=auth_cookies)
    assert response.status == 400
    panel.post.assert_not_awaited()


async def test_conflict_and_failed_qq_send_do_not_cache(api_client, auth_cookies, panel, tmp_path):
    for field in ('media', 'preview'):
        form = FormData({**TARGET, 'msg_type': 'media', 'media_file_type': '1', 'file_info': INFO})
        form.add_field(field, PNG, filename='sample.png')
        panel.post.return_value = (False, {'message': 'file_info expired'})
        response = await api_client.post('/api/message/send', data=form, cookies=auth_cookies)
        assert not (await response.json())['success']
        assert panel.post.await_count == (0 if field == 'media' else 1)
        panel.log.assert_not_called()
        assert not list(tmp_path.iterdir())
