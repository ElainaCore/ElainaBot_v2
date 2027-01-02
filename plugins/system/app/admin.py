"""管理指令：调试消息、重启、更新和黑名单。"""

import asyncio
import datetime
import os
import re
import sys
from pathlib import Path

from core.base.config import cfg
from core.base.logger import PLUGIN, get_logger
from core.base.restart import stop_child_processes
from core.plugin._blacklist import get_blacklist_map, set_blacklist_map
from core.plugin.decorators import handler, on_load

from ._reply import reply
from ._shared import load_json, mask_id, save_json

log = get_logger(PLUGIN, '系统管理')

# ==================== 数据文件 ====================

# 插件运行数据目录
_PLUGIN_DIR = Path(__file__).resolve().parent.parent
_RESTART_STATUS_FILE = _PLUGIN_DIR / 'data' / 'restart_status.json'


# ==================== 私信调试消息 ====================

# 先匹配整段公式，避免把 \textcolor、\neq、\rotatebox 和公式换行 \\ 当作普通文本转义。
_DM_FORMULA_OR_ESCAPE = re.compile(
    r'\$\$.*?\$\$'
    r'|\$(?![\s$])(?:\\[^\n]|[^\\$\n])+(?<!\s)\$(?!\d)'
    r'|\\\(.*?\\\)|\\\[.*?\\\]'
    r'|\\begin\s*\{(?P<env>[A-Za-z]+\*?)\}.*?\\end\s*\{(?P=env)\}'
    r'|\\(?:eq)?ref\s*\{[^{}\n]+\}'
    r'|\\[ntr]|\\\\(?![ntr])',  # 保持原有顺序，先处理换行、制表符和回车，再合并反斜杠。
    re.S,
)
_DM_ESCAPES = {r'\n': '\n', r'\t': '\t', r'\r': '\r', r'\\': '\\'}


@handler(r'^dm(.+)$', name='DM调试', desc='dm+内容 发送调试消息', owner_only=True)
async def send_dm(event, match):
    # 使用原始内容，使用户提及标记可以原样发送
    m = re.match(r'^dm(.+)$', event.raw_content or '', re.S)
    content = (m.group(1) if m else match.group(1)).strip()
    content = _DM_FORMULA_OR_ESCAPE.sub(lambda m: _DM_ESCAPES.get(m[0], m[0]), content)

    # 解析按钮配置，字段依次为文字、数据、类型、回车和样式
    button_pattern = r'按钮\s*\[([^\]]+)\]'
    button_matches = list(re.finditer(button_pattern, content))
    buttons = None

    if button_matches:
        message_content = content[: button_matches[0].start()].strip()
        button_rows = []
        for bm in button_matches:
            button_str = bm.group(1)
            row = []
            for item in re.findall(r'\(([^)]+)\)', button_str):
                parts = [p.strip() for p in item.split(',')]
                if len(parts) >= 2:
                    row.append(
                        {
                            'text': parts[0],
                            'data': parts[1],
                            'type': int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 2,
                            'enter': parts[3].lower() in ('true', '1', 'yes') if len(parts) > 3 else True,
                            'style': int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else 1,
                        }
                    )
            if row:
                button_rows.append(row)
        buttons = button_rows or None
        content = message_content

    if not content:
        await reply(event, '❌ 消息内容不能为空\n💡 使用格式：dm+消息内容')
        return
    await reply(event, content, buttons=buttons)


# ==================== 重启 ====================


async def _save_restart_status(event):
    data = {
        'restart_time': datetime.datetime.now().isoformat(),
        'completed': False,
        'message_id': event.message_id,
        'appid': event.appid,
        'user_id': event.user_id,
        'group_id': event.group_id if event.is_group else 'c2c',
    }
    await asyncio.to_thread(save_json, _RESTART_STATUS_FILE, data)


async def _request_restart(event, message):
    """发出通知后请求优雅重启，缺少应用实例时直接替换当前进程。"""
    from core.application import get_app

    app = get_app()
    await _save_restart_status(event)
    await reply(event, message)
    if app is None:
        stop_child_processes()
        os.execv(sys.executable, [sys.executable, *sys.argv])
    elif not app.request_restart():
        _RESTART_STATUS_FILE.unlink(missing_ok=True)
        await reply(event, '框架未运行或正在关闭，无法自动重启。')


@handler(r'^重启$', name='重启', desc='重启机器人进程', owner_only=True)
async def restart_bot(event, match):
    await _request_restart(event, f'<@{event.user_id}>\n🔄 正在重启...')


# ==================== 框架更新 ====================


def _get_framework_updater():
    from web.tools._updater import handlers as _update_handlers

    if _update_handlers._updater:
        return _update_handlers._updater
    from core.application import get_app
    from web.tools._updater.framework import FrameworkUpdater

    app = get_app()
    base_dir = app._base_dir if app else os.getcwd()
    return FrameworkUpdater(base_dir)


