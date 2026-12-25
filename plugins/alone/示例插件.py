"""功能示例；发送和管理测试仅主人可用，邀请查询、全量签到及事件演示对所有用户开放。"""

import asyncio
import json
from copy import deepcopy
from datetime import datetime, timedelta
from itertools import islice
from pathlib import Path

from aiohttp import web

from core.message.response import extract_message_id, extract_reference_id
from core.plugin.decorators import handler, on_unload
from core.plugin.web_pages import register_page, register_route, unregister_page


def mask_id(value: object, visible: int = 3, mask: str = '****') -> str:
    """隐藏标识符中间部分，并保留两端指定数量的字符。"""
    text = str(value or '')
    if visible <= 0:
        return mask if text else ''
    return text if len(text) <= visible * 2 else f'{text[:visible]}{mask}{text[-visible:]}'

_PLUGIN_DIR = Path(__file__).resolve().parent
IMG = 'https://i0.hdslb.com/bfs/openplatform/559162218f455ea859c783dceeda65cb1c724f4c.png'
# 固定模板 ID；使用其他机器人时，直接在这里替换为该机器人自己的模板。
# 单次订阅模板还需在该机器人的 subscribe.once_template_ids 列表中填写带引号的 ID。
SUBSCRIBE_TEMPLATE_ID = '102134274_1749040268'
MARKDOWN_TEMPLATE_ID = '102134274_1749040268'  # 消息展示模板，需包含 text 参数

# ==================== 媒体发送 ====================


@handler(r'^图片$', name='图片', desc='发送网络图片', owner_only=True)
async def send_image(event, match):
    await event.reply_image(IMG, 'reply_image 方法发送')


@handler(r'^本地图片$', name='本地图片', desc='发送本地图片', owner_only=True)
async def send_local_image(event, match):
    try:
        image = await asyncio.to_thread((_PLUGIN_DIR / '1.png').read_bytes)
    except OSError:
        return await event.reply('❌ 请先在示例插件目录放置可读取的 1.png')
    await event.reply_image(image, '📸 本地图片')


@handler(r'^语音$', name='语音', desc='发送语音', owner_only=True)
async def send_voice(event, match):
    await event.reply_voice('https://act-upload.mihoyo.com/sr-wiki/2025/06/03/160045374/420e9ac5c0c9d2b2c44b91f453b65061_2267222992827173477.wav')


@handler(r'^视频$', name='视频', desc='发送视频', owner_only=True)
async def send_video(event, match):
    await event.reply_video('https://i.elaina.vin/1.mp4')


@handler(r'^文件$', name='文件', desc='发送文件', owner_only=True)
async def send_file(event, match):
    if not (_PLUGIN_DIR / '1.txt').is_file():
        return await event.reply('❌ 请先在示例插件目录放置 1.txt')
    await event.reply_file(str(_PLUGIN_DIR / '1.txt'), '📄 文件示例', file_name='test.txt')


# ==================== 消息类型 ====================


# from core.plugin.decorators import on_nudge
#
# @on_nudge(name='戳一戳示例', desc='在单聊或群聊中戳机器人时回复', fallback=True)
# async def reply_to_nudge(event):
#     # 默认只接收戳当前机器人的事件。其他非兜底戳一戳处理器命中时会跳过此示例。
#     sender = event.nudge_from
#     name = sender.get('member_nickname') or sender.get('username')
#     await event.reply(f'{name}，我在呢！' if name else '我在呢！', msg_type=0)


@handler(r'^强制md$', name='强制markdown', desc='msg_type=2 强制 markdown', owner_only=True)
async def force_markdown(event, match):
    await event.reply('# Markdown 标题\n**加粗** / [链接](https://i.elaina.vin/)', msg_type=2)


@handler(r'^强制文本$', name='强制纯文本', desc='msg_type=0 强制纯文本', owner_only=True)
async def force_text(event, match):
    await event.reply('**这段不会加粗**, markdown 语法原样显示', msg_type=0)


@handler(r'^无后缀$', name='跳过markdown后缀', desc='skip_suffix=True 跳过全局后缀', owner_only=True)
async def skip_suffix_demo(event, match):
    await event.reply('这条消息不带全局后缀', skip_suffix=True)


