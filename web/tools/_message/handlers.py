"""消息管理 — HTTP 请求处理器"""

import asyncio
import contextlib
import json
import logging
import os
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import date as _date
from datetime import datetime, timedelta
from typing import cast
from urllib.parse import quote

from aiohttp import BodyPartReader, web

import web.tools._message.shared as _shared
from core.base.config import cfg
from core.message import bot_openid
from core.message.media_preview import bind_preview, find_preview, media_type, preview_from_media, preview_label
from core.storage.group_profile import GROUP_RECORD_COLUMNS, group_bot_fields, group_profile_fields, may_remove_member
from web.response import error, json_body, ok
from web.tools._bots import iter_bots
from web.tools._message.history import compact_reference, query_group_member_openid, query_page, query_raw, query_reply_id
from web.tools._message.log_utils import (
    _build_display,
    _log_sent_message,
)
from web.tools._message.media import (
    _markdown_image_uploader,
    _send_ark,
    _send_card,
    _send_media_bytes,
    _send_media_url,
    _upload_markdown_image,
    _web_send_media,
)
from web.tools._message.query import (
    _fill_chat_previews_sync,
    query_chats_page,
    query_group_directory,
)
from web.tools._message.shared import (
    _batch_get_nicknames,
    _get_bot,
    _get_nickname,
)

log = logging.getLogger('ElainaBot.web.message')

_chat_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='chat-agg')


def _bot_unavailable(appid):
    message = '所选机器人未运行' if appid != '' else '无可用机器人'
    return web.json_response({'success': False, 'message': message}, status=400)


def _lookup_reference_id(bot, chat_type, chat_id, message_id):
    """根据 message_id 查出 message 表单独记录的 REFIDX。"""
    if not bot or not message_id:
        return ''
    if str(message_id).startswith('REFIDX_'):
        return str(message_id)
    where = "message_id = ? AND reference_id != ''"
    params = (message_id,)
    if chat_type == 'group':
        where += ' AND group_id = ?'
        params += (chat_id,)
    else:
        where += ' AND user_id = ?'
        params += (chat_id,)
    sql = f'SELECT reference_id FROM log WHERE {where} ORDER BY id DESC LIMIT 1'
    today = _date.today()
    for offset in range(3):
        d = (today - timedelta(days=offset)).strftime('%Y-%m-%d')
        rows = bot.log_service.query('message', sql, params, date=d)
        if not rows:
            continue
        ref = rows[0].get('reference_id', '') or ''
        if ref:
            return str(ref)
    return ''


async def handle_get_nickname(request: web.Request):
    body = await request.json()
    uid = body.get('user_id', '')
    if not uid:
        return web.json_response({'success': False, 'message': '缺少用户ID'}, status=400)
    nickname = await asyncio.get_running_loop().run_in_executor(_chat_executor, _get_nickname, uid)
    return web.json_response({'success': True, 'data': {'user_id': uid, 'nickname': nickname}})


async def handle_get_nicknames_batch(request: web.Request):
    body = await request.json()
    uids = body.get('user_ids', [])
    if not uids or not isinstance(uids, list):
        return web.json_response({'success': False, 'message': '缺少用户ID列表'}, status=400)
    uids = list(dict.fromkeys(str(uid) for uid in uids if uid))[:500]
    result = await asyncio.get_running_loop().run_in_executor(_chat_executor, _batch_get_nicknames, uids)
    return web.json_response({'success': True, 'data': {'nicknames': result}})


def _enrich_group_chat(chat, remarks, metadata, full_access_ids):
    gid = str(chat.get('chat_id') or '')
    meta = metadata.get((chat.get('appid', ''), gid), chat)
    remark_value = remarks.get(gid)
    remark = _remark_name(remark_value)
    group_name = str(meta.get('group_name') or '')
    chat.update({
        'nickname': remark or group_name or gid,
        'group_name': group_name,
        'group_member_num': int(meta.get('group_member_num') or 0),
        **group_profile_fields(meta),
        **group_bot_fields(meta),
        'in_group': bool(meta.get('in_group', True)),
        'remark': remark,
        'group_qq': _remark_qq(remark_value),
        'is_full_access': bool(meta.get('is_full_access', gid in full_access_ids)),
        'allow_proactive_msg': bool(meta.get('allow_proactive_msg', chat.get('allow_proactive_msg', False))),
    })
    return chat


