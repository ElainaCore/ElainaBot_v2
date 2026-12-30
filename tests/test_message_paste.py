"""消息记录粘贴图片，走真实表单解析和 QQ 分片图床，模拟 QQ HTTP 请求。"""

from base64 import b64decode
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import FormData

from modules.image_hosting.beds.qq_file import Bed
from modules.image_hosting.main import ImageHosting
from web.tools._message import handlers, shared

PNG = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


@pytest.fixture
def panel(api_client, monkeypatch):
    sender = SimpleNamespace(
        send_to_group=AsyncMock(return_value=(True, {}, {})),
        send_to_user=AsyncMock(return_value=(True, {}, {})),
        get_image_size=AsyncMock(return_value={'px': '#1px #1px'}),
        _save_media=AsyncMock(return_value='[图片]/api/media/test.png'),
        _client=SimpleNamespace(put=AsyncMock(return_value=SimpleNamespace(status_code=200))),
        post_json=AsyncMock(),
    )
    bed = Bed({'enabled': True, 'target_type': 'group', 'target_id': 'wrong'})
    modules = {'image_hosting': ImageHosting({}, None, {'qq_file': bed})}
    bots = {'other': SimpleNamespace(sender=None), 'bot': SimpleNamespace(sender=sender, appid='bot')}
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots=bots, module_manager=modules))
    monkeypatch.setattr(handlers, '_build_chat_page', lambda *args: ([], 0, 1, False))
    log = Mock()
    monkeypatch.setattr(handlers, '_log_sent_message', log)
    return SimpleNamespace(sender=sender, modules=modules, bed=bed, log=log)


def form(mode='markdown', chat_type='group', **fields):
    body = FormData({'appid': 'bot', 'chat_id': 'target', 'chat_type': chat_type, 'msg_type': mode, **fields})
    body.add_field('image' if mode == 'markdown' else 'media', PNG, filename='paste.png', content_type='image/png')
    return body


@pytest.mark.parametrize(('chat_type', 'content'), [('user', ''), ('group', '**说明**')])
async def test_markdown_upload_uses_current_chat(api_client, auth_cookies, panel, chat_type, content):
    sender = panel.sender
    parts = [{'index': i, 'presigned_url': f'https://example.org/{i}'} for i in (1, 2)]
    sender.post_json.side_effect = [
        (True, {'upload_id': 'id', 'block_size': 40, 'parts': parts}),
        (True, {}),
        (True, {}),
        (True, {'raw_url': 'https://example.org/img?key=1'}),
    ]
    data = form(
        chat_type=chat_type, content=content, image_width='1', image_height='1', send_mode='custom_event_id', custom_id='event', message_reference_id='ref'
    )
    response = await api_client.post('/api/message/send', data=data, cookies=auth_cookies)
    assert (await response.json())['success']
    scope = f'/v2/{chat_type}s/target'
    calls = sender.post_json.await_args_list
    assert [c.args[0] for c in calls] == [scope + '/' + op for op in ('upload_prepare', 'upload_part_finish', 'upload_part_finish', 'files')]
    assert calls[0].args[1]['file_type'] == 1
    assert calls[0].args[1]['file_name'] == 'paste.png'
    assert [c.kwargs['content'] for c in sender._client.put.await_args_list] == [PNG[:40], PNG[40:]]
    image = '![图片 #1px #1px](https://example.org/img?key=1&response-content-type=image%2Fjpeg)'
    send = sender.send_to_user if chat_type == 'user' else sender.send_to_group
    send.assert_awaited_once_with(
        'target', f'{content}\n{image}' if content else image, msg_id='', event_id='event', message_reference_id='ref', msg_type=2, skip_suffix=True
    )
    sender.get_image_size.assert_not_awaited()
    panel.log.assert_not_called()


