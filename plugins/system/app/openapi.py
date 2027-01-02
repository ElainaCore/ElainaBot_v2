"""开放平台授权登录、通知、机器人列表和数据查询。"""

import asyncio
import contextlib
from pathlib import Path

from core.base.logger import PLUGIN, get_logger
from core.message.event import INTERACTION_CREATE, MESSAGE_TYPES
from core.plugin.decorators import handler, on_load, on_unload
from web.tools._bot.scan_login import QQScanLogin
from web.tools._openapi import handler as openapi_store

from ._reply import blockquote, code_block, reply, use_markdown

log = get_logger(PLUGIN, '开放平台')

# ==================== 数据管理 ====================

_BASE_DIR = Path(__file__).resolve().parents[3]
_login_tasks: dict[str, tuple[float, asyncio.Task | None]] = {}
_last_login_time: dict[str, float] = {}

_api = None


def _get_api():
    global _api
    if _api is None:
        try:
            from web.tools._bot.api import get_bot_api

            _api = get_bot_api()
        except ImportError:
            _api = None
    return _api


def _get_ud(user_id):
    """获取用户登录数据，不存在时返回空值。"""
    return openapi_store._get_user_data(user_id)


def _nav_buttons():
    """通用导航按钮行"""
    return [
        [
            {'text': '通知', 'data': 'bot通知', 'type': 1, 'style': 1},
            {'text': '数据', 'data': 'bot数据4', 'type': 2, 'style': 1},
            {'text': '列表', 'data': 'bot列表', 'type': 1, 'style': 1},
        ]
    ]


def _login_button():
    return [[{'text': '登录', 'data': '管理登录', 'type': 1, 'style': 1}]]


async def _reply_login_required(event, message):
    if not use_markdown(event.appid):
        message += '，请发送「管理登录」。'
    await reply(event, message, mention_sep=' ', buttons=_login_button())


@on_load
def _init():
    openapi_store.ensure_legacy_data(str(_BASE_DIR))
    log.info('开放平台查询插件已加载')