def _build_chat_page(chat_type, appid_filter, search, page, page_size):
    remarks = _load_remarks() if chat_type != 'user' else {}
    labels = {gid: _remark_name(value) for gid, value in remarks.items()} if search or chat_type == 'remark' else {}
    query = query_group_directory if chat_type in ('full_access', 'remark') else query_chats_page
    items, total, page, pending = query(chat_type, appid_filter, search, page, page_size, labels)
    items = _fill_chat_previews_sync(items, private=chat_type == 'user')
    if chat_type == 'user':
        names = _batch_get_nicknames([item['chat_id'] for item in items])
        _shared.fill_private_openids(items, 'chat_id')
        for item in items:
            item['nickname'] = names.get(item['chat_id'], f"用户{item['chat_id'][-6:]}")
    else:
        metadata = {}
        by_bot = {}
        for item in items:
            by_bot.setdefault(item['appid'], []).append(item['chat_id'])
        for appid, ids in by_bot.items():
            bot = _get_bot(appid)
            if not bot:
                continue
            placeholders = ','.join('?' for _ in ids)
            try:
                rows = bot.log_service.query_data(
                    f'SELECT {GROUP_RECORD_COLUMNS} FROM groups_users WHERE group_id IN ({placeholders})',
                    tuple(ids),
                )
            except Exception as exc:
                log.debug('查询本页群资料失败 %s: %s', appid, exc)
                continue
            metadata.update(((appid, row['group_id']), row) for row in rows)
        missing = {item['chat_id'] for item in items if (item['appid'], item['chat_id']) not in metadata}
        full_access_ids = set()
        if missing:
            placeholders = ','.join('?' for _ in missing)
            sql = f'SELECT group_id FROM groups_users WHERE in_group=1 AND is_full_access=1 AND group_id IN ({placeholders})'
            for appid, bot in iter_bots(_shared._bot_manager):
                try:
                    full_access_ids.update(row['group_id'] for row in bot.log_service.query_data(sql, tuple(missing)))
                except Exception as exc:
                    log.debug('查询全量群状态失败 %s: %s', appid, exc)
        for item in items:
            _enrich_group_chat(item, remarks, metadata, full_access_ids)
    return items, total, page, pending


async def handle_get_chats(request: web.Request):
    """在索引快照上分页，只补本页的资料和预览。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    chat_type = body.get('type', 'group')
    search = body.get('search', '').lower()
    appid_filter = body.get('appid', '')
    try:
        page = max(int(body.get('page', 1)), 1)
        page_size = min(max(int(body.get('page_size', 50)), 1), 100)
    except (TypeError, ValueError):
        page, page_size = 1, 50

    paged, total, page, indexing = await asyncio.get_running_loop().run_in_executor(
        _chat_executor, _build_chat_page, chat_type, appid_filter, search, page, page_size,
    )

    return web.json_response(
        {
            'success': True,
            'data': {
                'chats': paged,
                'total': total,
                'page': page,
                'page_size': page_size,
                'indexing': indexing,
                'markdown_image_available': _markdown_image_uploader() is not None,
            },
        }
    )


async def handle_get_chat_history(request: web.Request):
    """获取聊天记录"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    chat_type = body.get('chat_type', 'group')
    chat_id = body.get('chat_id', '')
    appid_filter = body.get('appid', '')
    before_date = body.get('before_date', '')
    cursor = body.get('cursor', '')
    include_raw = body.get('include_raw', True) is not False
    try:
        limit = min(max(int(body.get('limit', 60)), 1), 100)
    except (ValueError, TypeError):
        limit = 60

    if not chat_id:
        return web.json_response({'success': True, 'data': {'messages': [], 'has_more': False}})

    loop = asyncio.get_running_loop()

    from functools import partial
    try:
        if 'raw_id' in body:
            raw = await loop.run_in_executor(None, query_raw, chat_type, chat_id, appid_filter, str(body.get('date', '')), int(body['raw_id']))
            return web.json_response({'success': True, 'data': {'raw_message': raw}})
        all_rows, next_cursor, oldest_date, has_more = await loop.run_in_executor(
            None, partial(query_page, chat_type, chat_id, appid_filter, cursor=cursor, before_date=before_date, limit=limit, include_raw=include_raw)
        )
    except (ValueError, TypeError):
        return web.json_response({'success': False, 'message': '无效的消息分页参数'}, status=400)
    # 群设置变更使用操作人的昵称和头像。
    uid_set = {r['user_id'] for r in all_rows if r.get('direction') != 'send' and r.get('user_id')}
    nicks = await loop.run_in_executor(None, _batch_get_nicknames, list(uid_set)) if uid_set else {}

    # 保持游标分页时的归并顺序，包括同一秒内的消息和事件。
    messages: list[dict[str, object]] = []
    for r in all_rows:
        uid = r.get('user_id', '')
        nickname = nicks.get(uid, f'用户{uid[-6:]}' if uid else '未知用户')
        if r['_kind'] == 'lifecycle':
            messages.append({
                'id': f"lc_{r['id']}_{r['_date']}",
                'event_type': r['event_type'],
                'event_id': r.get('event_id', ''),
                'user_id': uid,
                'appid': r['appid'],
                'nickname': nickname,
                'content': r.get('content', ''),
                'timestamp': r['timestamp'],
                'is_self': False,
                'message_id': '', 'reference_id': '', 'bot_qq': '',
                'source': '', 'raw_message': '', 'recalled': False,
            })
            continue
        content = r.get('content', '')
        is_bot = r.get('direction') == 'send'

        if content.startswith('[Bot:'):
            idx = content.find('] ')
            if idx > 0:
                content = content[idx + 2 :]

        plugin_name = r.get('plugin_name', '')
        source = 'web_panel' if plugin_name == 'WebPanel' else ('onebot' if plugin_name == 'onebot_adapter' else '')
        raw = r.get('raw_message', '')
        recalled = raw == '[recalled]' if include_raw else r['recalled']
        messages.append(
            {
                'id': r.get('id', len(messages)),
                'date': r.get('_date', ''),
                'message_id': r.get('message_id', ''),
                'reference_id': r.get('reference_id', ''),
                'user_id': uid,
                'raw_user_id': r.get('raw_user_id'),
                'appid': r.get('appid', ''),
                'bot_qq': r.get('bot_qq', '') if is_bot else '',
                'nickname': (r.get('bot_name', '') or 'Bot') if is_bot else nickname,
                'content': content,
                'nudge': r.get('nudge'),
                'timestamp': r.get('timestamp', ''),
                'is_self': is_bot,
                'source': source,
                'raw_message': raw if include_raw and not recalled else '',
                'raw_available': bool(raw and not recalled) if include_raw else r['raw_available'],
                **({'image_count': r['image_count']} if 'image_count' in r else {}),
                **({'group_files': r['group_files']} if r.get('group_files') and not recalled else {}),
                'reference': compact_reference(raw) if include_raw else r['reference'],
                'recalled': recalled,
            }
        )

    # 取最近一条非 bot 消息的 message_id 用于发送回复 (仅初始加载)
    last_msg_id = ''
    if not before_date and not cursor:
        last_msg_id = await loop.run_in_executor(None, query_reply_id, chat_type, chat_id, appid_filter)

    return web.json_response(
        {
            'success': True,
            'data': {
                'messages': messages,
                'bot_openids': bot_openid.known_ids(appid_filter) if chat_type == 'group' and appid_filter else [],
                'last_msg_id': last_msg_id,
                'oldest_date': oldest_date,
                'has_more': has_more,
                'next_cursor': next_cursor,
            },
        }
    )