def _slice_changelog(commits, current_version):
    """只保留当前版本之后的提交，不包含当前版本。"""
    cur = (current_version or '')[:8]
    if not cur or cur == 'unknown':
        return commits
    out: list[dict] = []
    for c in commits:
        if (c.get('sha') or '').startswith(cur):
            return out
        out.append(c)
    return commits


def _format_changelog(commits, limit=10):
    lines = []
    for i, c in enumerate(commits[:limit], 1):
        commit = c.get('commit') or {}
        msg = (commit.get('message') or '').split('\n')[0].strip()
        date = ((commit.get('author') or {}).get('date') or '')[:10]
        sha = (c.get('sha') or '')[:8]
        lines.append(f'{i}. [{sha}] {msg}' + (f' ({date})' if date else ''))
    return lines


@handler(r'^框架更新$', name='框架更新', desc='直接更新框架并自动重启，不备份', owner_only=True)
async def update_framework(event, match):
    await _run_framework_update(event, skip_backup=True)


@handler(r'^框架备份更新$', name='框架备份更新', desc='先备份，再更新框架并自动重启', owner_only=True)
async def backup_update_framework(event, match):
    await _run_framework_update(event, skip_backup=False)


async def _run_framework_update(event, *, skip_backup):
    try:
        updater = _get_framework_updater()
    except Exception as e:
        return await reply(event, f'<@{event.user_id}>\n❌ 更新器不可用: {e}')

    if updater.get_progress().get('is_updating'):
        return await reply(event, f'<@{event.user_id}>\n⏳ 已有更新任务在进行中，请稍后再试', retry_notice=True)

    await reply(event, f'<@{event.user_id}>\n🔍 正在检查更新...')
    check = await updater.check_for_updates()
    if check.get('error'):
        return await reply(event, f'<@{event.user_id}>\n❌ 检查更新失败: {check["error"]}')
    if not check.get('has_update'):
        return await reply(event, f'<@{event.user_id}>\n✅ 已是最新版本 ({updater.current_version})')

    try:
        commits = await updater.fetch_changelog()
    except Exception as exc:
        log.warning(f'获取完整更新日志失败: {exc}')
        commits = []
    commits = commits or check.get('changelog') or []
    new_commits = _slice_changelog(commits, updater.current_version)
    total = len(new_commits)
    lines = [
        f'<@{event.user_id}>',
        f'🆕 发现新版本 {check.get("latest_version", "")} (当前 {updater.current_version})',
        '',
        f'📋 本次更新内容 ({total} 条):',
        *_format_changelog(new_commits),
    ]
    if total > 10:
        lines.append('……仅显示最新 10 条')
    mode = '本次更新不备份' if skip_backup else '下载后先备份，备份成功后再更新'
    lines += ['', f'⬇️ 开始下载更新，{mode}。']
    await reply(event, '\n'.join(lines))

    result = await updater.update_to_version(check['latest_version'], skip_backup=skip_backup)
    if not result.get('success'):
        reason = (result.get('message') or '未知错误').removeprefix('更新失败: ')
        return await reply(event, f'<@{event.user_id}>\n❌ 更新失败: {reason}')

    await _request_restart(event, f'<@{event.user_id}>\n✅ {result.get("message", "更新成功")}\n🔄 正在重启...')


# ==================== 重启完成检测 ====================


async def _send_restart_notice(data):
    """等待机器人就绪，再用重启前保存的消息标识发送完成提示。"""
    try:
        import random

        from core.application import get_app

        app = get_app()
        if not app:
            return
        # 插件早于机器人加载，需要等待至少一个机器人实例就绪
        bots = []
        for _ in range(60):
            bots = list(app._bots.values()) if hasattr(app, '_bots') else []
            if bots:
                break
            await asyncio.sleep(1)
        if not bots:
            log.warning('发送重启完成消息失败: 机器人未就绪')
            return

        user_id = data.get('user_id')
        group_id = data.get('group_id')
        msg_id = data.get('message_id')
        if not (user_id and msg_id):
            return

        start_time = datetime.datetime.fromisoformat(data['restart_time'])
        duration_ms = int((datetime.datetime.now() - start_time).total_seconds() * 1000)

        endpoint = f'/v2/groups/{group_id}/messages' if group_id != 'c2c' else f'/v2/users/{user_id}/messages'
        payload = {
            'msg_type': 0,
            'msg_seq': random.randint(10000, 999999),
            'content': f'<@{user_id}>\n✅ 重启完成！\n🕒 耗时: {duration_ms}ms',
            'msg_id': msg_id,
        }
        bot = (app._bots.get(data.get('appid')) if hasattr(app, '_bots') else None) or bots[0]
        await bot.sender.post_json(endpoint, payload)
    except Exception as e:
        log.warning(f'发送重启完成消息失败: {e}')


@on_load
async def _check_restart_status():
    """启动时检查是否有未完成的重启状态"""
    if not _RESTART_STATUS_FILE.is_file():
        return
    try:
        data = await asyncio.to_thread(load_json, _RESTART_STATUS_FILE)
        if data.get('completed', True):
            return

        # 先标记为已处理，避免下次启动重复通知
        data['completed'] = True
        await asyncio.to_thread(save_json, _RESTART_STATUS_FILE, data)

        asyncio.create_task(_send_restart_notice(data))
    except Exception as e:
        log.warning(f'检查重启状态失败: {e}')


