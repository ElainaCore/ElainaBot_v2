"""按时间和主键翻页；读取历史不会等待全库会话聚合，也不会跳过同日消息。"""

import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs

import web.tools._message.shared as shared
from core.message.event import C2C_MESSAGE_CREATE, GROUP_STATE_TYPES, GROUP_TYPES, Event
from core.message.group_notice import summarize_group_change
from core.message.keyboard import keyboard_log_labels
from core.message.media_preview import cached_preview, find_preview, media_type, preview_from_label, preview_from_media, preview_label, remember_preview
from core.message.nudge import summarize_nudge
from core.message.parsers.base import MessageUtils

_COLS = 'id,timestamp,message_id,reference_id,user_id,group_id,content,raw_message,plugin_name,direction'
_MEMBER_EVENTS = {'group_member_add': 'member_add', 'group_member_del': 'member_remove'}
CHAT_EVENT_TYPES = (*_MEMBER_EVENTS, *(event.lower() for event in GROUP_STATE_TYPES))
CHAT_EVENT_FILTER = f"type IN ({','.join('?' for _ in CHAT_EVENT_TYPES)})"


def _bots(appid):
    bots = shared._bot_manager._bots if shared._bot_manager else {}
    return [(appid, bots[appid])] if appid in bots else ([] if appid else list(bots.items()))


def _scope(chat_type, chat_id, appid):
    return hashlib.sha256(json.dumps([chat_type, chat_id, appid]).encode()).hexdigest()[:16]


def _encode(row, scope):
    value = [scope, row['timestamp'], row['appid'], row['id'], row['_kind']]
    return base64.urlsafe_b64encode(json.dumps(value, separators=(',', ':')).encode()).decode().rstrip('=')


def _decode(value, scope):
    try:
        if not isinstance(value, str) or len(value) > 1024:
            raise ValueError
        data = json.loads(base64.urlsafe_b64decode(value + '=' * (-len(value) % 4)))
        if len(data) != 5 or data[0] != scope or not isinstance(data[1], str) or not isinstance(data[2], str):
            raise ValueError
        if not isinstance(data[3], int) or data[3] < 0 or data[4] not in ('message', 'lifecycle'):
            raise ValueError
        date.fromisoformat(data[1][:10])
        return data[1:]
    except (ValueError, TypeError, IndexError, KeyError) as exc:
        raise ValueError('无效的历史消息游标') from exc


def _restore_media_content(row, sender=None):
    """在精简历史记录移除原文前，恢复媒体和按钮预览。"""
    raw = row.get('raw_message')
    content = row.get('content') or ''
    outgoing = row.get('direction') == 'send'
    group = row.get('direction') == 'receive' and row.get('group_id') not in (None, '', 'c2c')
    stored = row.pop('group_files', None)
    if group and stored and not raw:
        try:
            files = MessageUtils.group_file_attachments(json.loads(stored) if isinstance(stored, str) else stored)
        except (ValueError, RecursionError):
            return
        if files:
            row['group_files'] = files
            row['content'] = content or '[群文件]'
        return
    if not isinstance(raw, str) or not raw.lstrip().startswith('{'):
        return
    if outgoing:
        body, marker, labels = content.rpartition('\n[keyboard] ')
        # 已分行的记录和旧版完整键盘 JSON 无需再从原文提取标题。
        restore_rows = marker and ' || ' not in labels and not labels.startswith('{') and '"keyboard"' in raw
        if not restore_rows and '"file_info"' not in raw:
            return
    elif row.get('direction') != 'receive' or (content and '"attachments"' not in raw):
        return
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return
    data = payload.get('d', payload) if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return
    if not outgoing:
        attachments = data.get('attachments')
        images = MessageUtils.image_attachment_urls(attachments)
        if images:
            row['content'] = MessageUtils.append_images(content, images)
            row['image_count'] = len(images)
        elif not content:
            row['content'] = MessageUtils.media_attachment_label(attachments)
        if group and (files := MessageUtils.group_file_attachments(attachments)):
            row['group_files'] = files
            row['content'] = row.get('content') or '[群文件]'
        return
    footer = ''
    if marker and data.get('keyboard'):
        # 旧版日志将所有行拼成了一行。只恢复按钮标题，避免把操作数据写入正文。
        if restore_rows:
            labels = keyboard_log_labels(data['keyboard']) or labels
        content = body
        footer = marker + labels
        row['content'] = content + footer
    media = data.get('media')
    if data.get('msg_type') not in (7, '7') or not isinstance(media, dict) or not media.get('file_info'):
        return
    file_info = media['file_info']
    # 旧记录的资源可能在配文前，也可能在最后一行。读取时可复用已有地址。
    existing = preview_from_label(content.rsplit('\n', 1)[-1]) or preview_from_label(content.split('\n', 1)[0])
    if existing:
        appid = getattr(sender, '_appid', '')
        if not cached_preview(appid, file_info):
            remember_preview(appid, file_info, *existing)
        return
    kind, url = find_preview(sender, file_info) or preview_from_media(media)
    kind = kind or media_type(data.get('file_type'))
    if content and not url and not content.startswith('[media]'):
        return
    caption = data.get('content')
    if not isinstance(caption, str) or not caption:
        caption = content.removeprefix('[media]').strip() if content.startswith('[media]') else ''
    label = preview_label(kind, url)
    row['content'] = (f'{caption}\n{label}' if caption else label) + footer


