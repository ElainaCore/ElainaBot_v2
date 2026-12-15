"""消息管理 — 日志记录辅助"""

import json
import logging

import web.ws as _ws
from core.message.response import extract_message_id, extract_reference_id

log = logging.getLogger('ElainaBot.web.message')


def _build_display(msg_type, content, image_data, media_file_type, ark_template_id, media_label='', card_type='tuwen'):
    """构建日志显示内容"""
    if media_label and (image_data or msg_type == 'media'):
        return f'{content}\n{media_label}' if content else media_label
    if msg_type == 'media':
        type_names = {1: '图片', 2: '视频', 3: '语音', 4: '文件'}
        return f'[{type_names.get(media_file_type, "?")}] {content}'
    if msg_type == 'ark':
        return f'[ARK:{ark_template_id}] {content[:200]}'
    if msg_type == 'card':
        return f'[卡片:{card_type}] {content[:200]}'
    if msg_type == 'markdown':
        return f'[Markdown] {content[:200]}'
    return content[:200]


def _log_sent_message(bot, chat_type, chat_id, display, bot_appid, bot_name, bot_qq='', payload=None, resp_data=None):
    """成功发送 → 写消息数据库 + 推送到面板"""
    group_id = chat_id if chat_type == 'group' else ''
    user_id = chat_id if chat_type != 'group' else ''
    raw = json.dumps(payload, ensure_ascii=False, default=str) if payload else display
    message_id = extract_message_id(resp_data)
    reference_id = extract_reference_id(resp_data)

    # 写 message.db
    try:
        log_service = getattr(bot, 'log_service', None)
        if log_service:
            log_service.add_sync(
                'message',
                {
                    'message_id': message_id,
                    'reference_id': reference_id,
                    'user_id': user_id,
                    'group_id': group_id,
                    'content': display,
                    'plugin_name': 'WebPanel',
                    'raw_message': raw,
                    'direction': 'send',
                    'context': resp_data if resp_data is not None else '',
                },
            )
    except Exception as e:
        log.debug(f'写消息日志失败: {e}')

    # 推送到面板实时日志
    try:
        _ws.push_log(
            'message',
            {
                'appid': bot_appid,
                'bot_name': bot_name,
                'bot_qq': bot_qq,
                'user_id': user_id,
                'group_id': group_id,
                'content': display,
                'message_id': message_id,
                'reference_id': reference_id,
                'raw_message': raw,
                'is_bot': True,
                'direction': 'send',
                'source': 'web_panel',
                'plugin_name': 'WebPanel',
            },
        )
    except Exception as e:
        log.debug(f'面板日志推送失败: {e}')