# ==================== 私聊自动建议与流式消息 ====================


@handler(r'^自动建议$', name='自动建议', desc='点击建议直接发送对应指令', owner_only=True, direct_only=True, event_types=['C2C_MESSAGE_CREATE'])
async def suggest_prompt_demo(event, match):
    await event.reply('请选择要体验的消息类型', msg_type=0, suggest_prompt=['强制文本', '强制md', '流式消息'])


async def _stream_demo_chunks():
    """模拟语言模型持续产生文本增量。"""
    for text in ('正在', '生成', '流式', '消息', '...\n\n', '生成完成。'):
        await asyncio.sleep(0.4)
        yield text


@handler(
    r'^(Markdown)?流式消息$',
    name='流式消息',
    desc='演示纯文本与 Markdown 流式回复',
    owner_only=True,
    direct_only=True,
    event_types=['C2C_MESSAGE_CREATE'],
)
async def stream_reply_demo(event, match):
    await event.reply_stream(
        _stream_demo_chunks(),
        content_type='markdown' if match.group(1) else 'text',
        suggest_prompt=['流式消息', 'Markdown流式消息'],
    )


@handler(
    r'^主动流式\s+(\S+)$',
    name='主动流式消息',
    desc='向指定用户 OpenID 发送流式消息',
    owner_only=True,
)
async def proactive_stream_demo(event, match):
    await event.send_stream_to_user(
        match.group(1),
        _stream_demo_chunks(),
        content_type='text',
    )


# ==================== 撤回 ====================


@handler(r'^撤回测试$', name='撤回测试', desc='手动撤回与自动撤回', owner_only=True)
async def test_recall(event, match):
    await event.reply('⏰ 5秒后自动撤回', auto_delete_time=5)
    data = await event.reply('⏰ 3秒后手动撤回...')
    message_id = extract_message_id(data)
    if not message_id:
        return await event.reply('❌ 未取得机器人回复的消息 ID，无法手动撤回')
    await asyncio.sleep(3)
    if not await event.recall(message_id=message_id):
        await event.reply('❌ 手动撤回失败')


# ==================== 卡片 ====================


@handler(r'^ark23$', name='ark23', desc='列表卡片', owner_only=True)
async def send_ark23(event, match):
    await event.reply_ark(23, ('列表卡片示例', 'ElainaBot', [['功能1: 图片'], ['功能2: 语音'], ['功能3: 视频', 'https://i.elaina.vin/api/']]))


@handler(r'^ark24$', name='ark24', desc='文本+图片卡片', owner_only=True)
async def send_ark24(event, match):
    await event.reply_ark(24, ('功能强大的QQ机器人', '机器人信息', 'ElainaBot', '支持插件化开发', IMG, 'https://i.elaina.vin/api/', 'QQ Bot'))


@handler(r'^ark37$', name='ark37', desc='大图文卡片', owner_only=True)
async def send_ark37(event, match):
    await event.reply_ark(37, ('系统通知', '状态更新', '新功能上线', IMG, 'https://i.elaina.vin/api/'))


@handler(r'^图文卡片$', name='图文卡片', desc='card 卡片消息 (tuwen)', owner_only=True)
async def send_card(event, match):
    # 图文卡片元组依次为标题、描述、图片地址和跳转地址
    await event.reply_card('tuwen', ('QQ开放平台', '2分钟完成注册并创建QQBot', IMG, 'https://q.qq.com/#/'))
    # 也可以传入自定义卡片类型和字段字典，作为卡片内容原样发送
    # await event.reply_card('xxx', {'title': '...', 'custom_field': '...'})


# ==================== 按钮 ====================