@on_unload
async def _shutdown():
    """取消尚未结束的授权登录轮询任务。"""
    tasks = [task for _started_at, task in _login_tasks.values() if task and not task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _login_tasks.clear()
    _last_login_time.clear()


# ==================== 管理登录 ====================


@handler(r'^管理登录$', name='管理登录', desc='在手机 QQ 中授权登录开放平台', event_types=MESSAGE_TYPES | {INTERACTION_CREATE})
async def login(event, match):
    api = _get_api()
    if not api:
        await reply(event, 'bot_api 模块未加载，无法登录')
        return

    private_hint = '请私聊机器人发送「管理登录」，获取专用授权链接。'
    if not event.is_direct and not use_markdown(event.appid):
        await reply(event, private_hint)
        return

    user_id = event.user_id
    loop = asyncio.get_running_loop()
    now = loop.time()
    for uid, timestamp in tuple(_last_login_time.items()):
        if now - timestamp >= 20:
            _last_login_time.pop(uid, None)

    # 防止短时间内重复创建授权会话和轮询任务
    if user_id in _last_login_time:
        return
    active_login = _login_tasks.get(user_id)
    if active_login and (active_login[1] is None or not active_login[1].done()):
        await reply(event, '登录请求正在处理中，请稍后重试。', retry_notice=True)
        return

    _login_tasks[user_id] = (now, None)
    task = None
    try:
        session = QQScanLogin(mobile=True)
        result = await session.start()
        url = result.get('login_url')
        if result['status'] == 'failed' or not url:
            await reply(event, result.get('error') or '获取手机 QQ 授权链接失败，请稍后重试', retry_notice=True)
            return

        notice = blockquote(event.appid, '当你选择登录，代表你已经同意将数据托管给伊蕾娜Bot。')
        content = f'请在手机 QQ 中打开授权链接，选择开发者主体并确认。\n\n{notice}'

        if use_markdown(event.appid):
            login_btn = {'text': '在手机 QQ 中授权', 'data': url, 'type': 0, 'style': 4}
            if not event.is_direct:
                login_btn['list'] = [user_id]
            await reply(event, content, buttons=[[login_btn]])
        elif not event.is_direct:
            # 请求授权链接期间可能关闭了 Markdown，群聊仍不能直接展示链接。
            await reply(event, private_hint)
            return
        else:
            display_url = url
            if '://' in url:
                protocol, rest = url.split('://', 1)
                domain, separator, path = rest.partition('/')
                if '.' in domain:
                    segments = domain.split('.')
                    segments[-1] = segments[-1].upper()
                    domain = '.'.join(segments)
                display_url = f'{protocol}://{domain}{separator}{path}'
            await reply(event, f'{content}\n\n登录链接: {display_url}')

        # 处理器返回后事件发送器会被清空，因此提前保留发送器引用
        task = asyncio.create_task(_poll_login(event, event.sender, user_id, session))
        _login_tasks[user_id] = (now, task)
    finally:
        if task is None:
            _login_tasks.pop(user_id, None)


async def _poll_login(event, sender, user_id, session):
    api = _get_api()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + session.TTL
    message = '授权链接已失效，请重新发送「管理登录」。'
    retry_notice = False
    try:
        while loop.time() < deadline:
            await asyncio.sleep(3)
            result = await session.poll()
            status = result['status']
            if status in ('waiting', 'scanned'):
                continue
            if status == 'rejected':
                message = '已取消手机 QQ 授权。'
                break
            if status != 'logged_in':
                message = result.get('error') or message
                break

            creds = result['creds']
            uin = creds['uin']
            developer_id = creds['developer_id_lite']
            ticket = creds.get('qticket')
            if not ticket:
                message = 'QQ 已确认授权，但未返回系统插件查询所需的票据，请重新授权。'
                break
            apps_result = await api.get_bot_list(uin=uin, quid=developer_id, ticket=ticket)
            if apps_result.get('code') != 0:
                message = 'QQ 已确认授权，但无法读取机器人列表，请重新授权。'
                break

            apps = (apps_result.get('data') or {}).get('apps') or []
            app_ids = [str(app['app_id']) for app in apps if app.get('app_id')]
            previous = str((_get_ud(user_id) or {}).get('appId') or '')
            app_id = previous if previous in app_ids else next(iter(app_ids), '')
            login_data = {'type': 'ok', 'uin': uin, 'developerId': developer_id, 'ticket': ticket, 'appId': app_id}
            if not openapi_store.save_legacy_user(user_id, login_data):
                message = '保存授权凭证失败，请稍后重试。'
                retry_notice = True
                break

            content = f'[{uin}]登录成功'
            if app_id:
                content += f'\n\nAppID：{app_id}\n发送「切换appid 目标ID」可切换机器人。'
            else:
                content += '\n\n该主体下暂无机器人。'
            try:
                await reply(event, content, sender=sender, buttons=_nav_buttons())
            except Exception as exc:
                log.warning(f'登录成功回复失败: {exc}')

            _last_login_time[user_id] = loop.time()
            return

        with contextlib.suppress(Exception):
            await reply(event, message, sender=sender, mention_sep='', retry_notice=retry_notice)
    finally:
        _login_tasks.pop(user_id, None)


# ==================== 机器人通知 ====================


@handler(r'^bot通知$', name='bot通知', desc='查看开放平台私信通知', event_types=MESSAGE_TYPES | {INTERACTION_CREATE})
async def get_message(event, match):
    # 部分频道按钮也带有 author.id，通用解析器在缺少群 ID 时会推断 is_direct。
    private = event.is_direct and bool(event.user_id)
    if event.event_type == INTERACTION_CREATE:
        data = event.interaction_data
        private = (
            private and data.get('chat_type') in (None, 2) and data.get('scene') in (None, 'c2c')
            and (data.get('chat_type') == 2 or data.get('scene') == 'c2c' or bool(data.get('user_openid')))
            and not (event.guild_id or event.channel_id or event.group_id)
        )
    if not private:
        await reply(event, '请私聊机器人发送「bot通知」查看你的开放平台私信。', mention_sep=None)
        return
    api = _get_api()
    if not api:
        return
    ud = _get_ud(event.user_id)
    if not ud:
        await _reply_login_required(event, '未查询到你的登录信息')
        return

    res = await api.get_private_messages(uin=ud.get('uin'), quid=ud.get('developerId'), ticket=ud.get('ticket'))

    if res.get('code') != 0:
        await _reply_login_required(event, '登录状态失效')
        return

    header = f'Uin:{ud.get("uin")}\nAppid:{ud.get("appId")}'
    msglist = []
    messages = res.get('messages', [])
    for j, message in enumerate(messages[:8]):
        if j > 0:
            msglist.append('——————')
        message_content = message.get('content', '').split('\n\n')[0].strip()
        message_time = message.get('send_time', '')
        msglist.append(message_content)
        msglist.append(message_time)
    body = code_block(event.appid, '\n'.join(msglist), 'python')
    await reply(event, f'{header}\n\n{body}', buttons=_nav_buttons())


# ==================== 机器人列表 ====================


@handler(r'^bot列表$', name='bot列表', desc='查看已绑定的机器人列表', event_types=MESSAGE_TYPES | {INTERACTION_CREATE})
async def get_botlist(event, match):
    api = _get_api()
    if not api:
        return
    ud = _get_ud(event.user_id)
    if not ud:
        await _reply_login_required(event, '未查询到你的登录信息')
        return

    res = await api.get_bot_list(uin=ud.get('uin'), quid=ud.get('developerId'), ticket=ud.get('ticket'))

    if res.get('code') != 0:
        await _reply_login_required(event, '登录状态失效')
        return

    use_md = use_markdown(event.appid)
    msglist = [f'Uin:{ud.get("uin")}']
    apps = res.get('data', {}).get('apps', [])
    for j, app in enumerate(apps):
        if j > 0:
            msglist.append('')
        app_name = app.get('app_name', '')
        app_id = app.get('app_id', '')
        app_desc = app.get('app_desc', '')
        if use_md:
            msglist.append(f'<qqbot-cmd-input text="切换appid+{app_id}" show="{app_id}/{app_name}" />')
        else:
            msglist.append(f'{app_id}/{app_name}')
        if app_desc:
            msglist.append(blockquote(event.appid, f'介绍：{app_desc}'))
    if apps and not use_md:
        msglist.append('\n发送「切换appid 目标ID」可切换机器人。')
    await reply(event, '\n'.join(msglist), buttons=_nav_buttons())


# ==================== 机器人数据 ====================


@handler(r'^bot数据(\d+|max)$', name='bot数据', desc='查看bot消息/群/好友数据统计')
async def get_botdata(event, match):
    api = _get_api()
    if not api:
        return
    ud = _get_ud(event.user_id)
    if not ud:
        await _reply_login_required(event, '未查询到你的登录信息')
        return

    days = match.group(1)
    cred = dict(
        uin=ud.get('uin'),
        quid=ud.get('developerId'),
        ticket=ud.get('ticket'),
        appid=ud.get('appId'),
    )

    data1, data2, data3 = await asyncio.gather(*(api.get_bot_data(**cred, data_type=data_type) for data_type in (1, 2, 3)))

    if any(x.get('retcode', -1) != 0 for x in [data1, data2, data3]):
        await _reply_login_required(event, '登录状态失效')
        return

    msg_data = data1.get('data', {}).get('msg_data', [])
    group_data = data2.get('data', {}).get('group_data', [])
    friend_data = data3.get('data', {}).get('friend_data', [])

    def fmt(data_list, index):
        item = data_list[index] if index < len(data_list) else {}
        return {
            '报告日期': item.get('报告日期', '0'),
            '上行消息量': item.get('上行消息量', '0'),
            '上行消息人数': item.get('上行消息人数', '0'),
            '下行消息量': item.get('下行消息量', '0'),
            '总消息量': item.get('总消息量', '0'),
            '现有群组': item.get('现有群组', '0'),
            '已使用群组': item.get('已使用群组', '0'),
            '新增群组': item.get('新增群组', '0'),
            '移除群组': item.get('移除群组', '0'),
            '现有好友数': item.get('现有好友数', '0'),
            '已使用好友数': item.get('已使用好友数', '0'),
            '新增好友数': item.get('新增好友数', '0'),
            '移除好友数': item.get('移除好友数', '0'),
        }

    def day_str(index):
        prefix = '' if index == 0 else '————————\n'
        m = fmt(msg_data, index)
        g = fmt(group_data, index)
        f = fmt(friend_data, index)
        return (
            f'{prefix}【日期：{m["报告日期"]}】\n'
            f'消息统计:\n上行：{m["上行消息量"]}  人数：{m["上行消息人数"]}\n'
            f'总量：{m["总消息量"]}  下行：{m["下行消息量"]}\n'
            f'群组统计：\n新增：{g["新增群组"]}  减少：{g["移除群组"]}\n'
            f'已有：{g["现有群组"]}  使用：{g["已使用群组"]}\n'
            f'好友统计：\n新增：{f["新增好友数"]}  减少：{f["移除好友数"]}\n'
            f'已有：{f["现有好友数"]}  使用：{f["已使用好友数"]}'
        )

    max_days = min(len(msg_data), len(group_data), len(friend_data))
    actual_days = max_days if days == 'max' else min(int(days), max_days)

    total_up = sum(int(fmt(msg_data, i)['上行消息人数']) for i in range(len(msg_data)))
    avg_dau = f'{total_up / 30:.2f}' if msg_data else '0'

    header = f'Uid：{ud.get("uin")}\nappid：{ud.get("appId")}\n30天平均DAU: {avg_dau}'
    body = code_block(event.appid, '\n'.join(day_str(i) for i in range(actual_days)), 'python')
    await reply(event, f'{header}\n\n{body}', buttons=_nav_buttons())


# ==================== 切换应用标识 ====================


@handler(r'^切换appid\s*(.+)$', name='切换appid', desc='切换当前操作的机器人AppID')
async def switch_appid(event, match):
    api = _get_api()
    if not api:
        return
    ud = _get_ud(event.user_id)
    if not ud:
        await _reply_login_required(event, '未查询到你的登录信息')
        return

    new_appid = match.group(1).strip()
    if not new_appid:
        await reply(event, '请提供有效的AppID')
        return

    current_appid = ud.get('appId')
    if current_appid == new_appid:
        await reply(event, f'当前已经是使用AppID: {current_appid}')
        return

    # 验证应用标识是否属于当前账号
    res = await api.get_bot_list(uin=ud.get('uin'), quid=ud.get('developerId'), ticket=ud.get('ticket'))

    if res.get('code') != 0:
        await _reply_login_required(event, '登录状态失效')
        return

    apps = res.get('data', {}).get('apps', [])
    app_name = ''
    valid = False
    for app in apps:
        if app.get('app_id') == new_appid:
            valid = True
            app_name = app.get('app_name', '未命名机器人')
            break

    if not valid:
        lines = [f'{i}. {a.get("app_name", "未命名")}: {a.get("app_id")}' for i, a in enumerate(apps, 1)]
        await reply(event, '提供的AppID无效，请从以下可用AppID中选择：\n\n' + code_block(event.appid, '\n'.join(lines), 'python'))
        return

    if _get_ud(event.user_id) is not ud:
        await reply(event, '登录信息已更新，请重新切换 AppID。')
        return
    old_appid = ud.get('appId')
    if not openapi_store.save_legacy_user(event.user_id, {**ud, 'appId': new_appid}):
        await reply(event, '保存 AppID 失败，请稍后重试。', retry_notice=True)
        return

    details = f'原AppID: {old_appid}\n新AppID: {new_appid}\n机器人: {app_name}'
    await reply(event, 'AppID已切换成功\n\n' + code_block(event.appid, details, 'python'), buttons=_nav_buttons())