async def handle_send_message(request: web.Request):
    """发送消息"""
    if not _shared._bot_manager:
        return web.json_response({'success': False, 'message': '机器人管理器未初始化'}, status=500)

    try:
        # 支持 multipart/form-data 和 JSON
        image_data = media_data = preview_data = None
        image_name = media_name = ''
        if request.content_type and 'multipart' in request.content_type:
            reader = await request.multipart()
            fields = {}
            while True:
                part = cast(BodyPartReader, await reader.next())
                if part is None:
                    break
                name = part.name
                if name == 'image':
                    image_data = bytes(await part.read())
                    image_name = part.filename or 'image.png'
                elif name == 'media':
                    media_data = await part.read()
                    media_name = part.filename or ''
                elif name == 'preview':
                    preview_data = bytes(await part.read())
                else:
                    fields[name] = (await part.read()).decode('utf-8', errors='replace')
        else:
            fields = await json_body(request)
            if fields is None:
                return error('消息参数格式错误')

        chat_type = fields.get('chat_type', '')
        chat_id = fields.get('chat_id', '')
        appid = fields.get('appid', '')
        # 面板表单传 file_info，QQ 原始 JSON 传 msg_type=7 和 media.file_info。
        media = fields.get('media', {})
        if not isinstance(media, dict):
            return error('media 格式错误')
        has_info = 'file_info' in fields or 'file_info' in media
        msg_type = fields.get('msg_type', 'media' if has_info else 'text')
        direct = msg_type in (7, '7') or has_info
        file_info = fields.get('file_info', media.get('file_info'))
        if direct:
            if msg_type not in (7, '7', 'media') or image_data is not None or media_data is not None:
                return error('file_info 只能用于媒体直发，不能同时上传发送文件')
            if 'file_info' in media and file_info != media['file_info']:
                return error('file_info 不一致')
            file_info = file_info.strip() if isinstance(file_info, str) else ''
            if not file_info or len(file_info) > 16384 or not file_info.isprintable() or any(c.isspace() for c in file_info):
                return error('请输入有效的 file_info')
            msg_type = 'media'
        if preview_data is not None and (not direct or not preview_data):
            return error('请为 file_info 关联有效的本地预览文件')
        content = fields.get('caption', fields.get('content', '')) if direct else fields.get('content', '')
        if not isinstance(content, str):
            return error('消息内容格式错误')
        content = content.strip()
        image_marker = fields.get('image_marker')
        msg_id = fields.get('msg_id', '')
        send_mode = fields.get('send_mode', 'default') or 'default'
        custom_id = fields.get('custom_id', '').strip()
        message_reference_id = fields.get('message_reference_id', '').strip()
        quote_message_id = (fields.get('quote_message_id') or fields.get('message_reference_message_id') or '').strip()
        kind = fields.get('media_file_type', fields.get('file_type', media.get('file_type', 0 if direct else 1)))
        media_file_type = media_type(kind)
        if msg_type == 'media' and not media_file_type and (not direct or str(kind) != '0' or preview_data):
            return error('请选择有效的媒体类型')
        ark_template_id = int(fields.get('ark_template_id', '23'))
        card_type = fields.get('card_type', 'tuwen') or 'tuwen'

        if chat_type not in ('group', 'user') or not chat_id:
            return web.json_response({'success': False, 'message': '缺少 chat_type/chat_id'}, status=400)
        if image_data is not None and not image_data:
            return error('图片数据为空')
        if media_data is not None and not media_data:
            return error('媒体文件为空')
        if (image_data and msg_type not in ('text', 'markdown')) or (media_data and msg_type != 'media'):
            return error('附件与消息类型不匹配')
        if image_marker is not None:
            if msg_type != 'markdown' or not image_data:
                return error('图片标记需要对应的 Markdown 图片附件')
            if not image_marker or content.count(image_marker) != 1:
                return error('请在正文中保留一个图片标记')
        if not content and not image_data and not media_data and not direct and msg_type != 'ark':
            return web.json_response({'success': False, 'message': '消息内容为空'}, status=400)

        bot = _get_bot(appid)
        if not bot:
            return _bot_unavailable(appid)

        sender = bot.sender
        bot_appid = getattr(bot, 'appid', '') or appid
        bot_name = getattr(bot, 'name', '') or bot_appid
        bot_qq = getattr(bot, 'robot_qq', '') or ''

        if not message_reference_id and quote_message_id:
            message_reference_id = await bot.log_service._run_io(_lookup_reference_id, bot, chat_type, chat_id, quote_message_id)

        # 发送方式: default=全量群主动/普通群被动, active=主动, passive=被动, custom_msg_id/custom_event_id=手动指定 ID
        event_id = ''
        if send_mode == 'active':
            msg_id = ''
        elif send_mode == 'custom_msg_id':
            msg_id = custom_id
        elif send_mode == 'custom_event_id':
            msg_id = ''
            event_id = custom_id
        elif send_mode != 'passive' and chat_type == 'group' and msg_id and await bot.log_service.db_fetch_value(
            'SELECT 1 FROM groups_users WHERE group_id=? AND in_group=1 AND is_full_access=1 AND allow_proactive_msg=1', (chat_id,)
        ):
            # 按当前机器人和群读取最新开关，避免沿用其他机器人或变更前的授权。
            msg_id = ''

        # 根据消息类型发送
        is_group = chat_type == 'group'
        gid = chat_id if is_group else None
        uid = chat_id if not is_group else None

        if msg_type == 'markdown' and image_data:
            upload = _markdown_image_uploader()
            if upload is None:
                return error('QQ 分片图床不可用，请使用媒体发送图片', data={'markdown_image_available': False})
            image_md = await _upload_markdown_image(upload, sender, image_data, image_name, chat_type, chat_id, fields)
            if not image_md:
                return error('图片分片上传失败，请重试或切换到媒体发送', status=502)
            if image_marker:
                content = content.replace(image_marker, image_md, 1)
            elif content:
                # 兼容未传入图片标记的旧版面板。
                content += f'\n{image_md}'
            else:
                content = image_md

        # 发送 — sender.send_to_* 内部已记录日志, 其余路径需手动记录
        need_log = True
        send_payload = {}
        if direct:
            ok, data, send_payload = await _web_send_media(
                sender,
                file_info=file_info,
                content=content,
                group_id=gid,
                user_id=uid,
                msg_id=msg_id,
                event_id=event_id,
                message_reference_id=message_reference_id,
            )
        elif msg_type == 'media' and media_data:
            # 旧版面板随文件把配文放在 content，只有未上传文件时 content 才是媒体 URL。
            content = fields.get('caption', content).strip()
            ok, data, send_payload = await _send_media_bytes(
                sender,
                media_data,
                file_type=media_file_type,
                file_name=media_name,
                content=content,
                group_id=gid,
                user_id=uid,
                msg_id=msg_id,
                event_id=event_id,
                message_reference_id=message_reference_id,
            )
        elif msg_type == 'media' and content:
            ok, data, send_payload = await _send_media_url(
                sender,
                content,
                file_type=media_file_type,
                group_id=gid,
                user_id=uid,
                msg_id=msg_id,
                event_id=event_id,
                message_reference_id=message_reference_id,
            )
        elif msg_type == 'ark' and content:
            ok, data, send_payload = await _send_ark(
                sender,
                ark_template_id,
                content,
                group_id=gid,
                user_id=uid,
                msg_id=msg_id,
                event_id=event_id,
                message_reference_id=message_reference_id,
            )
        elif msg_type == 'card' and content:
            ok, data, send_payload = await _send_card(
                sender,
                card_type,
                content,
                group_id=gid,
                user_id=uid,
                msg_id=msg_id,
                event_id=event_id,
                message_reference_id=message_reference_id,
            )
        elif msg_type == 'text' and image_data:
            ok, data, send_payload = await _send_media_bytes(
                sender,
                image_data,
                content=content,
                group_id=gid,
                user_id=uid,
                msg_id=msg_id,
                event_id=event_id,
                message_reference_id=message_reference_id,
            )
        else:
            need_log = False
            api_msg_type = 2 if msg_type == 'markdown' else 0
            send_fn = sender.send_to_group if is_group else sender.send_to_user
            ok, data, send_payload = await send_fn(
                chat_id,
                content,
                msg_id=msg_id,
                event_id=event_id,
                msg_type=api_msg_type,
                skip_suffix=True,
                message_reference_id=message_reference_id,
            )

        if ok:
            if need_log:
                media_label = ''
                local_data = image_data or media_data or preview_data
                if local_data:
                    media_label = await sender._save_media(local_data, 1 if image_data else media_file_type)
                elif direct:
                    # 原始凭据和预览文件均不写入可见正文。类型未知时避免误当成图片。
                    preview = await asyncio.to_thread(find_preview, sender, file_info)
                    kind, url = preview or preview_from_media(media)
                    media_label = preview_label(kind or media_file_type, url)
                display = _build_display(
                    msg_type,
                    content,
                    image_data,
                    media_file_type,
                    ark_template_id,
                    media_label,
                    card_type,
                )
                if local_data or msg_type == 'media':
                    await bind_preview(sender, send_payload['media']['file_info'], media_label or display)
                _log_sent_message(bot, chat_type, chat_id, display, bot_appid, bot_name, bot_qq, send_payload, data)
            return web.json_response({'success': True, 'message': '发送成功'})
        err_msg = data.get('message', '发送失败') if isinstance(data, dict) else str(data)
        return web.json_response({'success': False, 'message': err_msg})

    except web.HTTPRequestEntityTooLarge:
        return web.json_response({'success': False, 'message': '消息数据过大，单个附件不能超过 20 MB'}, status=413)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'success': False, 'message': str(e)}, status=500)