BUTTONS = [
    # 类型：0 为跳转链接，1 为回调，2 为输入指令，4 为订阅
    [{'text': '点我回调', 'data': 'callback_1', 'type': 1}, {'text': '输入框', 'data': '/帮助', 'type': 2}],
    [{'text': '打开链接', 'link': 'https://i.elaina.vin/'}],
    # 样式：0 灰框，1 蓝框蓝字，2 黑框，3 黑框红字，4 蓝底白字
    [
        {'text': '灰框', 'data': 's0', 'type': 1, 'style': 0},
        {'text': '蓝框蓝字', 'data': 's1', 'type': 1, 'style': 1},
        {'text': '黑框', 'data': 's2', 'type': 1, 'style': 2},
        {'text': '黑框红字', 'data': 's3', 'type': 1, 'style': 3},
        {'text': '蓝底白字', 'data': 's4', 'type': 1, 'style': 4},
    ],
    # group_id 相同的按钮由客户端互斥，框架会将其写入最终按钮根级
    [
        {'text': '赞👍', 'data': 'vote_up', 'type': 1, 'style': 1, 'group_id': 'vote'},
        {'text': '踩👎', 'data': 'vote_down', 'type': 1, 'style': 0, 'group_id': 'vote'},
    ],
]


@handler(r'^按钮$', name='按钮示例', desc='发送带互斥按钮的消息', owner_only=True)
async def send_buttons(event, match):
    await event.reply('📌 按钮功能演示', buttons=deepcopy(BUTTONS), msg_type=2)


@handler(r'^小按钮$', name='小按钮示例', desc='键盘级 font_size=small', owner_only=True)
async def send_small_buttons(event, match):
    await event.reply('📌 小按钮演示', buttons={'rows': deepcopy(BUTTONS), 'font_size': 'small'}, msg_type=2)


@handler(r'^订阅按钮$', name='订阅按钮', desc='使用本机器人配置的模板发送订阅按钮', owner_only=True)
async def send_subscribe_buttons(event, match):
    subscribe_id, markdown_id = SUBSCRIBE_TEMPLATE_ID, MARKDOWN_TEMPLATE_ID
    if not subscribe_id or not markdown_id:
        return await event.reply('❌ 请在示例插件.py 中填写 SUBSCRIBE_TEMPLATE_ID 和 MARKDOWN_TEMPLATE_ID；消息模板需包含 text 参数')
    await event.reply('🔔 订阅按钮演示', msg_type=2,
                      markdown={'custom_template_id': markdown_id, 'params': [{'key': 'text', 'values': ['🔔 订阅按钮演示']}]},
                      buttons=[[{'text': '订阅', 'show': '已订阅', 'subscribe': subscribe_id,
                                 'modal': '确认订阅？', 'tips': '请升级QQ版本'}]])


@handler(r'', name='订阅状态事件', desc='用户订阅/取消订阅时触发', event_types=['SUBSCRIBE_MESSAGE_STATUS'])
async def on_subscribe_status(event, match):
    # 框架已经保存模板、目标会话和订阅标识，这里只演示读取
    for r in event.subscribe_results:
        _ = r.get('subscribe_id')


@handler(r'^订阅消息\s+(\S+)$', name='订阅消息推送示例', desc='向指定群推送订阅消息', owner_only=True)
async def send_subscribe_message(event, match):
    # 发送时携带订阅标识即为订阅消息，否则按普通主动消息处理
    markdown_id = SUBSCRIBE_TEMPLATE_ID
    if not markdown_id:
        return await event.reply('❌ 请在示例插件.py 中填写 SUBSCRIBE_TEMPLATE_ID')
    group_id = match.group(1)
    ls = _get_log_service(event)
    if not ls:
        return await event.reply('❌ 服务不可用')
    subs = await asyncio.to_thread(ls.subscribe_get_by_target, group_id)
    t = next((x for x in subs if x['template_id'] == markdown_id), None)
    if not t:
        return await event.reply('📭 该群未订阅此模板')
    ok, data, _ = await event.send_to_group(group_id, '🔔 这是一条订阅消息推送', subscribe_id=t['subscribe_id'])
    if ok and t['sub_type'] == 'once':  # 单次订阅发送后作废
        await ls.subscribe_consume(markdown_id, group_id, t['subscribe_id'])
    await event.reply('✅ 订阅消息已发送' if ok else f'❌ 发送失败: {data}')


# ==================== 交互回调 ====================
# 回调按钮被点击时会产生交互事件，事件内容就是按钮数据


@handler(r'^交互按钮$', name='交互按钮', desc='发送回调按钮', owner_only=True)
async def send_interaction_button(event, match):
    await event.reply('📌 点击下方按钮触发交互回调', buttons=[[{'text': '点我回调', 'data': 'demo_ack', 'type': 1}]])