@pytest.mark.parametrize(
    ('before', 'after'),
    [('', ''), ('', '后文'), ('前文', ''), ('🙂 前文', '后文'), ('【图片1】\n**说明**\n', '\n结束')],
)
async def test_markdown_image_stays_at_marker(api_client, auth_cookies, panel, before, after):
    upload = AsyncMock(return_value={'success': True, 'url': 'https://example.org/image'})
    panel.modules['image_hosting'] = SimpleNamespace(is_qq_file_available=lambda: True, upload_qq_file=upload)
    data = form(content=f'{before}【图片2】{after}', image_marker='【图片2】')
    response = await api_client.post('/api/message/send', data=data, cookies=auth_cookies)
    assert (await response.json())['success']
    upload.assert_awaited_once()
    panel.sender.send_to_group.assert_awaited_once()
    assert panel.sender.send_to_group.await_args.args[1] == f'{before}![图片 #1px #1px](https://example.org/image){after}'


@pytest.mark.parametrize(('content', 'marker'), [('文字', ''), ('已剪切', '【图片1】'), ('【图片1】重复【图片1】', '【图片1】')])
async def test_invalid_marker_blocks_upload_and_send(api_client, auth_cookies, panel, content, marker):
    data = form(content=content, image_marker=marker)
    response = await api_client.post('/api/message/send', data=data, cookies=auth_cookies)
    assert response.status == 400
    assert '图片标记' in (await response.json())['message']
    panel.sender.post_json.assert_not_awaited()
    panel.sender.send_to_group.assert_not_awaited()


async def test_marker_requires_attachment_but_matching_text_is_allowed(api_client, auth_cookies, panel):
    data = {'appid': 'bot', 'chat_type': 'group', 'chat_id': 'target', 'msg_type': 'markdown', 'content': '示例【图片1】'}
    response = await api_client.post('/api/message/send', json={**data, 'image_marker': '【图片1】'}, cookies=auth_cookies)
    assert response.status == 400
    panel.sender.send_to_group.assert_not_awaited()
    response = await api_client.post('/api/message/send', json=data, cookies=auth_cookies)
    assert (await response.json())['success']
    assert panel.sender.send_to_group.await_args.args[1] == data['content']


@pytest.mark.parametrize('disabled', [False, True])
async def test_missing_hosting_only_blocks_markdown_attachment(api_client, auth_cookies, panel, disabled):
    async def available():
        resp = await api_client.post('/api/message/chats', json={}, cookies=auth_cookies)
        return (await resp.json())['data']['markdown_image_available']

    assert await available()
    if disabled:
        panel.bed._cfg['enabled'] = False
    else:
        panel.modules.clear()
    assert not await available()
    response = await api_client.post('/api/message/send', data=form(content='不能只发文字'), cookies=auth_cookies)
    assert response.status == 400
    assert (await response.json())['data']['markdown_image_available'] is False
    panel.sender.send_to_group.assert_not_awaited()
    panel.sender.post_json.assert_not_awaited()
    text = {'chat_type': 'group', 'chat_id': 'target', 'appid': 'bot', 'msg_type': 'markdown', 'content': '**文本**'}
    response = await api_client.post('/api/message/send', json=text, cookies=auth_cookies)
    assert (await response.json())['success']
    panel.sender.send_to_group.assert_awaited_once()

    panel.sender.post_json.side_effect = [(True, {'file_info': 'uploaded'}), (True, {'id': 'sent'})]
    data = form('media', media_file_type='1', caption='说明', send_mode='passive', msg_id='reply')
    response = await api_client.post('/api/message/send', data=data, cookies=auth_cookies)
    assert (await response.json())['success']
    upload, send = panel.sender.post_json.await_args_list
    assert upload.args[0] == '/v2/groups/target/files'
    assert b64decode(upload.args[1]['file_data']) == PNG
    assert upload.args[1]['file_type'] == 1
    assert send.args[0] == '/v2/groups/target/messages'
    assert send.args[1]['media'] == {'file_info': 'uploaded'}
    assert send.args[1]['msg_type'] == 7
    assert send.args[1]['msg_id'] == 'reply'
    assert send.args[1]['content'] == '说明'
    assert panel.log.call_args.args[3] == '说明\n[图片]/api/media/test.png'