async def handle_recall_message(request: web.Request):
    """撤回消息"""
    if not _shared._bot_manager:
        return web.json_response({'success': False, 'message': '机器人管理器未初始化'}, status=500)
    try:
        body = await request.json()
    except Exception:
        body = {}
    chat_type = body.get('chat_type', '')
    chat_id = body.get('chat_id', '')
    appid = body.get('appid', '')
    message_id = body.get('message_id', '')

    if not message_id or not chat_id or chat_type not in ('group', 'user'):
        return web.json_response({'success': False, 'message': '参数缺失'}, status=400)

    bot = _get_bot(appid)
    if not bot:
        return _bot_unavailable(appid)

    endpoint = f'/v2/{"groups" if chat_type == "group" else "users"}/{chat_id}/messages/{quote(message_id, safe="")}'

    try:
        ok, data = await bot.sender.delete(endpoint)
    except Exception as e:
        return web.json_response({'success': False, 'message': str(e)}, status=500)

    if ok:
        # 标记消息为已撤回 (raw_message 设为 [recalled])
        with contextlib.suppress(Exception):
            await bot.log_service._run_io(_mark_recalled, bot, message_id)
        return web.json_response({'success': True})
    err = data.get('message', '撤回失败') if isinstance(data, dict) else str(data)
    return web.json_response({'success': False, 'message': err})