@handler(r'^demo_ack$', name='交互回调演示', desc='处理回调按钮点击', event_types=['INTERACTION_CREATE'])
async def on_demo_ack(event, match):
    event.set_callback_code(0)  # 应答这次交互


# ==================== 生命周期事件 ====================
# 空正则会匹配所有生命周期事件；这类事件没有消息文本，不应读取匹配分组


@handler(r'', name='用户入群回复', desc='新成员入群处理示例（默认不发送）', event_types=['GROUP_MEMBER_ADD'])
async def on_group_member_add(event, match):
    # 取消下一行注释即可用入群事件的顶层 event_id 回复到原群。
    # await event.reply('欢迎新成员加入本群！🎉')
    pass


@handler(r'', name='用户退群示例', desc='成员退群处理示例', event_types=['GROUP_MEMBER_REMOVE'])
async def on_group_member_remove(event, match):
    pass  # 用户已离开，通常只记录事件或通知管理群


# ==================== 引用消息 ====================


@handler(r'^引用当前$', name='引用当前消息', desc='引用你发的这条消息回复', owner_only=True)
async def reply_reference_current(event, match):
    await event.reply('这条回复引用了你刚发的消息', message_reference_id=event.message_reference_id)


@handler(r'^引用刚发送$', name='引用刚发送消息', desc='引用机器人刚发出的消息', owner_only=True)
async def reply_reference_sent(event, match):
    data = await event.reply('第一条消息')
    ref_id = extract_reference_id(data)
    if not ref_id:
        return await event.reply('❌ 第一条消息没有返回引用 ID，无法引用')
    await event.reply('这条引用了上面第一条', message_reference_id=ref_id)


# ==================== 分享链接 ====================


def _get_log_service(event):
    from core.bot.manager import _bot_manager_ref

    bot = _bot_manager_ref.get_bot(event.appid) if _bot_manager_ref else None
    return bot.log_service if bot else None


@handler(r'^申请邀请链接$', name='申请邀请链接', desc='生成专属邀请链接')
async def get_share_link(event, match):
    link = await event.sender.get_share_link(event.user_id)
    await event.reply(f'🔗 你的专属邀请链接：\n{link}' if link else '❌ 生成邀请链接失败')


@handler(r'^查询邀请数量(?:\s+(\d{1,9}))?$', name='查询邀请数量', desc='查看邀请记录，可附页码，每页10条')
async def query_share_count(event, match):
    ls = _get_log_service(event)
    if not ls:
        return await event.reply('❌ 服务不可用')
    refs = await ls.share_get_referrals(event.user_id)
    if not refs:
        return await event.reply('📊 你还没有邀请任何用户')
    pages = (len(refs) + 9) // 10
    page = int(match.group(1) or 1)
    if not 1 <= page <= pages:
        return await event.reply(f'❌ 页码范围为 1–{pages}')
    offset = (page - 1) * 10
    lines = [f'📊 你已成功邀请 {len(refs)} 位用户，第 {page}/{pages} 页：\n']
    lines += [f'{i}. {mask_id(oid)}  来源：{ls.get_scene_name(scene)}'
              for i, (oid, scene) in enumerate(islice(refs.items(), offset, offset + 10), offset + 1)]
    if page < pages:
        lines.append(f'下一页：查询邀请数量 {page + 1}')
    await event.reply('\n'.join(lines))


@handler(r'^查询我被谁邀请$', name='查询我被谁邀请', desc='查看谁邀请了自己')
async def query_my_sharer(event, match):
    ls = _get_log_service(event)
    if not ls:
        return await event.reply('❌ 服务不可用')
    sid = await ls.share_find_sharer(event.user_id)
    await event.reply(f'📌 分享者：{mask_id(sid)}' if sid else '📌 你不是通过邀请链接添加的')


# ==================== 用户资料与群成员查询 ====================