@pytest.mark.parametrize('result', [(False, 'failed'), {'success': True, 'url': ''}, RuntimeError('failed')])
async def test_failed_upload_sends_nothing(api_client, auth_cookies, panel, result):
    panel.modules['image_hosting'] = SimpleNamespace(is_qq_file_available=lambda: True, upload_qq_file=AsyncMock(side_effect=[result]))
    response = await api_client.post('/api/message/send', data=form(content='草稿'), cookies=auth_cookies)
    assert response.status == 502
    assert not (await response.json())['success']
    panel.sender.get_image_size.assert_awaited_once_with(PNG)
    panel.sender.send_to_group.assert_not_awaited()
    panel.sender.post_json.assert_not_awaited()


@pytest.mark.parametrize('kind', [1, 2, 3, 4])
async def test_large_media_without_hosting(api_client, auth_cookies, panel, monkeypatch, kind):
    panel.modules.clear()
    monkeypatch.setattr('core.message.media.CHUNK_THRESHOLD', 40)
    parts = [{'index': i, 'presigned_url': f'https://example.org/{i}'} for i in (1, 2)]
    panel.sender.post_json.side_effect = [
        (True, {'upload_id': 'id', 'block_size': 40, 'parts': parts}),
        (True, {}),
        (True, {}),
        (True, {'file_info': 'large-image'}),
        (True, {'id': 'sent'}),
    ]
    data = form('media', 'user', media_file_type=str(kind))
    response = await api_client.post('/api/message/send', data=data, cookies=auth_cookies)
    assert (await response.json())['success']
    assert panel.sender.post_json.await_args_list[0].args[1]['file_type'] == kind
    assert [c.kwargs['content'] for c in panel.sender._client.put.await_args_list] == [PNG[:40], PNG[40:]]
    endpoint, payload = panel.sender.post_json.await_args.args
    assert endpoint == '/v2/users/target/messages'
    assert payload['media'] == {'file_info': 'large-image'}
    assert payload['msg_type'] == 7
    assert payload['content'] == ''
    panel.sender._save_media.assert_awaited_once_with(PNG, kind)
    if kind == 1:
        assert panel.log.call_args.args[3] == '[图片]/api/media/test.png'


@pytest.mark.parametrize('extra', [0, 1])
async def test_attachment_size_limit(api_client, auth_cookies, panel, monkeypatch, extra):
    # Match the production HTTP server. Form fields and boundaries do not count towards the file limit.
    limit = 20 * 1024 * 1024
    monkeypatch.setattr(api_client.server.app, '_client_max_size', limit)
    upload = AsyncMock(return_value='file-token')
    monkeypatch.setattr('core.message.media.upload_media_bytes', upload)
    panel.sender.post_json.return_value = (True, {'id': 'sent'})
    data = FormData({'appid': 'bot', 'chat_id': 'target', 'chat_type': 'group', 'msg_type': 'media', 'media_file_type': '4', 'content': '附件说明'})
    data.add_field('media', bytes(limit + extra), filename='document.bin', content_type='application/octet-stream')
    response = await api_client.post('/api/message/send', data=data, cookies=auth_cookies)
    result = await response.json()
    if extra:
        assert response.status == 413 and not result['success'] and '20 MB' in result['message']
        upload.assert_not_awaited()
        panel.sender.post_json.assert_not_awaited()
    else:
        assert response.status == 200 and result['success']
        assert len(upload.await_args.args[1]) == limit
        assert upload.await_args.kwargs['file_name'] == 'document.bin'
        assert panel.sender.post_json.await_args.args[1]['content'] == '附件说明'


async def test_text_image_still_uses_media(api_client, auth_cookies, panel):
    panel.modules.clear()
    panel.sender.post_json.side_effect = [(True, {'file_info': 'picture'}), (True, {'id': 'sent'})]
    data = FormData({'appid': 'bot', 'chat_id': 'target', 'chat_type': 'user', 'msg_type': 'text', 'content': '文字'})
    data.add_field('image', PNG, filename='picture.png', content_type='image/png')
    response = await api_client.post('/api/message/send', data=data, cookies=auth_cookies)
    assert (await response.json())['success']
    endpoint, payload = panel.sender.post_json.await_args.args
    assert endpoint == '/v2/users/target/messages'
    assert payload['media'] == {'file_info': 'picture'}
    assert payload['content'] == '文字'
    assert payload['msg_type'] == 7