def _mark_recalled(bot, message_id):
    """在数据库中标记消息为已撤回"""
    today = _date.today()
    dates = [(today - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(3)]
    sql = "UPDATE log SET raw_message='[recalled]', group_files=NULL WHERE message_id=?"
    svc = bot.log_service
    for d in dates:
        db_path = svc._resolve_db_path('message', date=d)
        if not os.path.isfile(db_path):
            continue
        try:
            with svc._transaction(db_path, 'message') as conn:
                conn.execute(sql, (message_id,))
        except Exception as e:
            log.debug(f'标记撤回失败 {d}: {e}')


# ==================== 群备注 (带内存缓存) ====================

_remarks_cache: dict | None = None
_remarks_cache_ts: float = 0
_REMARKS_CACHE_TTL = 60


def _remarks_path():
    return os.path.join(_shared._base_dir, 'data', 'group_remarks.json')


def _remark_name(val):
    if isinstance(val, dict):
        return val.get('name', '')
    return str(val) if val else ''


def _remark_qq(val):
    """获取备注中的群号"""
    if isinstance(val, dict):
        return val.get('qq', '')
    return ''


def _load_remarks() -> dict:
    global _remarks_cache, _remarks_cache_ts
    now = time.time()
    if _remarks_cache is not None and now - _remarks_cache_ts < _REMARKS_CACHE_TTL:
        return _remarks_cache
    path = _remarks_path()
    if not os.path.isfile(path):
        _remarks_cache = {}
        _remarks_cache_ts = now
        return _remarks_cache
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        _remarks_cache = data if isinstance(data, dict) else {}
    except Exception:
        _remarks_cache = {}
    _remarks_cache_ts = now
    return _remarks_cache


def _save_remarks(remarks: dict):
    global _remarks_cache, _remarks_cache_ts
    path = _remarks_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(remarks, f, ensure_ascii=False, indent=2)
    _remarks_cache = remarks
    _remarks_cache_ts = time.time()


async def handle_get_remarks(request: web.Request):
    """获取所有群备注 — 返回统一格式 {gid: {name, qq}}"""
    raw = _load_remarks()
    out = {}
    for gid, val in raw.items():
        out[gid] = {'name': _remark_name(val), 'qq': _remark_qq(val)}
    return web.json_response({'success': True, 'data': out})


async def handle_set_remark(request: web.Request):
    """设置群备注 (支持 name + qq)"""
    body = await request.json()
    group_id = body.get('group_id', '')
    remark = body.get('remark', '').strip()
    group_qq = body.get('group_qq', '').strip()
    if not group_id:
        return web.json_response({'success': False, 'message': '缺少 group_id'}, status=400)
    remarks = dict(_load_remarks())
    if remark or group_qq:
        remarks[group_id] = {'name': remark, 'qq': group_qq}
    else:
        remarks.pop(group_id, None)
    _save_remarks(remarks)
    return web.json_response({'success': True, 'message': '备注已保存'})


async def handle_delete_remark(request: web.Request):
    """删除群备注"""
    body = await request.json()
    group_id = body.get('group_id', '')
    if not group_id:
        return web.json_response({'success': False, 'message': '缺少 group_id'}, status=400)
    remarks = dict(_load_remarks())
    remarks.pop(group_id, None)
    _save_remarks(remarks)
    return web.json_response({'success': True, 'message': '备注已删除'})


async def handle_refresh_group_info(request: web.Request):
    """仅手动刷新当前会话时允许复查已退群的群聊。"""
    body = await request.json()
    group_id = str(body.get('group_id') or '').strip()
    appid = body.get('appid', '')
    if not group_id:
        return web.json_response({'success': False, 'message': '缺少 group_id'}, status=400)
    bot = _get_bot(appid)
    if not bot:
        return _bot_unavailable(appid)
    try:
        result = await bot.sender.refresh_group_info(group_id, allow_left=body.get('allow_left') is True)
    except Exception as e:
        log.warning(f'更新群信息失败 {group_id}: {e}')
        return web.json_response({'success': False, 'message': str(e)}, status=502)
    group_info = result.get('group_info')
    bot_state = result.get('bot_state')
    left_group = bool(result.get('left_group'))
    removed = bool(result.get('removed'))
    if removed or left_group or (group_info is None and bot_state is None):
        errors = result.get('errors') or {}
        message = '群信息和机器人状态均获取失败'
        if removed:
            message = '群已不存在，已跳过更新'
        elif left_group:
            message = '机器人当前不在该群，已保留历史资料'
        elif not errors.get('group_info') and errors.get('bot_state'):
            message = '无法确认机器人是否在群内，已保留历史资料'
        return web.json_response(
            {
                'success': False,
                'message': message,
                'removed': removed,
                'left_group': left_group,
                'errors': errors,
            },
            status=409 if removed or left_group else 502,
        )
    return web.json_response({'success': True, 'message': '群信息已更新', 'data': result})


async def handle_get_group_announces(request: web.Request):
    """按需查询群公告，不把公告内容写入本地群资料。"""
    body = await json_body(request)
    if not body or not isinstance(body.get('group_id'), str) or not body['group_id'].strip():
        return error('缺少 group_id')
    appid = body.get('appid', '')
    cursor = body.get('cursor', '')
    if not isinstance(appid, str) or not isinstance(cursor, str):
        return error('appid 和 cursor 必须为字符串')
    bot = _get_bot(appid)
    if not bot:
        return _bot_unavailable(appid)
    page, failure = await bot.sender.get_group_announces(
        body['group_id'].strip(), cursor=cursor, limit=body.get('limit', 10), return_error=True,
    )
    if page is None:
        failure = failure or {}
        code = failure.get('err_code')
        if str(code) == '11253':
            return error('当前机器人未获群公告查询权限（11253）', status=403, code=11253)
        return error(failure.get('message') or '查询群公告失败', status=502, code=code)
    return ok(page)


async def handle_group_info_auto_refresh_status(request: web.Request):
    """读取全量群资料更新的进度。"""
    app = _shared._bot_manager
    service = getattr(app, '_group_info_refresh', None)
    if not service:
        return error('群资料更新服务尚未启动', status=503)
    return ok(service.snapshot())


async def handle_group_info_auto_refresh(request: web.Request):
    """启动、继续、重新开始或暂停单次全量群资料更新。"""
    body = await json_body(request)
    if body is None or not isinstance(body.get('enabled'), bool):
        return error('enabled 必须是布尔值')
    action = body.get('action')
    if action is not None and (not body['enabled'] or action not in ('resume', 'restart')):
        return error('仅启动群信息更新时可指定 action，取值为 resume 或 restart')
    app = _shared._bot_manager
    service = getattr(app, '_group_info_refresh', None)
    if not service:
        return error('群资料更新服务尚未启动', status=503)
    try:
        state = await service.set_enabled(body['enabled'], action)
    except OSError as exc:
        log.warning('保存群资料更新设置或进度失败: %s', exc)
        return error('保存群资料更新进度失败', status=500)
    return ok(state)


# ==================== 群成员权限 ====================


def _get_group_members_sync(group_id, appid='', user_ids=None):
    """读取群成员角色信息 {user_id: {role, is_bot}} (存储细节由框架接口封装)"""
    bot = _get_bot(appid)
    if not bot:
        return {}
    if user_ids is not None:
        if not user_ids:
            return {}
        placeholders = ','.join('?' for _ in user_ids)
        rows = bot.log_service.query_data(
            'SELECT m.user_id,m.member_role,b.user_id IS NOT NULL AS is_bot '
            'FROM group_members m LEFT JOIN bots b ON b.user_id=m.user_id '
            f'WHERE m.group_id=? AND m.user_id IN ({placeholders})',
            (group_id, *user_ids),
        )
        return {row['user_id']: {'role': row.get('member_role') or '', 'is_bot': bool(row.get('is_bot'))} for row in rows}
    try:
        return bot.log_service.group_member_roles_sync(group_id) or {}
    except Exception as e:
        log.debug(f'获取群成员角色失败: {e}')
        return {}


async def handle_get_group_roles(request: web.Request):
    """获取群成员角色、bot 标记及机器人群管理权限。"""
    body = await request.json()
    group_id = body.get('group_id', '')
    appid = body.get('appid', '')
    user_ids = body.get('user_ids')
    if user_ids is not None:
        if not isinstance(user_ids, list):
            return web.json_response({'success': False, 'message': 'user_ids 必须为列表'}, status=400)
        user_ids = list(dict.fromkeys(str(uid) for uid in user_ids if uid))[:500]
    if not group_id:
        return web.json_response({'success': False, 'message': '缺少 group_id'}, status=400)
    loop = asyncio.get_running_loop()
    members = await loop.run_in_executor(None, _get_group_members_sync, group_id, appid, user_ids)
    bot = _get_bot(appid)
    records = await loop.run_in_executor(
        None, bot.log_service.query_data,
        'SELECT in_group,is_admin,admin_permissions,owner_openid,owner_union_openid FROM groups_users WHERE group_id=?',
        (group_id,)
    ) if bot else []
    record = records[0] if records else {}
    bot_is_admin = bool(record.get('in_group') and record.get('is_admin'))
    if record:
        for uid in (record.get('owner_openid'), record.get('owner_union_openid')):
            if uid and (user_ids is None or uid in members):
                members.setdefault(uid, {})['role'] = 'owner'
        for uid in bot_openid.known_ids(bot.appid):
            if uid in members:
                members[uid]['is_bot'] = True
    return web.json_response({
        'success': True,
        'data': members,
        'bot_is_admin': bot_is_admin,
        'bot_can_unmute': bot_is_admin,
        'bot_can_remove': bot_is_admin and may_remove_member(record.get('admin_permissions')),
        'bot_can_blacklist': bot_is_admin,
    })


def _moderation_id(value: object) -> str:
    return value.strip() if isinstance(value, str) else ''


async def handle_set_group_member_mute(request: web.Request):
    return await _moderate_group_member(request, 'mute')


async def handle_unmute_group_member(request: web.Request):
    return await _moderate_group_member(request, 'unmute')


async def handle_remove_group_member(request: web.Request):
    return await _moderate_group_member(request, 'remove')


async def handle_blacklist_group_member(request: web.Request):
    return await _moderate_group_member(request, 'blacklist')


async def handle_get_group_blacklist(request: web.Request):
    return await _group_blacklist(request, unblock=False)


async def handle_unblacklist_group_member(request: web.Request):
    return await _group_blacklist(request, unblock=True)


async def _group_blacklist(request: web.Request, *, unblock: bool):
    """黑名单可能包含已离群的用户。解除时直接使用 QQ 黑名单返回的成员 OpenID。"""
    body = await json_body(request) or {}
    appid = body.get('appid')
    group_id = _moderation_id(body.get('group_id'))
    if not isinstance(appid, str) or not appid.strip() or not group_id:
        return error('缺少 appid/group_id')
    bot = _get_bot(appid)
    if not bot:
        return _bot_unavailable(appid)
    record = await bot.log_service.db_fetch_one('SELECT in_group,is_admin FROM groups_users WHERE group_id=?', (group_id,))
    if not record or not record['in_group']:
        return error('机器人不在该群或群信息未同步', status=409)
    if not record['is_admin']:
        return error('机器人不是该群管理员', status=403)
    if unblock:
        uid = _moderation_id(body.get('user_id'))
        if not uid:
            return error('缺少 user_id')
        success, data = await bot.sender.operate_group_member_blacklist(group_id, 'del', [uid])
        if not success or data.get('fail_openids'):
            reason = data.get('message') if not success else None
            return error(reason or 'QQ 未能解除拉黑', status=502)
        log.info('[%s] 面板群管理: group=%s member=%s 已解除拉黑', bot.appid, group_id, uid)
        return ok({}, message='已解除拉黑')

    cursor = body.get('cursor', '')
    if not isinstance(cursor, str):
        return error('无效的黑名单分页游标')
    page, failure = await bot.sender.get_group_member_blacklist(group_id, cursor=cursor, limit=50, return_error=True)
    if page is None:
        return error((failure or {}).get('message') or '查询群黑名单失败', status=502)
    users = []
    for item in page.get('users') or []:
        if isinstance(item, str):
            item = {'member_openid': item}
        if not isinstance(item, dict):
            continue
        member_id = item.get('member_openid') or item.get('openid') or item.get('user_openid') or item.get('user_id') or item.get('id')
        if member_id:
            users.append({'user_id': str(member_id), 'nickname': item.get('member_nickname') or item.get('username') or item.get('nickname') or ''})
    return ok({'users': users, 'next_cursor': page.get('next_cursor') or ''})


async def _moderate_group_member(request: web.Request, action: str):
    """操作由独立路由指定，防止旧面板把解禁请求当成默认时长的禁言。"""
    body = await json_body(request) or {}
    group_id = _moderation_id(body.get('group_id'))
    user_id = _moderation_id(body.get('user_id'))
    appid = body.get('appid', '')
    if not group_id or not user_id:
        return error('缺少 group_id/user_id')
    if action != 'mute' and (not isinstance(appid, str) or not appid.strip()):
        return error('请选择机器人')

    bot = _get_bot(appid)
    if not bot:
        return _bot_unavailable(appid)

    info = await bot.log_service.group_moderation_info(group_id, user_id)
    if not info or not info[0]:
        return error('机器人不在该群或群信息未同步', status=409)
    _, is_admin, member = info
    if not is_admin:
        return error('机器人不是该群管理员', status=403)
    if not member:
        return error('该成员已不在群内或成员信息未同步', status=409)
    openid = user_id
    identities = [member]
    if cfg.get_bot_setting(bot.appid, 'identity.use_union_id_for_group', False):
        openid = await asyncio.to_thread(query_group_member_openid, bot, group_id, user_id, member.get('last_active'))
    # 成员同步和消息追踪可能分别登记了原始 ID 和统一 ID。
    alias = openid if openid != user_id else member.get('union_openid')
    if not isinstance(alias, str) or alias == user_id:
        alias = None
    if alias:
        other = await bot.log_service.group_moderation_info(group_id, alias)
        if not other or not other[0] or not other[1]:
            return error('机器人群管理权限已变化', status=403)
        if other[2]:
            identities.append(other[2])
    if any(m.get('is_bot') for m in identities) or {user_id, alias}.intersection(bot_openid.known_ids(bot.appid)):
        return error('不能对机器人账号执行该操作')
    if any((m.get('member_role') or m.get('role')) in ('owner', 'admin') for m in identities):
        return error('不能对群主或群管理员执行该操作')

    result: dict[str, str | list[str]] = {}
    if action == 'remove':
        if not all(m['can_remove'] for m in identities):
            return error('请群主为机器人开启移除成员权限', status=403)
        success, data = await bot.sender.batch_remove_group_members(group_id, [openid])
        message = '已移出本群'
    elif action == 'blacklist':
        success, data = await bot.sender.operate_group_member_blacklist(group_id, 'add', [openid])
        message = '已加入本群黑名单'
    else:
        payload = {'op': 'del', 'member_openid': openid}
        message = '已解除禁言'
        if action == 'mute':
            try:
                minutes = int(body.get('minutes', 30))
            except (TypeError, ValueError, OverflowError):
                minutes = 0
            if not 1 <= minutes <= 43200:
                return error('禁言时长必须为 1 至 43200 分钟')
            expire_at = (datetime.now().astimezone() + timedelta(minutes=minutes)).isoformat(timespec='seconds')
            payload.update(op='add', mute_expire_at=expire_at)
            result['mute_expire_at'] = expire_at
            message = f'已禁言 {minutes} 分钟'
        success, data = await bot.sender.set_group_member_mute(group_id, [payload])

    if not success or data.get('fail_openids'):
        reason = data.get('message') if not success else None
        if action == 'remove':
            reason = {
                '40103012': '请群主为机器人开启移除成员权限',
                '40103011': '请在 QQ 机器人管理端开启移除成员权限',
            }.get(str(data.get('code')), reason)
        return error(reason or 'QQ 未能完成该成员操作', status=502, data=data)
    if action == 'remove':
        try:
            if await bot.log_service.group_member_remove(group_id, user_id, alias=alias, adjust_count=True):
                bot.sender._forget_group_record(group_id)
            result['removed_ids'] = [user_id, alias] if alias else [user_id]
        except Exception:
            # QQ 已完成操作，不能让客户端因本地更新失败再次移除成员。
            log.exception('[%s] 成员已移出，更新本地群记录失败: group=%s member=%s', bot.appid, group_id, user_id)
    log.info('[%s] 面板群管理: group=%s member=%s %s', bot.appid, group_id, user_id, message)
    return ok(result, message=message)


def _get_user_groups_sync(user_id, appid):
    manager = _shared._bot_manager
    if not manager:
        return []
    groups = []
    for bot_appid, bot in manager._bots.items():
        if appid and appid != bot_appid:
            continue
        rows = bot.log_service.query_data(
            'SELECT m.group_id AS chat_id, m.member_role, m.last_active, '
            'g.group_name, g.group_member_num, g.in_group '
            'FROM group_members m LEFT JOIN groups_users g ON g.group_id=m.group_id '
            'WHERE m.user_id=? ORDER BY m.last_active DESC, m.group_id',
            (user_id,),
        )
        groups.extend(dict(row, appid=bot_appid) for row in rows)
    return groups


async def handle_get_user_groups(request: web.Request):
    """查询指定机器人已记录的用户群成员关系。"""
    body = await request.json()
    user_id = body.get('user_id')
    appid = body.get('appid', '')
    if not isinstance(user_id, str) or not user_id.strip():
        return web.json_response({'success': False, 'message': '缺少 user_id'}, status=400)
    if not isinstance(appid, str):
        return web.json_response({'success': False, 'message': 'appid 必须为字符串'}, status=400)
    groups = await asyncio.get_running_loop().run_in_executor(None, _get_user_groups_sync, user_id.strip(), appid)
    return web.json_response({'success': True, 'data': {'groups': groups}})


async def handle_get_group_members(request: web.Request):
    """读取指定群的成员 ID 和昵称，用户表中没有昵称时使用群成员资料。"""
    body = await request.json()
    group_id = body.get('group_id')
    appid = body.get('appid', '')
    if not isinstance(group_id, str) or not group_id.strip() or not isinstance(appid, str):
        return web.json_response({'success': False, 'message': '无效的 group_id/appid'}, status=400)
    bot = _get_bot(appid)
    if not bot:
        return _bot_unavailable(appid)
    members = await asyncio.get_running_loop().run_in_executor(
        None, bot.log_service.query_data,
        """
        SELECT m.user_id,
               COALESCE(NULLIF(TRIM(u.name), ''),
                        CASE WHEN json_valid(m.extra) THEN TRIM(json_extract(m.extra, '$.username')) END,
                        '') AS nickname
        FROM group_members m LEFT JOIN users u ON u.user_id=m.user_id
        WHERE m.group_id=? ORDER BY m.user_id
        """,
        (group_id.strip(),),
    )
    return web.json_response({'success': True, 'data': {
        'members': [dict(member, appid=bot.appid) for member in members],
    }})