@handler(r'^用户资料\s+(\S+)$', name='用户资料', desc='按用户 OpenID 查询基本资料', owner_only=True)
async def query_user_profile(event, match):
    profile, error = await event.sender.get_user_info(match.group(1), return_error=True)
    if error is not None:
        if str(error.get('err_code')) == '40184001':
            return await event.reply('查询失败：该用户与机器人没有好友关系')
        return await event.reply('查询用户资料失败')
    allow_proactive = profile.get('allow_proactive_msg')
    proactive_label = '未提供'
    if isinstance(allow_proactive, bool):
        proactive_label = '是' if allow_proactive else '否'
    await event.reply(
        f'昵称：{profile.get("username") or "未提供"}\n'
        f'接收主动消息：{proactive_label}'
    )


@handler(r'^成员信息\s+(\S+)$', name='成员信息', desc='查询指定群成员详情', owner_only=True, group_only=True)
async def query_group_member(event, match):
    member = await event.sender.get_group_member(event.group_id, match.group(1))
    if not member:
        return await event.reply('❌ 查询失败或成员不存在')
    await event.reply(
        f'👤 用户昵称: {member.get("username") or ""}\n'
        f'🏷️ 群内的用户昵称: {member.get("member_nickname") or ""}\n'
        f'🎖️ 身份: {member.get("member_role", "")}\n'
        f'📅 入群时间: {member.get("joined_at", "")}'
    )


@handler(r'^机器人信息$', name='机器人群内信息', desc='查询机器人自身群内信息', owner_only=True, group_only=True)
async def query_bot_member(event, match):
    member = await event.sender.get_bot_member(event.group_id)
    if not member:
        return await event.reply('❌ 查询失败')
    role = member.get('member_role', '')
    await event.reply(
        f'🤖 用户昵称: {member.get("username") or ""}\n'
        f'🏷️ 群内的用户昵称: {member.get("member_nickname") or ""}\n'
        f'🎖️ 身份: {role}\n'
        f'👮 是否管理员: {"是" if role in ("admin", "owner") else "否"}'
    )


@handler(r'^本地群信息$', name='本地群信息', desc='从数据库读取当前群完整信息', owner_only=True, group_only=True)
async def query_group_record(event, match):
    group = await event.get_group_record(event.group_id)
    if not group:
        return await event.reply('数据库中没有当前群记录')
    await event.reply(
        f'群名称：{group["group_name"] or "未获取"}\n'
        f'群人数：{group["group_member_num"]}\n'
        f'已记录成员：{len(group["users"])}\n'
        f'机器人管理员：{"是" if group["is_admin"] else "否"}\n'
        f'全量消息：{"是" if group["is_full_access"] else "否"}\n'
        f'允许主动推送：{"是" if group["allow_proactive_msg"] else "否"}\n'
        f'仍在群内：{"是" if group["in_group"] else "否"}'
    )


# ==================== 群管理 ====================
# 群基本信息和群公告各限每秒 30 次，机器人群内状态限每分钟 30 次。


@handler(r'^刷新群信息$', name='刷新群信息', desc='更新当前群资料', owner_only=True, group_only=True)
async def refresh_group_info(event, match):
    result = await event.sender.refresh_group_info(event.group_id, allow_left=True)
    if not result['group_info'] and not result['bot_state']:
        error = json.dumps(result['errors'], ensure_ascii=False)
        return await event.reply(f'❌ 更新失败\n{error}')

    info = result['group_info'] or {}
    state = result['bot_state'] or {}
    await event.reply(
        f'✅ 更新成功\n'
        f'群名称：{info.get("group_name", "未获取")}\n'
        f'群人数：{info.get("group_member_num", "未获取")}\n'
        f'机器人身份：{state.get("member_role", "未获取")}'
    )


@handler(r'^查询群公告$', name='查询群公告', desc='查看当前群最近的公告和入群须知', owner_only=True, group_only=True)
async def query_group_announces(event, match):
    page, error = await event.sender.get_group_announces(event.group_id, limit=5, return_error=True)
    if page is None:
        return await event.reply(f'查询群公告失败，错误码 {error.get("err_code") or "未知"}')
    lines = []
    for item in page['announces']:
        label = '入群须知' if item.get('type') == 'instruction' else '置顶公告' if item.get('pinned') else '群公告'
        text = (item.get('content') or '').strip()
        lines.append(f'【{label}】{text[:120] or "[图片]"}')
    await event.reply('\n'.join(lines) or '暂无群公告或入群须知')


