"""用户、群组和日活统计，每个机器人独立计算。"""

import asyncio
import json
import sqlite3
import struct
from datetime import datetime, timedelta
from time import perf_counter

from core.base.config import cfg
from core.base.logger import PLUGIN, get_logger
from core.message.event import INTERACTION_CREATE, MESSAGE_TYPES
from core.plugin.decorators import handler
from core.storage.lifecycle_stats import (
    LIFECYCLE_COUNTS_SQL,
    compute_lifecycle_counts,
    lifecycle_counts_from_rows,
)

from ._dau_image import TREND_METRICS, render_dau_image, render_dau_trend
from ._reply import reply
from ._shared import mask_id

log = get_logger(PLUGIN, '系统管理')


def _get_bot(event):
    """获取当前事件对应的机器人实例。"""
    from core.application import get_app

    app = get_app()
    return app.get_bot(event.appid) if app else None


def _get_hosting():
    """获取图床模块实例；未启用时返回空值。"""
    from core.application import get_app

    app = get_app()
    mm = app.module_manager if app else None
    return mm.get('image_hosting') if mm else None


async def _upload_dau_image(bot, image_bytes):
    """依次尝试已启用的图床，全部失败时返回空值。"""
    hosting = _get_hosting()
    if not hosting:
        return None
    return await hosting.upload_any(image_bytes, 'dau_stats.png', token_manager=bot.token_manager)


async def _prepare_dau_image(bot, renderer, *args, **kwargs):
    """日报和趋势图共用渲染、上传和文字回退逻辑。"""
    try:
        image = await asyncio.to_thread(renderer, *args, **kwargs)
        if image:
            url = await _upload_dau_image(bot, image)
            if url:
                return url, *_png_size(image)
    except Exception:
        log.exception('日活统计图片生成或上传失败')
    return None


def _dau_buttons(now):
    yesterday = now - timedelta(days=1)
    return [
        [
            {'text': '昨天', 'data': f'dau{yesterday:%m%d}', 'type': 2, 'enter': True},
            {'text': '今天', 'data': f'dau{now:%m%d}', 'type': 2, 'enter': True},
            {'text': '总体', 'data': 'dau', 'type': 2, 'enter': True},
        ]
    ]


async def _reply_dau(event, now, message='', *, image=None, retry_notice=False):
    """所有视图都按当前日期导航，普通图片不支持键盘，改用命令提示。"""
    buttons = _dau_buttons(now)
    mention = f'<@{event.user_id}>'
    if cfg.get_bot_setting(event.appid, 'message.use_markdown', True):
        if image:
            url, w, h = image
            message = f'![活跃统计 #{w}px #{h}px]({url})'
        return await reply(event, f'{mention}\n{message}', buttons=buttons, retry_notice=retry_notice)
    commands = '  '.join(f'{b["text"]} {b["data"]}' for b in buttons[0])
    if image:
        return await event.reply_image(image[0], f'{mention}\n{commands}')
    return await reply(event, f'{mention}\n{message}\n{commands}', retry_notice=retry_notice)


def _png_size(data):
    """从图片头部读取宽高。"""
    return struct.unpack('>II', data[16:24])


def _count_group_users(rows):
    """按成员行数聚合并按人数降序排列 (回退路径)。"""
    counts = [(row['group_id'], int(row['cnt'] or 0)) for row in (rows or [])]
    counts.sort(key=lambda x: x[1], reverse=True)
    return counts


# 单次聚合完成当前群人数、最大群和排名 (成员在 group_members, 一用户一行)
_GROUP_STATS_SQL = """
    WITH c AS MATERIALIZED (
        SELECT group_id, COUNT(*) AS cnt FROM group_members GROUP BY group_id
    )
    SELECT COALESCE((SELECT cnt FROM c WHERE group_id = ?1), 0) AS cur,
           (SELECT group_id FROM c ORDER BY cnt DESC LIMIT 1) AS top_gid,
           (SELECT MAX(cnt) FROM c) AS top_cnt,
           (SELECT COUNT(*) + 1 FROM c
            WHERE cnt > COALESCE((SELECT cnt FROM c WHERE group_id = ?1), 0)) AS rank
"""

