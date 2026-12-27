"""回复日志、一次媒体上传的结果和旧群成员存储的回归测试。"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.message import _sender_log, media
from core.message._sender_log import ReplyLogCallback
from core.message.sender import MessageSender


@pytest.fixture
def sender(monkeypatch):
    monkeypatch.setattr(_sender_log, 'cfg', SimpleNamespace(get=lambda key, name, default: default))
    return MessageSender(SimpleNamespace(appid='test'))


def test_reply_log_internal_type_error_is_reported_once(sender, monkeypatch):
    calls = []

    def callback(*args, reference_id=''):
        calls.append(reference_id)
        raise TypeError('callback failure after write')

    report = Mock()
    monkeypatch.setattr(_sender_log.log, 'exception', report)
    sender._web_log_cb = Mock()
    sender._log_sent({}, SimpleNamespace(_reply_log_cb=callback), 'hello', resp_data={'ref_idx': 'ref'})
    assert calls == ['ref']
    report.assert_called_once()
    sender._web_log_cb.assert_called_once()


def test_six_argument_reply_log_callback_is_still_supported(sender):
    calls = []

    def callback(text, user, group, raw, message, context):
        calls.append((text, user, group, message, context))

    event = SimpleNamespace(_reply_log_cb=callback, group_id='g', user_id='u')
    response = {'id': 'message', 'ref_idx': 'reply'}
    sender._log_sent({}, event, 'hello', resp_data=response)
    assert calls == [('hello', 'u', 'g', 'message', response)]


def test_default_callback_does_not_inspect_signatures(sender, monkeypatch):
    service = SimpleNamespace(add_sync=Mock())
    event = SimpleNamespace(_reply_log_cb=ReplyLogCallback('sample', service))
    inspect = Mock()
    monkeypatch.setattr(_sender_log, 'inspect', inspect)
    sender._log_sent({}, event, 'hello', resp_data={'ref_idx': 'ref'})
    inspect.signature.assert_not_called()
    service.add_sync.assert_called_once()
    assert service.add_sync.call_args.args[1]['reference_id'] == 'ref'


async def test_media_failures_belong_to_one_reply_and_recovery_clears_error(sender):
    event = SimpleNamespace(media_upload_endpoint='/files', error=None)
    sender.post_json = AsyncMock(side_effect=[
        (False, {'err_code': 1}),
        (False, {'err_code': 2}),
        (False, {'err_code': 3}),
        (False, {'err_code': 4}),
        (True, {'file_info': 'file'}),
    ])
    sender.download_media = AsyncMock(return_value=b'image')
    sender._send_media_payload = AsyncMock(return_value='sent')
    assert await sender.reply_file(event, 'https://example.test/doc') is None
    sender.download_media.assert_not_awaited()
    assert event.error == {'err_code': 1}
    assert await sender.reply_image(event, 'https://example.test/image') is None
    assert event.error == {'err_code': 2}
    assert await sender.reply_image(event, 'https://example.test/image') == 'sent'
    assert event.error is None
    sender._send_media_payload.assert_awaited_once()


async def test_concurrent_replies_keep_their_own_first_error(sender):
    event = SimpleNamespace(media_upload_endpoint='/files', error=None)
    downloading, resume = asyncio.Event(), asyncio.Event()

    async def download(*args, **kwargs):
        downloading.set()
        await resume.wait()
        return b'image'

    sender.download_media = download
    sender.post_json = AsyncMock(side_effect=[
        (False, {'err_code': 1}),
        (False, {'err_code': 2}),
        (False, {'err_code': 3}),
    ])
    image = asyncio.create_task(sender.reply_image(event, 'https://example.test/image'))
    try:
        await asyncio.wait_for(downloading.wait(), timeout=2)
        assert await sender.reply_video(event, b'video') is None
        assert event.error == {'err_code': 2}
    finally:
        resume.set()
        await image
    assert event.error == {'err_code': 1}


async def test_direct_uploads_replace_previous_failure(sender):
    event = SimpleNamespace(media_upload_endpoint='/files', error={'err_code': 0})
    sender.post_json = AsyncMock(side_effect=[
        (False, {'err_code': 1}), (False, {'err_code': 2}), (True, {'file_info': 'ok'}),
    ])
    assert await sender.upload_media(event, b'image', 1) is None
    assert event.error == {'err_code': 1}
    assert await media.upload_media_via_url(sender, event, 'url', 1) is None
    assert event.error == {'err_code': 2}
    assert await sender.upload_media(event, b'', 1) is None
    assert event.error is None
    assert await media.upload_media_bytes(sender, b'image', 1, '/files', event=event) == 'ok'
    assert event.error is None


async def test_local_file_reply_keeps_filename_and_target(sender, tmp_path):
    source = tmp_path / 'test.txt'
    source.write_bytes(b'document')
    event = SimpleNamespace(error={'err_code': 1})
    sender.post_json = AsyncMock(return_value=(True, {'file_info': 'file'}))
    sender._send_media_payload = AsyncMock(return_value='sent')
    assert await sender.reply_file(event, str(source), target_group_id='g') == 'sent'
    endpoint, payload = sender.post_json.await_args.args
    assert endpoint == '/v2/groups/g/files'
    assert payload['file_name'] == source.name and payload['file_type'] == 4
    assert event.error is None


async def test_legacy_users_view_is_isolated_by_group_and_service(sender):
    legacy = SimpleNamespace(users='["seed"]')
    sender.bind_instance(log_service=legacy)
    await sender._sync_group_members('a', [{'member_openid': 'u1', 'bot': True}])
    await sender._sync_group_members('b', [{'member_openid': 'u2'}])
    assert [u['userid'] for u in json.loads(legacy.users)] == ['u2']
    await sender._sync_group_members('a', [{'member_openid': 'u1', 'bot': False}, {'member_openid': 'u3'}])
    users = json.loads(legacy.users)
    assert [u['userid'] for u in users] == ['seed', 'u1', 'u3']
    assert 'is_bot' not in users[1]
    replacement = SimpleNamespace(users='[]')
    sender.bind_instance(log_service=replacement)
    await sender._sync_group_members('a', [{'member_openid': 'new'}])
    assert [u['userid'] for u in json.loads(replacement.users)] == ['new']


async def test_legacy_database_merges_overlapping_pages_without_losing_members(sender):
    users = {}

    async def fetch(sql, params):
        row = {'users': users.get(params[0], '[]')}
        await asyncio.sleep(0)
        return row

    async def write(sql, params):
        users[params[0]] = params[1]

    sender.bind_instance(log_service=SimpleNamespace(db_fetch_one=fetch, db_execute=write))
    await asyncio.gather(*(sender._sync_group_members('g', [{'member_openid': uid}]) for uid in ('u1', 'u2')))
    assert {u['userid'] for u in json.loads(users['g'])} == {'u1', 'u2'}


async def test_row_adapter_only_writes_changed_members(sender):
    service = SimpleNamespace(
        group_member_rows=AsyncMock(return_value=[
            {'user_id': 'u1', 'last_active': 'today', 'member_role': 'admin', 'extra': '{"custom":1}'},
            {'user_id': 'u2', 'last_active': '', 'member_role': '', 'extra': ''},
        ]),
        group_members_write=AsyncMock(),
        group_bot_mark=AsyncMock(),
    )
    sender.bind_instance(log_service=service)
    await sender._sync_group_members('g', [{'member_openid': 'u1', 'username': 'name', 'bot': True}, {'member_openid': 'u2'}])
    rows = service.group_members_write.await_args.args[0]
    assert len(rows) == 1 and rows[0][:4] == ('g', 'u1', 'today', 'admin')
    assert json.loads(rows[0][4]) == {'custom': 1, 'username': 'name'}
    service.group_bot_mark.assert_awaited_once_with('u1')


async def test_prefer_transactional_merge_over_legacy_storage(sender):
    service = SimpleNamespace(group_members_merge_page=AsyncMock(), group_member_rows=AsyncMock())
    sender.bind_instance(log_service=service)
    await sender._sync_group_members('g', [
        {'member_openid': ' u ', 'username': 'name', 'bot': True},
        {'member_openid': 'u', 'username': '', 'member_role': 'admin'},
        None, {'member_openid': ''},
    ])
    service.group_members_merge_page.assert_awaited_once_with('g', {'u': {'username': 'name', 'member_role': 'admin'}}, {'u'})
    service.group_member_rows.assert_not_awaited()