@handler(r'^拒绝并拉黑\s+(\S+)\s+(\S+)$', name='拒绝并拉黑', desc='拒绝并拉黑申请人', owner_only=True, group_only=True)
async def decline_group_join_request(event, match):
    member_id, request_id = match.group(1), match.group(2)
    success, error = await event.sender.review_group_join_request(
        event.group_id,
        member_id,
        'decline',
        join_request_id=request_id,
        reject_reason='不符合入群要求',
        add_to_member_blacklist=True,
    )
    await event.reply('✅ 已拒绝并拉黑' if success else f'❌ 失败：{error}')


@handler(r'^群禁言状态$', name='群禁言状态', desc='查看群禁言状态', owner_only=True, group_only=True)
async def query_group_mute(event, match):
    setting = await event.sender.get_group_restrict_chat_setting(event.group_id)
    if not setting:
        return await event.reply('❌ 获取群禁言状态失败')

    mode = {'none': '未开启', 'always': '始终禁言', 'schedule': '定时禁言'}
    muted = setting.get('members') or []
    names = '、'.join(item.get('member_nickname') or item.get('username') or '未知用户' for item in muted) or '无'
    await event.reply(f'全员禁言：{mode.get(setting["global_rule"]["mode"], "未知")}\n被禁言成员：{names}')


@handler(r'^禁言成员\s+(\S+)\s+(\d+)$', name='禁言成员', desc='按分钟禁言成员', owner_only=True, group_only=True)
async def mute_group_member(event, match):
    member_id = match.group(1)
    minutes = int(match.group(2))
    expire_at = (datetime.now().astimezone() + timedelta(minutes=minutes)).isoformat(timespec='seconds')
    success, error = await event.sender.set_group_member_mute(
        event.group_id,
        [
            {
                'op': 'add',
                'member_openid': member_id,
                'mute_expire_at': expire_at,
            }
        ],
    )
    await event.reply(f'✅ 已禁言 {minutes} 分钟' if success else f'❌ 失败：{error}')


@handler(r'^解除禁言\s+(\S+)$', name='解除禁言', desc='解除成员禁言', owner_only=True, group_only=True)
async def unmute_group_member(event, match):
    success, error = await event.sender.set_group_member_mute(
        event.group_id,
        [
            {
                'op': 'del',
                'member_openid': match.group(1),
            }
        ],
    )
    await event.reply('✅ 已解除禁言' if success else f'❌ 失败：{error}')


# ==================== 召回 ====================


@handler(r'^指定召回\s+(\S+)$', name='指定召回', desc='向指定用户发送召回消息', owner_only=True)
async def wakeup_user(event, match):
    uid = match.group(1)
    ok, reason = await event.send_wakeup(uid, '📢 召回消息测试')
    await event.reply(f'✅ 已向 {mask_id(uid)} 发送召回' if ok else f'❌ 召回失败：{reason}')


@handler(r'^强制召回\s+(\S+)$', name='强制召回', desc='强制向指定用户发送召回消息', owner_only=True)
async def force_wakeup_user(event, match):
    uid = match.group(1)
    ok, reason = await event.sender.force_wakeup(uid, '📢 强制召回测试')
    await event.reply(f'✅ 已强制召回 {mask_id(uid)}' if ok else f'❌ 强制召回失败：{reason}')


# ==================== 主动消息 ====================


@handler(r'^全量签到$', name='签到', desc='ignore_at_check=True 无需@即可触发', ignore_at_check=True)
async def check_in(event, match):
    await event.reply('✅ 签到成功！')


@handler(r'^主动测试$', name='主动测试', desc='3秒后发送主动消息', owner_only=True, ignore_at_check=True)
async def test_active_message(event, match):
    if not _supports_proactive(event):
        return await event.reply('❌ 此示例仅支持群聊和 C2C 私聊，不支持频道场景')
    await event.reply('⏰ 3秒后将发送主动消息...')
    await asyncio.sleep(3)
    if event.is_group:
        result = await event.send_to_group(event.group_id, '🎉 主动群消息')
    else:
        result = await event.send_to_user(event.user_id, '🎉 主动私聊消息')
    await _report_send(event, result)