_GROUP_STATS_FALLBACK_SQL = (
    'SELECT group_id, COUNT(*) AS cnt FROM group_members GROUP BY group_id'
)


async def _query_group_stats(ls, cur_gid):
    """查询当前群人数、最大群及排名，数据库不支持时回退到本地统计。"""
    try:
        rows = await ls.db_fetch_all(_GROUP_STATS_SQL, (cur_gid or '',))
        r = rows[0] if rows else {}
        return r.get('cur'), r.get('top_gid'), r.get('top_cnt'), r.get('rank')
    except Exception:
        rows = await ls.db_fetch_all(_GROUP_STATS_FALLBACK_SQL)
        counts = await asyncio.to_thread(_count_group_users, rows)
        cur = next((c for gid, c in counts if gid == cur_gid), 0)
        rank = next((i for i, (gid, _) in enumerate(counts, 1) if gid == cur_gid), None)
        top_gid, top_cnt = counts[0] if counts else (None, None)
        if rank is None:
            rank = len(counts) + 1
        return cur, top_gid, top_cnt, rank


def _fmt_diff(label, val, y_val, emoji):
    if y_val is not None:
        diff = val - y_val
        arrow = f'🔺{diff}' if diff > 0 else f'🔻{abs(diff)}' if diff < 0 else '➖0'
        return f'{emoji} {label}: {val} ({arrow})'
    return f'{emoji} {label}: {val}'


def _stats_from_snapshot(snapshot):
    return {
        'total': snapshot['total_messages'],
        'received': snapshot['received_messages'],
        'sent': snapshot['sent_messages'],
        'users': snapshot['active_users'],
        'groups_': snapshot['active_groups'],
        'peak_hour': snapshot['peak_hour'],
        'peak_hour_count': snapshot['peak_hour_count'],
        'hourly_distribution': snapshot.get('hourly_distribution'),
        'top_groups': snapshot['top_groups'],
        'top_users': snapshot['top_users'],
    }


def _build_dau_message(stats, date, elapsed_ms, y_stats=None, is_today=False):
    """构建日活统计消息。"""
    time_suffix = f' (截至{date:%H:%M})' if is_today else ''
    info = [f'📊 {date:%m-%d} 活跃统计{time_suffix}']

    y_users = y_stats['users'] if y_stats else None
    y_groups = y_stats['groups_'] if y_stats else None
    y_received = y_stats.get('received') if y_stats else None
    y_sent = y_stats.get('sent') if y_stats else None
    y_total = y_stats.get('total') if y_stats else None

    info.append(
        _fmt_diff(
            '活跃用户数',
            stats.get('users', stats.get('active_users', 0)),
            y_users,
            '👤',
        )
    )
    info.append(
        _fmt_diff(
            '活跃群聊数',
            stats.get('groups_', stats.get('active_groups', 0)),
            y_groups,
            '👥',
        )
    )
    info.append(_fmt_diff('消息总量', stats.get('total', stats.get('total_messages', 0)), y_total, '📨'))
    info.append(
        _fmt_diff(
            '上行消息数',
            stats.get('received', stats.get('received_messages', 0)),
            y_received,
            '💬',
        )
    )
    info.append(
        _fmt_diff(
            '下行消息数',
            stats.get('sent', stats.get('sent_messages', 0)),
            y_sent,
            '📤',
        )
    )

    if 'group_join' in stats:
        info.append(f'➕ 加群: {stats.get("group_join", 0)}')
        info.append(f'➖ 退群: {stats.get("group_leave", 0)}')

    peak_hour = stats.get('peak_hour', 0)
    peak_count = stats.get('peak_hour_count', 0)
    if peak_hour or peak_count:
        info.append(f'⏰ 最活跃时段: {peak_hour}点 ({peak_count}条)')

    # 最活跃群组
    top_groups = stats.get('top_groups', [])
    if top_groups:
        info.append('🔝 最活跃群组:')
        for i, g in enumerate(top_groups[:2], 1):
            gid = g.get('group_id', '')
            cnt = g.get('c', g.get('message_count', 0))
            info.append(f'  {i}. {mask_id(gid)} ({cnt}条)')

    # 最活跃用户
    top_users = stats.get('top_users', [])
    if top_users:
        info.append('👑 最活跃用户:')
        for i, u in enumerate(top_users[:2], 1):
            uid = u.get('user_id', '')
            cnt = u.get('c', u.get('message_count', 0))
            info.append(f'  {i}. {mask_id(uid)} ({cnt}条)')

    info.append(f'🕒 查询耗时: {elapsed_ms}ms')
    return '\n'.join(info)


