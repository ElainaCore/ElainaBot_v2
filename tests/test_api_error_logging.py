"""框架接口报错记录、转发去重与敏感字段保护。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from core.base import logger
from core.message.sender import MessageSender
from core.network.access import TokenManager
from core.network.http_compat import HttpResponse
from core.network.websocket import WSClient
from core.server.http_server import HttpServer
from core.server.webhook import WebhookHandler
from core.storage.log import SharedLogService
from modules.image_hosting.beds import bilibili, cnb, cos, qq_channel
from web.tools._bot.api import _record_openapi_error
from web.tools._bot.scan_login import _login_json
from web.tools._updater.shared import report_download_error


@pytest.fixture
def errors(monkeypatch):
    entries = []
    monkeypatch.setattr(logger, '_error_callbacks', [entries.append])
    return entries


def response(status, data):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    return HttpResponse(status, body, {})


def sender_with(*results):
    manager = SimpleNamespace(appid='123', get_token=AsyncMock(return_value='private-token'), refresh_token=AsyncMock())
    sender = MessageSender(manager)
    sender._client = SimpleNamespace(is_closed=False, request=AsyncMock(side_effect=results))
    return sender


async def test_all_methods_record_errors_even_when_caller_discards_them(errors):
    data = {'code': 11253, 'err_code': 42, 'message': '无访问权限', 'trace_id': 'abc'}
    sender = sender_with(*[response(403, data) for _ in range(4)])
    assert await sender.get_group_info('g') is None
    assert await sender.post_json('/v2/test', {'file_data': 'private-file'}) == (False, data)
    assert await sender.ack_interaction(None, interaction_id='i') == (False, data)
    event = SimpleNamespace(recall_endpoint='/channels/c/messages/{message_id}', message_id='m', _reply_plugin_name='插件')
    assert await sender.recall(event) is False
    assert [entry['content'].split()[0] for entry in errors] == ['GET', 'POST', 'PUT', 'DELETE']
    assert '/v2/groups/g/info' in errors[0]['content']
    for entry in errors:
        assert entry['appid'] == '123'
        assert '403' in entry['content']
        assert json.loads(entry['traceback']) == data
    assert json.loads(errors[-1]['context'])['handler'] == '插件'
    assert 'private-' not in str(errors)


async def test_reply_push_and_stream_errors_are_logged_once(errors, monkeypatch):
    monkeypatch.setattr('core.message.sender.cfg', SimpleNamespace(get_bot_setting=lambda appid, key, default: default))
    sender = sender_with(
        response(400, {'err_code': 11293, 'message': '回复失败'}),
        response(400, {'err_code': 40034006, 'message': '被拦截'}),
        response(429, {'message': '限频'}),
    )
    sender._handle_send_failure = AsyncMock(return_value=True)
    event = SimpleNamespace(raw={'content': '原消息'})
    payload = {'content': '回复'}
    result = {'err_code': 11293, 'message': '回复失败'}
    assert await sender._send_with_error_handling('/v2/groups/g/messages', payload, event) == (False, result)
    sender._handle_send_failure.assert_awaited_once_with('/v2/groups/g/messages', result, event)
    assert not (await sender.send_to_user('u', '发送', msg_type=0))[0]
    assert sender._handle_send_failure.await_count == 2
    with pytest.raises(RuntimeError, match='限频'):
        await sender.send_stream_to_user('u', '内容')
    assert [json.loads(row['traceback'])['message'] for row in errors] == ['回复失败', '被拦截', '限频']
    assert '原消息' in errors[0]['content']
    assert json.loads(errors[0]['context']) == payload


@pytest.mark.parametrize(('version', 'auth_error'), [('new', {'err_code': 40011027}), ('old', {'err_code': 11244})])
async def test_token_retry_and_business_errors_do_not_log_success(errors, monkeypatch, version, auth_error):
    monkeypatch.setattr('core.network.api_errors.qq_retry_delay', lambda attempt: 0)
    sender = sender_with(
        response(401, {**auth_error, 'message': '过期'}),
        response(200, {'code': 0, 'id': 'ok'}),
        response(200, {'code': '0', 'err_code': '11253', 'message': '无权限'}),
        response(200, {'success': False, 'error': '失败'}),
        response(204, b''),
        response(200, [{'id': 1}]),
    )
    sender._token_mgr.api_version = version
    assert await sender.get_json('/test') == (True, {'code': 0, 'id': 'ok'})
    sender._token_mgr.refresh_token.assert_awaited_once()
    for _ in range(4):
        await sender.get_json('/test')
    assert len(errors) == 3
    assert '过期' in errors[0]['content']
    assert '无权限' in errors[1]['content']
    assert '失败' in errors[2]['content']


@pytest.mark.parametrize('status, body', [(502, b'bad gateway'), (500, b''), (400, b'["bad"]'), (200, b'invalid JSON')])
async def test_invalid_response_keeps_http_status_and_body(errors, status, body):
    sender = sender_with(response(status, body))
    ok, _ = await sender.get_json('/test?token=private-query')
    assert not ok
    assert len(errors) == 1
    assert f'HTTP {status}' in errors[0]['content']
    assert 'private-query' not in str(errors)
    assert body.decode() in str(json.loads(errors[0]['traceback']))


async def test_failed_network_request_is_logged_without_retry_duplicates(errors, monkeypatch):
    monkeypatch.setattr('core.message._http._NET_RETRY_DELAY', 0)
    sender = sender_with(*[TimeoutError('timeout') for _ in range(3)])
    ok, data = await sender.get_json('/test?token=private-query')
    assert not ok and data['code'] == -1
    assert sender._client.request.await_count == 3
    assert len(errors) == 1
    assert '超时' in errors[0]['content']
    assert 'private-query' not in str(errors)


async def test_early_token_failure_persisted_without_bot_log_service(tmp_path, monkeypatch, errors):
    monkeypatch.setattr(SharedLogService, '_error_registered', False)
    monkeypatch.setattr('core.network.access._MAX_RETRIES', 1)
    shared = SharedLogService(str(tmp_path))
    await shared.start()
    try:
        manager = TokenManager('123', 'private-secret')
        failure = response(403, {'message': '凭据错误', 'access_token': 'private-token', 'clientSecret': 'private-secret'})
        manager._client = SimpleNamespace(is_closed=False, post=AsyncMock(return_value=failure))
        with pytest.raises(RuntimeError) as exc:
            await manager.get_token()
        await shared._flush_all()
        rows = shared.query('error', 'SELECT * FROM log')
        assert len(rows) == len(errors) == 1
        assert rows[0]['appid'] == '123'
        assert '凭据错误' in rows[0]['traceback']
        assert 'private-' not in str(rows)
        assert 'private-' not in str(exc.value)
    finally:
        await shared.shutdown()


async def test_profile_and_gateway_failures(errors):
    manager = TokenManager('123', 'private-secret')
    manager._client = SimpleNamespace(
        is_closed=False,
        post=AsyncMock(return_value=response(200, {'access_token': 'private-token', 'expires_in': 7200})),
        get=AsyncMock(side_effect=[response(502, b'profile offline'), response(403, {'message': 'gateway denied'})]),
    )
    assert await manager.get_bot_profile() == {}
    ws = WSClient('123', manager, AsyncMock(), ack_interaction=AsyncMock())
    with pytest.raises(RuntimeError, match='gateway denied'):
        await ws._get_gateway_url()
    assert len(errors) == 2
    assert 'profile offline' in errors[0]['content']
    assert '/gateway/bot' in errors[1]['content']
    assert 'private-' not in str(errors)


async def test_presigned_upload_keeps_error_body_without_signed_url(errors):
    sender = sender_with(
        response(200, {'images': []}),
        response(200, {'upload_id': '1', 'presigned_url': 'https://upload.test/file?signature=private-signature'}),
    )
    sender._client.put = AsyncMock(return_value=response(403, b'<Error>Access denied</Error>'))
    data, error = await sender.upload_media_image(b'\x89PNG\r\n\x1a\nprivate-image', return_error=True)
    assert data is None and error['code'] == 403
    assert len(errors) == 1
    assert 'Access denied' in errors[0]['traceback']
    assert 'private-' not in str(errors)


async def test_only_post_with_appid_logs_webhook_errors(errors):
    webhook = WebhookHandler({'123': SimpleNamespace(secret='dummy')}, AsyncMock())
    app = HttpServer(SimpleNamespace(_handle_webhook=webhook.handle, _handle_health=AsyncMock()), '').init_app()
    async with TestClient(TestServer(app)) as client:
        for method, url in [('GET', '/'), ('GET', '/?appid=123'), ('HEAD', '/'), ('OPTIONS', '/')]:
            rejected = await client.request(method, url)
            assert rejected.status == 405
            assert rejected.headers['Allow'] == 'POST'
        for url in ('/', '/?appid=', '/?other=123'):
            assert (await client.post(url)).status == 400
        assert (await client.post('/?appid=%20')).status == 404
        assert not errors

        assert (await client.post('/?appid=123', json={})).status == 401
        assert (await client.post('/', headers={'X-Bot-Appid': '123'}, json={})).status == 401
        assert (await client.post('/?appid=999', json={})).status == 404
    assert [entry['appid'] for entry in errors] == ['123', '123', '999']
    assert all(entry['module_name'] == 'Webhook' for entry in errors)


@pytest.mark.parametrize(('exc_type', 'status'), [(web.HTTPBadRequest, 400), (RuntimeError, 500)])
async def test_webhook_exception_logging_requires_appid(errors, exc_type, status):
    async def webhook(request):
        raise exc_type()

    app = HttpServer(SimpleNamespace(_handle_webhook=webhook, _handle_health=AsyncMock()), '').init_app()
    async with TestClient(TestServer(app)) as client:
        assert (await client.post('/')).status == status
        assert not errors
        assert (await client.post('/?appid=321', headers={'X-Bot-Appid': '123'})).status == status
    assert len(errors) == 1
    assert errors[0]['module_name'] == 'Webhook'
    assert errors[0]['appid'] == '123'


async def test_server_errors_and_forwarding(errors):
    async def webhook(request):
        return web.json_response({'error': 'invalid signature'}, status=401)

    async def handler(request):
        if request.path == '/api/forward':
            sender = sender_with(response(403, {'code': 11253, 'message': '拒绝访问'}))
            _, data = await sender.get_json('/upstream')
            return web.json_response({'success': False, 'message': data['message']})
        if request.path == '/api/logs/recent':
            return web.json_response({'error': [{'content': '已有日志'}]})
        if request.path == '/api/missing':
            raise web.HTTPNotFound(text='资源不存在')
        return web.json_response({'success': False, 'message': '参数错误', 'password': 'private-pass'})

    app = HttpServer(SimpleNamespace(_handle_webhook=webhook, _handle_health=handler), '').init_app()
    app.router.add_get('/api/{name:.*}', handler)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post('/?appid=321')).status == 401
        assert (await client.get('/api/missing')).status == 404
        assert (await client.get('/api/test?token=private-query')).status == 200
        assert (await client.get('/api/forward')).status == 200
        assert (await client.get('/api/logs/recent')).status == 200
        assert (await client.post('/api/test')).status == 405
    assert len(errors) == 5
    assert errors[0]['module_name'] == 'Webhook'
    assert errors[0]['appid'] == '321'
    assert '资源不存在' in errors[1]['content']
    assert '参数错误' in errors[2]['content']
    assert '拒绝访问' in errors[3]['content']
    assert 'POST /api/test HTTP 405' in errors[4]['content']
    assert 'private-' not in str(errors)


def test_open_platform_nested_error_is_redacted(errors):
    url = 'https://q.qq.com/test?bot_appid=123&bkn=private-query'
    _record_openapi_error('GET', url, {'retcode': 0}, 200)
    _record_openapi_error('GET', url, {'res': {'ret': 10004, 'msg': '重新登录'}, 'qticket': 'private-ticket'}, 200)
    assert len(errors) == 1
    assert errors[0]['appid'] == '123'
    assert '重新登录' in errors[0]['content']
    assert '重新登录' in errors[0]['traceback']
    assert 'private-' not in str(errors)


async def test_login_polling_and_download_errors(errors):
    url = 'https://q.qq.com/lite/poll?session_id=private-id'
    poll = SimpleNamespace(method='GET', status=200, url=url, read=AsyncMock(return_value=b'{"retcode":0,"data":{"code":1}}'))
    assert (await _login_json(poll))['data']['code'] == 1
    assert not errors
    poll.read.return_value = b'{"retcode":10,"msg":"denied","session_id":"private-id"}'
    assert (await _login_json(poll))['retcode'] == 10
    download = SimpleNamespace(status=429, content=SimpleNamespace(read=AsyncMock(return_value=b'{"message":"rate limited"}')))
    await report_download_error(download, 'https://example.com/archive?key=private-key', '框架更新')
    assert len(errors) == 2
    assert 'denied' in errors[0]['content']
    assert 'rate limited' in errors[1]['content']
    assert 'private-' not in str(errors)


def test_image_hosting_api_errors_do_not_change_fallback_results(errors, monkeypatch):
    failure = httpx.Response(403, json={'code': 123, 'message': '拒绝上传'}, request=httpx.Request('POST', 'https://example.com/asset'))
    monkeypatch.setattr(httpx, 'post', lambda *args, **kwargs: failure)
    assert not qq_channel.Bed({})._upload_sync(b'bytes', 'channel', 'private-token', 'https://example.com', '123')[0]
    assert not bilibili.Bed({})._upload_sync(b'bytes', 'private-csrf', 'private-cookie')[0]
    with pytest.raises(RuntimeError, match='拒绝上传'):
        cnb._raise_for_status(failure, '测试上传')
    bed = cos.Bed({'bucket_name': 'test'})
    bed._client = SimpleNamespace(delete_object=Mock(side_effect=RuntimeError('拒绝删除')))
    assert not bed._delete_sync('file')
    assert len(errors) == 4
    assert all('拒绝上传' in entry['traceback'] for entry in errors[:3])
    assert '拒绝删除' in errors[-1]['traceback']
    assert 'private-' not in str(errors)
