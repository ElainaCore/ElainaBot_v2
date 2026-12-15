"""消息管理 — 富媒体 / ARK 发送辅助"""

import base64
import json
import logging
import random

from core.message import media
from web.tools._message import shared

log = logging.getLogger('ElainaBot.web.message')


def _markdown_image_uploader():
    """每次查询当前实例，允许面板运行期间卸载或重载图床模块。"""
    manager = getattr(shared._bot_manager, 'module_manager', None)
    hosting = manager.get('image_hosting') if manager else None
    available = getattr(hosting, 'is_qq_file_available', None)
    upload = getattr(hosting, 'upload_qq_file', None)
    return upload if callable(upload) and callable(available) and available() else None


async def _upload_markdown_image(upload, sender, image, filename, chat_type, chat_id, fields):
    """只使用当前机器人和会话的 QQ 分片直链，不回退到其他图床。"""
    # 浏览器预览能提供尺寸，框架精简安装时可能没有 Pillow。
    width, height = fields.get('image_width', ''), fields.get('image_height', '')
    if all(len(n) <= 6 and n.isdecimal() and int(n) > 0 for n in (width, height)):
        size = f'#{int(width)}px #{int(height)}px'
    else:
        info = await sender.get_image_size(image)
        size = info['px'] if info else ''
    try:
        result = await upload(image, file_type=1, file_name=filename, sender=sender, target_type=chat_type, target_id=chat_id)
    except Exception:
        log.exception('消息图片分片上传失败')
        return None
    url = result.get('url') if isinstance(result, dict) and result.get('success') else None
    if not isinstance(url, str) or not url.startswith(('https://', 'http://')):
        return None
    return f'![图片 {size}]({url})' if size else f'![图片]({url})'


# ==================== 辅助: 富媒体 ====================


def _media_endpoints(group_id, user_id):
    """返回 (upload_ep, send_ep)"""
    if group_id:
        return f'/v2/groups/{group_id}/files', f'/v2/groups/{group_id}/messages'
    return f'/v2/users/{user_id}/files', f'/v2/users/{user_id}/messages'


def _apply_reference(payload, message_reference_id=''):
    if message_reference_id:
        payload['message_reference'] = {
            'message_id': str(message_reference_id),
            'ignore_get_message_error': True,
        }


async def _web_send_media(sender, *, file_info, content='', group_id=None, user_id=None, msg_id='', event_id='', message_reference_id=''):
    """file_info 已就绪, 直接发送富媒体消息"""
    _, send_ep = _media_endpoints(group_id, user_id)
    payload = {
        'msg_type': 7,
        'msg_seq': random.randint(10000, 999999),
        'content': content or '',
        'media': {'file_info': file_info},
    }
    if msg_id:
        payload['msg_id'] = msg_id
    if event_id:
        payload['event_id'] = event_id
    _apply_reference(payload, message_reference_id)
    ok, data = await sender.post_json(send_ep, payload)
    return ok, data, payload


async def _send_media_url(sender, url, *, file_type=1, group_id=None, user_id=None, msg_id='', event_id='', message_reference_id=''):
    """通过 URL 上传并发送富媒体"""
    upload_ep, _ = _media_endpoints(group_id, user_id)
    upload_payload = {'srv_send_msg': False, 'file_type': file_type, 'url': url}
    ok, resp = await sender.post_json(upload_ep, upload_payload)
    if not ok:
        return False, resp, upload_payload
    file_info = resp.get('file_info')
    if not file_info:
        return False, {'message': '上传失败: 无 file_info'}, upload_payload
    ok, data, payload = await _web_send_media(
        sender,
        file_info=file_info,
        group_id=group_id,
        user_id=user_id,
        msg_id=msg_id,
        event_id=event_id,
        message_reference_id=message_reference_id,
    )
    return ok, data, payload


async def _send_media_bytes(sender, file_bytes, *, file_type=1, file_name='', content='', group_id=None, user_id=None, msg_id='', event_id='', message_reference_id=''):
    """上传文件 bytes 并发送富媒体"""
    if not file_bytes:
        return False, {'message': '文件数据为空'}, {}
    upload_ep, _ = _media_endpoints(group_id, user_id)
    if file_type == 1 and len(file_bytes) > media.CHUNK_THRESHOLD:
        # 大截图也只取普通媒体的 file_info，不依赖图床模块。
        file_info = await media.upload_media_bytes(sender, bytes(file_bytes), file_type, upload_ep, file_name=file_name)
        if not file_info:
            return False, {'message': '图片分片上传失败'}, {}
    else:
        upload_payload = {
            'srv_send_msg': False,
            'file_type': file_type,
            'file_data': base64.b64encode(file_bytes).decode(),
        }
        if file_name:
            upload_payload['file_name'] = file_name
        ok, resp = await sender.post_json(upload_ep, upload_payload)
        if not ok:
            return False, resp, upload_payload
        file_info = resp.get('file_info')
        if not file_info:
            return False, {'message': '上传失败: 无 file_info'}, upload_payload
    return await _web_send_media(
        sender,
        file_info=file_info,
        content=content,
        group_id=group_id,
        user_id=user_id,
        msg_id=msg_id,
        event_id=event_id,
        message_reference_id=message_reference_id,
    )


# ==================== 辅助: ARK / 卡片 ====================


async def _send_ark(sender, template_id, kv_json_str, *, group_id=None, user_id=None, msg_id='', event_id='', message_reference_id=''):
    """发送 ARK 消息 (template_id=模板 ID, kv_json_str=kv 数据 JSON 数组)"""
    try:
        kv_data = json.loads(kv_json_str)
    except json.JSONDecodeError as e:
        return False, {'message': f'ARK kv JSON 解析失败: {e}'}, {}

    if not isinstance(kv_data, list):
        return False, {'message': 'ARK kv 必须是 JSON 数组'}, {}

    payload = {
        'msg_type': 3,
        'msg_seq': random.randint(10000, 999999),
        'content': '',
        'ark': {'template_id': template_id, 'kv': kv_data},
    }
    if msg_id:
        payload['msg_id'] = msg_id
    if event_id:
        payload['event_id'] = event_id
    _apply_reference(payload, message_reference_id)

    _, send_ep = _media_endpoints(group_id, user_id)
    ok, data = await sender.post_json(send_ep, payload)
    return ok, data, payload


async def _send_card(sender, card_type, content_json_str, *, group_id=None, user_id=None, msg_id='', event_id='', message_reference_id=''):
    """发送卡片消息 (msg_type=8, card_type='tuwen' 等, content_json_str=card.content JSON 对象)"""
    try:
        card_content = json.loads(content_json_str)
    except json.JSONDecodeError as e:
        return False, {'message': f'卡片 content JSON 解析失败: {e}'}, {}

    if not isinstance(card_content, dict):
        return False, {'message': '卡片 content 必须是 JSON 对象'}, {}

    payload = {
        'msg_type': 8,
        'msg_seq': random.randint(10000, 999999),
        'content': '',
        'card': {'type': card_type, 'content': card_content},
    }
    if msg_id:
        payload['msg_id'] = msg_id
    if event_id:
        payload['event_id'] = event_id
    _apply_reference(payload, message_reference_id)

    _, send_ep = _media_endpoints(group_id, user_id)
    ok, data = await sender.post_json(send_ep, payload)
    return ok, data, payload