# ==================== 用户统计 ====================


@handler(r'^用户统计$', name='用户统计', desc='查看当前机器人的用户/群统计', owner_only=True)
async def get_stats(event, match):
    bot = _get_bot(event)
    if not bot:
        return await reply(event, f'<@{event.user_id}>\n❌ 无法获取机器人实例')

    started_at = perf_counter()
    ls = bot.log_service

    # 并行查询用户、群组、好友和当前群统计
    users_q = ls.db_fetch_value('SELECT COUNT(*) FROM users', default=0)
    groups_q = ls.db_fetch_value('SELECT COUNT(*) FROM groups_users', default=0)
    members_q = ls.db_fetch_value('SELECT COUNT(*) FROM members', default=0)
    cur_gid = event.group_id if event.is_group else None
    group_stats_q = _query_group_stats(ls, cur_gid)

    user_count, group_count, member_count, (cur, top_gid, top_cnt, rank) = await asyncio.gather(users_q, groups_q, members_q, group_stats_q)

    info = [
        f'<@{event.user_id}>',
        f'📊 [{bot.name}] 统计信息',
    ]

    if cur_gid and cur is not None:
        info.append(f'👥 当前群成员: {cur}')

    info.append(f'👤 好友总数: {member_count}')
    info.append(f'👥 群组总数: {group_count}')
    info.append(f'👥 所有用户数: {user_count}')

    if top_gid is not None:
        info.append(f'🔝 最大群: {mask_id(top_gid)} ({top_cnt}人)')

    if cur_gid and cur is not None and rank is not None:
        info.append(f'📈 当前群排名: 第{rank}名')

    elapsed = round((perf_counter() - started_at) * 1000)
    info.append(f'🕒 查询耗时: {elapsed}ms')
    await reply(event, '\n'.join(info))


# ==================== 日活统计 ====================


@handler(
    r'^dau(?:\s+)?(\d{4})?$',
    name='DAU',
    desc='查看近 30 天日活趋势 (dau) 或指定日期的日报 (dau0503)',
    owner_only=True,
    event_types=MESSAGE_TYPES | {INTERACTION_CREATE},
)
async def handle_dau(event, match):
    now = datetime.now()
    bot = _get_bot(event)
    if not bot:
        return await reply(event, f'<@{event.user_id}>\n❌ 无法获取机器人实例')

    date_str = match.group(1)
    if not date_str:
        return await _handle_dau_trend(event, bot, now)

    month, day = int(date_str[:2]), int(date_str[2:])
    year = now.year - 1 if (month, day) > (now.month, now.day) else now.year
    try:
        target = datetime(year, month, day)
    except ValueError:
        return await _reply_dau(event, now, '❌ 日期格式错误 (MMDD)')
    await _handle_daily_dau(event, bot, target, now)


_LIFECYCLE_FIELDS = ('group_join_count', 'group_leave_count', 'friend_add_count', 'friend_remove_count')