@handler(r'^主动私聊\s+(\S+)\s+(.+)$', name='主动私聊', desc='向指定用户发送主动消息', owner_only=True)
async def test_send_to_user(event, match):
    uid, content = match.group(1), match.group(2)
    await _report_send(event, await event.send_to_user(uid, content), f'已发送给 {mask_id(uid)}')


@handler(r'^主动群发\s+(\S+)\s+(.+)$', name='主动群发', desc='向指定群发送主动消息', owner_only=True)
async def test_send_to_group(event, match):
    gid, content = match.group(1), match.group(2)
    await _report_send(event, await event.send_to_group(gid, content), f'已发送到群 {mask_id(gid)}')


def _supports_proactive(event):
    return not event.is_channel and (event.is_group or event.is_direct)


async def _report_send(event, result, success='发送成功'):
    ok, data, _ = result
    reason = data.get('message', str(data)) if isinstance(data, dict) else str(data)
    await event.reply(f'✅ {success}' if ok else f'❌ 发送失败：{reason}')


def _get_sender(appid):
    from core.bot.manager import _bot_manager_ref
    bot = _bot_manager_ref.get_bot(appid) if _bot_manager_ref else None
    return bot.sender if bot else None


@handler(r'^无event群发\s+(\S+)\s+(.+)$', name='无event主动群发', desc='不借助 event, 直接用 sender 推送', owner_only=True)
async def send_without_event(event, match):
    # 定时任务没有 event 时，应保存任务所属机器人的 appid 再获取 sender。
    sender = _get_sender(event.appid)
    if sender is None:
        return await event.reply('❌ 当前机器人不可用')
    await _report_send(event, await sender.send_to_group(match.group(1), match.group(2)), '已通过 sender 发送')


@handler(r'^主动图片$', name='主动图片', desc='向当前会话主动发送图片', owner_only=True)
async def test_send_image_proactive(event, match):
    if not _supports_proactive(event):
        return await event.reply('❌ 此示例仅支持群聊和 C2C 私聊，不支持频道场景')
    kw = {'target_group_id': event.group_id} if event.is_group else {'target_user_id': event.user_id}
    await event.reply_image(IMG, '📸 主动图片', **kw)


# ==================== 网页面板扩展 ====================

register_page(
    key='examples-page',
    label='示例页面',
    source='plugin',
    source_name='alone',
    html='<h1>自定义侧边栏页面</h1><p>由 plugins/alone/示例插件.py 注册，插件卸载时自动注销。</p>',
)


@on_unload
def _unload_web_pages():
    unregister_page('examples-page')


# 自定义接口路径必须以 /api/ext/ 开头，插件卸载时会自动注销
@register_route('GET', '/api/ext/alone/ping', auth=False)  # 免验证
async def api_ping(request):
    return web.json_response({'ok': True, 'plugin': 'alone'})


@register_route('POST', '/api/ext/alone/echo')  # 默认需要通过面板登录认证
async def api_echo(request):
    body = await request.json()
    return web.json_response({'ok': True, 'you_sent': body})


@handler(r'^面板推送$', name='面板推送', desc='向 Web 面板推送一条自定义日志', owner_only=True)
async def push_to_panel(event, match):
    import web.ws as ws

    ws.push_log(
        'framework',
        {
            'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'content': '来自插件的推送测试',
            'source': 'plugin.examples',
            'level': 'INFO',
        },
    )
    await event.reply('✅ 已推送日志到 Web 面板「日志」页')


# ==================== 优先级拦截 ====================
# 同一指令有多个处理器时，高优先级处理器可以阻止低优先级处理器继续执行


@handler(r'^拦截示例$', name='拦截示例-高优先级', desc='block=True 命中即拦截', priority=10, block=True)
async def block_demo_high(event, match):
    await event.reply('🛑 高优先级 (block=True): 已拦截, 低优先级不会触发')


@handler(r'^拦截示例$', name='拦截示例-低优先级', desc='被高优先级 block 拦截', priority=0)
async def block_demo_low(event, match):
    await event.reply('⬇️ 你不应该看到这条 (已被 block 拦截)')