def logged_raw_user_id(row):
    if row.get('direction') != 'receive':
        return None
    if row.get('raw_user_id') is not None:
        return row['raw_user_id'] or None
    return legacy_raw_user_id(row.get('user_id'), row.get('raw_message'), row.get('group_id'))


def legacy_raw_user_id(user_id, raw, group_id=''):
    """旧记录只在日志 ID 确实是作者的 Union ID 时才还原头像 OpenID。"""
    if not user_id or not isinstance(raw, str) or '"union_openid"' not in raw:
        return None
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    data = payload.get('d', payload) if isinstance(payload, dict) else None
    author = data.get('author') if isinstance(data, dict) else None
    if not isinstance(author, dict) or author.get('union_openid') != user_id:
        return None
    # 与消息解析器一致，单聊优先取 user_openid，群聊优先取 member_openid。
    if payload.get('t') == C2C_MESSAGE_CREATE or (not payload.get('t') and group_id in ('', 'c2c', None)):
        openid = author.get('user_openid')
        if isinstance(openid, str) and openid:
            return openid
    openid = author.get('member_openid') or author.get('id')
    return openid if isinstance(openid, str) and openid else None


def logged_nudge(row):
    """兼容只保存了 QQ 原始事件的旧日志。普通文本不能作为戳一戳的判断依据。"""
    raw = row.get('raw_message')
    if row.get('direction') != 'receive' or raw == '[recalled]':
        return None
    try:
        if row.get('nudge'):
            summary = json.loads(row['nudge'])
            if isinstance(summary, dict) and all(isinstance(summary.get(k), str) for k in ('from_name', 'to_name', 'action')):
                return {k: summary[k] for k in ('from_name', 'to_name', 'action')} | {'is_you': summary.get('is_you') is True}
        if not isinstance(raw, str) or '"nudge"' not in raw:
            return None
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return None
        event_type, data = payload.get('t'), payload.get('d')
        if (event_type == C2C_MESSAGE_CREATE or event_type in GROUP_TYPES) and isinstance(data, dict) and data.get('message_type') == 104:
            return summarize_nudge(data.get('nudge'), direct=event_type == C2C_MESSAGE_CREATE)
    except (TypeError, ValueError, RecursionError):
        pass
    return None