def _trend_counts(logs, key, row, *, is_today):
    """优先用日报归档，分别从消息、群和好友事件中补齐缺失字段。"""
    counts = {field: row.get(field) for field in TREND_METRICS}
    # 旧表迁移时收发列均默认填 0，单向零值则保留。
    if row.get('total_messages') and not (counts['received_messages'] or counts['sent_messages']):
        counts['received_messages'] = counts['sent_messages'] = None

    missing = {field for field, value in counts.items() if value is None}
    messages = missing.difference(_LIFECYCLE_FIELDS)
    detail = _dau_detail(row.get('message_stats_detail'))
    hours = detail.get('hourly_distribution')
    if messages and detail:
        for field in messages:
            counts[field] = detail.get(field)
        messages = {field for field in messages if counts[field] is None}
    if messages:
        try:
            snapshot = logs.message_statistics(key)
        except sqlite3.DatabaseError as exc:
            log.warning(f'日活趋势跳过无法读取的 {key} 消息汇总: {exc}')
        else:
            if not snapshot['pending'] and (is_today or snapshot['total_messages']):
                if hours is None:
                    hours = snapshot.get('hourly_distribution')
                for field in messages:
                    counts[field] = snapshot.get(field)

    changes = missing.intersection(_LIFECYCLE_FIELDS)
    if changes:
        try:
            events = _query_lifecycle_counts(logs, key)
        except sqlite3.DatabaseError as exc:
            log.warning(f'日活趋势跳过无法读取的 {key} 群和好友事件: {exc}')
        else:
            # 有当日记录但没有群或好友变动时计零，整日无记录则保留缺口。
            if any(value is not None for value in counts.values()) or any(events.values()):
                for field in changes:
                    counts[field] = events[field]
    # 分时数据只作图表补充，旧日报缺少该字段时不额外查库。
    if hours is not None and counts['total_messages'] is not None:
        counts['hourly_distribution'] = hours
    return counts


def _query_dau_trend_sync(bot, now):
    """按自然日对齐近 30 天。一次读取归档，只为今日和缺档日期读取消息汇总。"""
    today = now.date()
    dates = [today - timedelta(days=i) for i in range(29, -1, -1)]
    logs = bot.log_service
    # 旧版归档可能没有收发列，按日期只取最近 29 行，再按键读可用字段。
    rows = logs.query('dau', 'SELECT * FROM log WHERE date >= ? AND date < ?', (dates[0].isoformat(), today.isoformat()))
    archived = {r['date']: r for r in rows}
    days = []
    for day in dates:
        key = day.isoformat()
        counts = _trend_counts(logs, key, archived.get(key, {}), is_today=day == today)
        days.append((day, counts))
    return days


async def _handle_dau_trend(event, bot, now):
    started_at = perf_counter()
    days = await asyncio.to_thread(_query_dau_trend_sync, bot, now)
    if all(value is None for _, counts in days for value in counts.values()):
        return await _reply_dau(event, now, '⏳ 暂无可用的日活统计，请稍后再试', retry_notice=True)

    elapsed = round((perf_counter() - started_at) * 1000)
    image = await _prepare_dau_image(bot, render_dau_trend, days, bot.name, now, elapsed)
    if image:
        return await _reply_dau(event, now, image=image)
    lines = [f'📈 近 30 天日活 (截至 {now:%m-%d %H:%M})', '日期  ' + ' / '.join(label for label, _, _ in TREND_METRICS.values())]
    for day, counts in days:
        values = '/'.join(str(counts[k]) if counts[k] is not None else '—' for k in TREND_METRICS)
        lines.append(f'{day:%m-%d}  {values}')
    await _reply_dau(event, now, '\n'.join(lines))


def _query_yesterday_same_period_sync(bot, now):
    """昨日同时段按分钟汇总和首次活跃时间查询，避免扫描整日消息。"""
    yesterday = (now - timedelta(days=1)).strftime('%Y-%m-%d')
    bound = f'{yesterday} {now.hour:02d}:{now.minute:02d}:00'

    snapshot = bot.log_service.message_statistics(yesterday, before=bound)
    if snapshot['pending'] or not snapshot['total_messages']:
        return None
    return _stats_from_snapshot(snapshot)