# ==================== 用户黑名单 ====================


def _bl_lines(lines, bl_map):
    if not bl_map:
        lines.append('✅ 空')
        return
    for idx, (bid, reason) in enumerate(sorted(bl_map.items()), 1):
        lines.append(f'{idx}. {mask_id(bid)}' + (f'（{reason}）' if reason else ''))


@handler(r'^黑名单帮助$', name='黑名单帮助', desc='查看黑名单管理帮助', owner_only=True)
async def show_blacklist_help(event, match):
    lines = [f'<@{event.user_id}>', '📖 黑名单管理']

    # 用户黑名单
    lines.append('\n━━━ 🚫 用户黑名单 ━━━')
    _bl_lines(lines, get_blacklist_map(event.appid, 'user'))

    # 群黑名单
    lines.append('\n━━━ 🚫 群黑名单 ━━━')
    _bl_lines(lines, get_blacklist_map(event.appid, 'group'))

    await reply(event, '\n'.join(lines))


@handler(r'^黑名单查看$', name='黑名单查看', desc='查看所有黑名单', owner_only=True)
async def view_blacklist(event, match):
    await show_blacklist_help(event, match)


@handler(
    r'^黑名单添加 +([a-zA-Z0-9]{32})(?: +(.+))?$',
    name='黑名单添加',
    desc='添加用户到黑名单，可附带理由',
    owner_only=True,
)
async def add_blacklist(event, match):
    user_id = match.group(1)
    reason = (match.group(2) or '').strip()

    # 检查是否是主人
    try:
        bot_cfg = cfg.get_bot_config(event.appid)
        owner_ids = bot_cfg.get('owner_ids', []) if bot_cfg else []
        if user_id in owner_ids:
            return await reply(event, f'<@{event.user_id}>\n无法将主人添加到黑名单')
    except Exception as e:
        log.debug(f'读取主人配置失败: {e}')

    bl = get_blacklist_map(event.appid, 'user')
    if user_id in bl:
        return await reply(event, f'<@{event.user_id}>\n用户 {user_id} 已在黑名单中')
    bl[user_id] = reason or None
    if not set_blacklist_map(event.appid, 'user', bl):
        return await reply(event, f'<@{event.user_id}>\n写入配置失败，无法操作黑名单')
    await reply(event, f'<@{event.user_id}>\n已添加用户 {user_id} 到黑名单' + (f'，理由：{reason}' if reason else ''))


@handler(
    r'^黑名单删除 *([a-zA-Z0-9]{32})$',
    name='黑名单删除',
    desc='从黑名单移除用户',
    owner_only=True,
)
async def remove_blacklist(event, match):
    user_id = match.group(1)
    bl = get_blacklist_map(event.appid, 'user')
    if user_id not in bl:
        return await reply(event, f'<@{event.user_id}>\n用户 {user_id} 不在黑名单中')
    del bl[user_id]
    if not set_blacklist_map(event.appid, 'user', bl):
        return await reply(event, f'<@{event.user_id}>\n写入配置失败，无法操作黑名单')
    await reply(event, f'<@{event.user_id}>\n已移除用户 {user_id}')


# ==================== 群黑名单 ====================


@handler(
    r'^群黑名单添加 +([a-zA-Z0-9]{32})(?: +(.+))?$',
    name='群黑名单添加',
    desc='添加群到黑名单，可附带理由',
    owner_only=True,
)
async def add_group_blacklist(event, match):
    group_id = match.group(1)
    reason = (match.group(2) or '').strip()
    bl = get_blacklist_map(event.appid, 'group')
    if group_id in bl:
        return await reply(event, f'<@{event.user_id}>\n群组 {group_id} 已在群黑名单中')
    bl[group_id] = reason or None
    if not set_blacklist_map(event.appid, 'group', bl):
        return await reply(event, f'<@{event.user_id}>\n写入配置失败，无法操作黑名单')
    await reply(event, f'<@{event.user_id}>\n已添加群组 {group_id} 到群黑名单' + (f'，理由：{reason}' if reason else ''))


@handler(
    r'^群黑名单删除 *([a-zA-Z0-9]{32})$',
    name='群黑名单删除',
    desc='从群黑名单移除群',
    owner_only=True,
)
async def remove_group_blacklist(event, match):
    group_id = match.group(1)
    bl = get_blacklist_map(event.appid, 'group')
    if group_id not in bl:
        return await reply(event, f'<@{event.user_id}>\n群组 {group_id} 不在群黑名单中')
    del bl[group_id]
    if not set_blacklist_map(event.appid, 'group', bl):
        return await reply(event, f'<@{event.user_id}>\n写入配置失败，无法操作黑名单')
    await reply(event, f'<@{event.user_id}>\n已移除群组 {group_id}')