def _logged_group_change(row, raw):
    """从当时的事件恢复操作人和变更内容，不依赖当前群设置。"""
    try:
        payload = json.loads(raw) if raw else {}
    except (TypeError, ValueError, RecursionError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    # 按日志类型复用实时事件解析器，也兼容只保存了 d 部分的记录。
    event = Event.from_websocket(row['appid'], {
        't': row['type'].upper(), 'id': payload.get('id') or payload.get('event_id'),
        'd': payload.get('d', payload),
    })
    event.user_id = event.user_id or row.get('user_id')
    return summarize_group_change(event)


def _read(inst, kind, day, sql, params, *, include_raw=True, details=False):
    path = Path(inst.log_service._resolve_db_path(kind, day))
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        if details:
            # 只读历史库不执行迁移，按当天实际存在的列投影。
            fields = {col['name'] for col in conn.execute('PRAGMA table_info(log)')}
            columns, optional = ('id', ('extra',)) if kind == 'lifecycle' else (_COLS, ('nudge', 'raw_user_id', 'group_files'))
            columns += ''.join(f',{col}' for col in optional if col in fields)
            sql = f'SELECT {columns} FROM log WHERE {sql}'
        if kind == 'lifecycle':
            return [dict(entry) for entry in conn.execute(sql, params)]
        rows = []
        for entry in conn.execute(sql, params):
            row = dict(entry)
            if details:
                row['nudge'] = logged_nudge(row)
                row['raw_user_id'] = logged_raw_user_id(row)
            _restore_media_content(row, getattr(inst, 'sender', None))
            if not include_raw:
                raw = row.pop('raw_message', '')
                row['recalled'] = raw == '[recalled]'
                row['raw_available'] = bool(raw) and not row['recalled']
                row['reference'] = compact_reference(raw) if row['raw_available'] else None
            rows.append(row)
        return rows


def query_group_member_openid(bot, group_id, user_id, last_active):
    """统一 ID 模式只采信该机器人在本群收到的消息，兼容旧日志。"""
    try:
        day = date.fromisoformat(last_active).isoformat()
    except (ValueError, TypeError):
        return user_id
    rows = _read(bot, 'message', day,
                 "group_id=? AND user_id=? AND direction='receive' ORDER BY id DESC LIMIT 1",
                 (group_id, user_id), details=True)
    return (rows[0].get('raw_user_id') or user_id) if rows else user_id


def _chat_where(chat_type, chat_id):
    if chat_type == 'group':
        return 'group_id=?', (chat_id,)
    return "user_id=? AND group_id IN ('', 'c2c')", (chat_id,)


def query_page(chat_type, chat_id, appid='', *, cursor='', before_date='', limit=60, max_days=30, include_raw=True):
    scope = _scope(chat_type, chat_id, appid)
    boundary = _decode(cursor, scope) if cursor else None
    today = date.today()
    day = date.fromisoformat(boundary[0][:10]) if boundary else (date.fromisoformat(before_date) - timedelta(days=1) if before_date else today)
    if day > today:
        raise ValueError('历史日期不能晚于今天')
    cutoff = today - timedelta(days=max_days)
    results = []
    instances = _bots(appid)
    while day >= cutoff and len(results) <= limit:
        day_rows = []
        day_str = day.isoformat()
        for bot_id, inst in instances:
            for kind in (('message', 'lifecycle') if chat_type == 'group' else ('message',)):
                where, params = _chat_where(chat_type, chat_id)
                if kind == 'lifecycle':
                    where += f' AND {CHAT_EVENT_FILTER}'
                    params += CHAT_EVENT_TYPES
                if boundary and day_str == boundary[0][:10]:
                    timestamp, last_appid, ident, last_kind = boundary
                    if bot_id == last_appid:
                        op = '<=' if kind < last_kind else '<'
                        where += f' AND (timestamp,id) {op} (?,?)'
                        params += (timestamp, ident)
                    else:
                        where += ' AND timestamp ' + ('<=' if bot_id < last_appid else '<') + ' ?'
                        params += (timestamp,)
                columns = 'id,timestamp' if kind == 'message' else 'id,timestamp,user_id,group_id,type'
                sql = f'SELECT {columns} FROM log WHERE {where} ORDER BY timestamp DESC,id DESC LIMIT ?'
                for row in _read(inst, kind, day_str, sql, params + (limit + 1,)):
                    row.update(appid=bot_id, bot_name=getattr(inst, 'name', bot_id), bot_qq=getattr(inst, 'robot_qq', '') or '', _date=day_str, _kind=kind)
                    day_rows.append(row)
        day_rows.sort(key=lambda r: (r['timestamp'], r['appid'], r['id'], r['_kind']), reverse=True)
        results.extend(day_rows[:limit + 1])
        day -= timedelta(days=1)
        boundary = None
    has_more = len(results) > limit
    rows = results[:limit]
    next_cursor = _encode(rows[-1], scope) if rows and has_more else ''
    oldest = rows[-1]['_date'] if rows else (day + timedelta(days=1)).isoformat()
    # 归并完主键后才取正文；紧凑视图逐行提取引用，避免整页原文同时驻留。
    by_source = {}
    for row in rows:
        if row.get('type') in _MEMBER_EVENTS:
            row['event_type'] = _MEMBER_EVENTS[row['type']]
        else:
            by_source.setdefault((row['appid'], row['_date'], row['_kind']), {})[row['id']] = row
    bots = dict(instances)
    for (bot_id, day_str, kind), selected in by_source.items():
        where, params = _chat_where(chat_type, chat_id)
        placeholders = ','.join('?' for _ in selected)
        condition = f'{where} AND id IN ({placeholders})'
        for detail in _read(bots[bot_id], kind, day_str, condition, (*params, *selected), include_raw=include_raw, details=True):
            row = selected[detail['id']]
            row.update(_logged_group_change(row, detail.get('extra')) if kind == 'lifecycle' else detail)
    # 日期库可能恰在两次查询之间被保留策略回收。
    page = [row for row in reversed(rows) if 'event_type' in row or 'content' in row]
    if chat_type == 'user':
        shared.fill_private_openids(page, 'user_id')
    return page, next_cursor, oldest, has_more


def query_raw(chat_type, chat_id, appid, day, ident):
    date.fromisoformat(day)
    where, params = _chat_where(chat_type, chat_id)
    for _, inst in _bots(appid):
        rows = _read(inst, 'message', day, f'SELECT raw_message FROM log WHERE {where} AND id=? LIMIT 1', params + (ident,))
        if rows:
            raw = rows[0]['raw_message'] or ''
            return '' if raw == '[recalled]' else raw
    return ''


def query_reply_id(chat_type, chat_id, appid):
    where, params = _chat_where(chat_type, chat_id)
    latest = []
    for bot_id, inst in _bots(appid):
        rows = _read(inst, 'message', date.today().isoformat(), f"SELECT timestamp,id,message_id FROM log WHERE {where} AND direction!='send' AND message_id!='' ORDER BY id DESC LIMIT 1", params)
        latest.extend((r['timestamp'], bot_id, r['id'], r['message_id']) for r in rows)
    return max(latest)[-1] if latest else ''


def compact_reference(raw):
    if not raw or not isinstance(raw, str) or not raw.lstrip().startswith('{'):
        return None
    try:
        payload = json.loads(raw)
        data = payload.get('d') or payload
        scene = data.get('message_scene') or {}
        ext = scene.get('ext') or []
        reference = ''
        for item in ext if isinstance(ext, list) else [ext]:
            if not isinstance(item, str):
                continue
            values = parse_qs(item.split('?', 1)[-1])
            for key in ('ref_msg_idx', 'ref_msg_id', 'reference_id', 'message_reference_id'):
                if values.get(key):
                    reference = values[key][0]
                    break
            if reference:
                break
        elements = data.get('msg_elements') or []
        element = next((e for e in elements if isinstance(e, dict) and e.get('msg_idx') == reference), None)
        element = element or (elements[0] if elements and isinstance(elements[0], dict) else {})
        if reference or element:
            author = element.get('author') or {}
            return {'id': reference or element.get('msg_idx', ''), 'author': author.get('member_nickname') or author.get('username') or author.get('id') or ('Bot' if author.get('bot') else '引用消息'), 'text': ' '.join(str(element.get('content') or '').split())}
        ref = (payload.get('message_reference') or {}).get('message_id') or payload.get('message_reference_id') or payload.get('reference_message_id')
        return {'id': str(ref), 'author': '', 'text': ''} if ref else None
    except (ValueError, TypeError, AttributeError):
        return None