def _query_lifecycle_counts(logs, date_str):
    """按群或好友去重，抵消当日反向事件。"""
    try:
        return lifecycle_counts_from_rows(logs.query('lifecycle', LIFECYCLE_COUNTS_SQL, date=date_str))
    except Exception:
        rows = logs.query('lifecycle', 'SELECT type, user_id, group_id FROM log ORDER BY id', date=date_str)
        return compute_lifecycle_counts((r.get('type', ''), r.get('user_id', ''), r.get('group_id', '')) for r in rows)


def _query_stats_for_date_sync(bot, date_str):
    """读取指定日期的消息汇总和生命周期事件。"""
    snapshot = bot.log_service.message_statistics(date_str)
    if snapshot['pending']:
        return {'pending': True}
    if not snapshot['total_messages']:
        return None
    stats = _stats_from_snapshot(snapshot)

    counts = _query_lifecycle_counts(bot.log_service, date_str)
    stats['group_join'] = counts['group_join_count']
    stats['group_leave'] = counts['group_leave_count']
    return stats


def _dau_detail(value):
    """兼容已经解码的日报详情和旧记录中的 JSON 字符串。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


async def _handle_daily_dau(event, bot, target, now):
    """今日查实时汇总，昨日未归档时也能查看单日报表。"""
    started_at = perf_counter()
    target_date = target.strftime('%Y-%m-%d')
    is_today = target.date() == now.date()
    is_yesterday = target.date() == (now - timedelta(days=1)).date()
    y_stats = None
    if is_today:
        stats, y_stats = await asyncio.gather(
            asyncio.to_thread(_query_stats_for_date_sync, bot, target_date),
            asyncio.to_thread(_query_yesterday_same_period_sync, bot, now),
        )
    else:
        from core.application import get_app

        app = get_app()
        dau_svc = app.dau_service if app else None
        data = None
        if dau_svc and not (is_yesterday and now.hour < 4):
            data = await dau_svc.load(event.appid, target_date)
        if data:
            stats = _stats_from_archive(data)
        elif is_yesterday:
            stats = await asyncio.to_thread(_query_stats_for_date_sync, bot, target_date)
        elif not dau_svc:
            return await _reply_dau(event, now, '❌ DAU 服务未启动')
        else:
            stats = None

    if not stats:
        label = '今日' if is_today else target.strftime('%m-%d')
        return await _reply_dau(event, now, f'❌ {label} 暂无消息数据')
    if stats.get('pending'):
        return await _reply_dau(event, now, '⏳ 统计数据准备中，请稍后再试', retry_notice=True)

    elapsed = round((perf_counter() - started_at) * 1000)
    date = now if is_today else target
    image = await _prepare_dau_image(
        bot,
        render_dau_image,
        stats,
        '活跃日报',
        sub_title=bot.name,
        date=date,
        as_of=now if is_today else None,
        y_stats=y_stats,
        elapsed_ms=elapsed,
    )
    if image:
        return await _reply_dau(event, now, image=image)
    await _reply_dau(event, now, _build_dau_message(stats, date, elapsed, y_stats=y_stats, is_today=is_today))


def _stats_from_archive(data):
    detail = _dau_detail(data.get('message_stats_detail'))
    users = _dau_detail(data.get('user_stats_detail'))

    return {
        'users': data.get('active_users', 0),
        'groups_': data.get('active_groups', 0),
        'total': data.get('total_messages', 0),
        'received': data.get('received_messages', 0) or 0,
        'sent': data.get('sent_messages', 0) or 0,
        'group_join': data.get('group_join_count', 0) or 0,
        'group_leave': data.get('group_leave_count', 0) or 0,
        'peak_hour': detail.get('peak_hour', 0),
        'peak_hour_count': detail.get('peak_hour_count', 0),
        'hourly_distribution': detail.get('hourly_distribution'),
        'top_groups': detail.get('top_groups', []),
        'top_users': users.get('top_users', detail.get('top_users', [])),
    }
