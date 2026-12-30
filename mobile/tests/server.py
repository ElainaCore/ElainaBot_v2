"""Two loopback-only ElainaBot panel fixtures. Run with Python 3.11+ and aiohttp.

Use adb reverse for ports 15200 and 15201. All sessions and messages live in
memory. Serve the shipped web/dist UI and, with --starrail, a sibling plugin's
static UI. Never import the live framework or read runtime data and configuration.
"""

import asyncio
import json
import os
import secrets
import sys
import subprocess
import tempfile
import wave
from functools import lru_cache
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from aiohttp import web

PASSWORD = 'mobile-demo'
DIST = Path(os.environ['ELAINA_FRAMEWORK_ROOT']).resolve() / 'web' / 'dist'
# Keep the sample history in today's index even when tests start just after midnight.
CLOCK_OFFSET = timedelta(hours=2 if datetime.now().hour < 2 else 0)
GROUPS = (
    ('猫娘群友:零境交错', '你们用的哪个模拟器？'),
    ('伊蕾娜开发赞助群', '[动画表情]'),
    ('Elaina伊蕾娜-C', '签到成功！'),
    ('Elaina伊蕾娜-B', '今日已打卡 我也要打卡'),
    ('Elaina伊蕾娜-D', '[动画表情]'),
    ('Elaina伊蕾娜-E', '[图片]'),
    ('Elaina-交流群', '暂不支持此命令'),
    ('「非官方」QQ官方机器人开发者群', '欢迎加入'),
    ('读书分享群', None),  # Listed in the full-access directory, without a conversation.
)
FRIENDS = ('江山雾笼烟雨瑶', '杰宝软糖喵', '爱睡觉の懒鱼', '晚风', '星海', '南枝', '小雨', '溪云')


def ok(data=None):
    return web.json_response({'success': True, 'code': 0, 'message': '', 'data': data})


@lru_cache(maxsize=1)
def voice_samples():
    # Silent test files. The framework uses the same .silk suffix for both.
    with tempfile.TemporaryDirectory() as folder:
        wav = Path(folder) / 'silent.wav'
        silk = wav.with_suffix('.silk')
        with wave.open(str(wav), 'wb') as stream:
            stream.setparams((1, 2, 24000, 0, 'NONE', ''))
            stream.writeframes(bytes(24000 * 2 * 2))
        tool = DIST.parents[1] / 'core' / 'silk_converter' / 'win-x64' / 'audio-to-silk.exe'
        subprocess.run([tool, wav, '--output', silk, '--rate', '24000', '--bitrate', '24000', '--complexity', '0'],
                       check=True, capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        return wav.read_bytes(), silk.read_bytes()


def error(message, status=400, data=None):
    return web.json_response({'success': False, 'code': status, 'message': message, 'data': data}, status=status)


def timestamp(minutes=0):
    return (datetime.now() + CLOCK_OFFSET - timedelta(minutes=minutes)).strftime('%Y-%m-%d %H:%M:%S')


def keyboard_payload():
    """Mirror QQ button rows without importing the framework or its settings."""
    def button(num, label, kind, data, **extra):
        return dict(id=str(num), render_data=dict(label=label, visited_label=label, style=1),
                    action=dict(type=kind, data=data, permission={'type': 2}, **extra))

    rows = [
        dict(buttons=[button(0, '查积分', 2, '查询积分', enter=True),
                      button(1, '打开说明', 0, 'https://example.invalid/help')]),
        dict(buttons=[button(2, '确认', 1, 'confirm'),
                      button(3, '订阅', 4, '', subscribe_data={'template_ids': [{'template_id': '1'}]})]),
    ]
    return json.dumps(dict(msg_type=2, markdown=dict(content='按钮测试'), keyboard=dict(content=dict(rows=rows))),
                      ensure_ascii=False)


async def spa(request):
    """Serve only public build assets or the SPA entry point, including deep links."""
    if 'path' not in request.match_info:
        raise web.HTTPFound(request.path + '/')
    path = request.match_info['path']
    if not path.startswith('assets/') and path not in ('favicon.png', 'qq.svg'):
        path = 'index.html'
    file = (DIST / path).resolve()
    if not file.is_relative_to(DIST) or not file.is_file():
        raise web.HTTPNotFound()
    mime = {'.js': 'application/javascript', '.css': 'text/css', '.wasm': 'application/wasm',
            '.html': 'text/html', '.png': 'image/png', '.svg': 'image/svg+xml'}
    return web.FileResponse(file, headers={'Content-Type': mime.get(file.suffix, 'application/octet-stream'),
                                           'Cache-Control': 'no-store'})


def page_of(rows, body, key, maximum):
    try:
        page = max(1, int(body.get('page', 1)))
        size = max(1, min(maximum, int(body.get('page_size', 50))))
    except (TypeError, ValueError):
        page, size = 1, 50
    if key == 'chats':
        page = min(page, max(1, (len(rows) + size - 1) // size))
    return {key: rows[(page - 1) * size:page * size], 'total': len(rows), 'page': page, 'page_size': size}


class Robot:
    def __init__(self, appid, name, prefix, webhook):
        self.appid, self.name, self.prefix = appid, name, prefix
        self.payload = dict(
            appid=appid, name=name, avatar='', robot_qq='', bot_id='', union_openid='', enabled=True,
            connected=not webhook, connection_status='等待接收中' if webhook else '已连接',
            connection_type='Webhook' if webhook else 'WebSocket',
        )
        self.path = f'/demo/{prefix or "main"}/data/log/{appid}/data.db'
        self.contacts = {}
        self.messages = {}
        self.serial = 0
        self.names = {f'U{appid}{i}': prefix + nickname for i, nickname in enumerate(FRIENDS)}
        self.removed = set()
        self.muted = set()
        self.blacklisted = set()
        self.members = [dict(user_id=uid, allow_proactive_msg=1) for uid in self.names]
        self.groups = []
        for i, (label, preview) in enumerate(GROUPS):
            gid = self.add_group(i, label, 1214 - i * 53, preview is None or i % 3 != 2)
            if preview is None:
                continue
            if not i:
                # Leave two more pages to scan for the quote after a manual page load.
                for n in range(180, 0, -1):
                    self.add('group', gid, f'历史记录 {n}', False, 7 + n)
                for n, line in enumerate(('电脑上怎么玩这个？', '必须要下个模拟器吗？', '有没有PC端', '嗯', '好吧')):
                    self.add('group', gid, line, n == 3, 6 - n)
                    if n == 3:
                        rows = self.messages['group', gid]
                        rows[-1]['reference'] = dict(id=rows[0]['message_id'], author='', text='')
                # The panel and app share the compact row separators, even without raw actions.
                self.add('group', gid, '你会按下按钮吗？\n你可以飞，但只能离地一厘米。\n'
                         '[keyboard] ✅按下 | ✏️评论 | ❌不按 || 📖查看评论 | 🎀群友老婆', True, 1)
                self.messages['group', gid][-1].update(source='plugin', raw_available=False)
                self.add('group', gid, '按钮测试\n[keyboard] 查积分 | 打开说明 || 确认 | 订阅', True, 1)
                self.messages['group', gid][-1].update(source='plugin', raw_message=keyboard_payload())
                # A genuine five-button row should stay on one line.
                card = (
                    '![中野三玖 #176px #250px](/api/media/0123456789abcdef0123456789abcdef.jpg)\n\n'
                    f'> <@{self.members[0]["user_id"]}>消耗10积分，新老婆是 **中野三玖**\n'
                    "> 来源：<qqbot-cmd-input text='老婆列表' show='五等分的花嫁' />\n"
                    '> [🔗🍀聊天群](https://qm.qq.com/q/example)\n'
                    '[keyboard] 🔖签到 | 🎲换 | ✨拓展 | 收藏 | 返回'
                )
                self.add('group', gid, card, True, 1)
                self.messages['group', gid][-1].update(source='plugin', raw_available=False)
            elif i == 1 and appid == '100001' and not prefix:
                # WebViewSmoke intercepts these synthetic URLs and serves a bundled PNG.
                photos = [
                    '**今日壁纸**\n\n![示例 #176px #250px](https://album-123.cos.ap-guangzhou.myqcloud.com/on-demand.jpg?a=1&b=2)',
                    '[图片]https://album-123.cos.accelerate.myqcloud.com/second.jpg',
                    '<https://album-123.cos.ap-shanghai.myqcloud.com/retry.jpg>',
                    r'![相册 #160px #160px]\(https\://album-123.cos.ap-shanghai.myqcloud.com/escaped.jpg\)',
                    '[图片]https://qqbot-file-upload-1251316161.cos.accelerate.myqcloud.com/auto.jpg?response-content-type=image%2Fjpeg',
                ]
                for j, photo in enumerate(photos):
                    self.add('group', gid, photo, j in (0, 3, 4), 8 - j)
                thumbs = [
                    f"{n}: ![图片 #35px #35px](https://album-123.cos.ap-shanghai.myqcloud.com/thumb-{n}.jpg)"
                    f"  <qqbot-cmd-input text='查看 {n}' show='x1' />"
                    for n in range(1, 5)
                ]
                self.add('group', gid, '📊 拥有4种图片，共4张\n\n' + '  |  '.join(thumbs[:2]) + '\n'
                         + '  |  '.join(thumbs[2:]) + '\n[keyboard] 我的图片 | 继续查询', True, 3)
                self.messages['group', gid][-1].update(source='plugin', raw_available=False)
            elif i == 2 and appid == '100001' and not prefix:
                # Synthetic QQ CDN URLs, intercepted by WebViewSmoke without using a live download.
                entries = [
                    'https://multimedia.nt.qq.com.cn/download?appid=1407&fileid=long_A-123&rkey=example%2Bkey%3D&spec=0',
                    '两张图<https://qqbot.ugcimg.cn/qqbot/one> <https://gchat.qpic.cn/gchatpic_new/two>',
                    '![示例 #160px #120px](https://multimedia.nt.qq.com.cn/download?fileid=md&spec=0)',
                    r'![#640px #901px]\(https\://t.lala.fan/imgs/jltj/%E5%90%BE%E7%8E%8B.jpg)',
                    'https://example.org/hello',
                    '[图片]https://multimedia.nt.qq.com.cn/download?fileid=retry',
                ]
                for j, content in enumerate(entries):
                    self.add('group', gid, content, j == 2, 10 - j)
                ftn = 'https://njc-download.ftn.qq.com/ftn_handler/'
                self.add('group', gid, '', False, 4)
                self.messages['group', gid][-1]['raw_message'] = json.dumps({
                    't': 'GROUP_MESSAGE_CREATE', 'd': {'content': '', 'attachments': [
                        dict(content_type='file', filename='SVID_20261106_102422_1.mp4', size=8760562,
                             url=ftn+'demo?fname=SVID_20261106_102422_1.mp4&amp;key=a%2Bb'),
                    ]},
                })
                self.add('group', gid, '[群文件]', False, 3)
                self.messages['group', gid][-1].update(raw_available=False, group_files=[
                    dict(content_type='file', filename='风景.PNG', size=525312, url=ftn+'pic?fname=photo.PNG'),
                    dict(content_type='file', filename='base.apk.1', size=187223245, url=ftn+'doc?fname=base.apk.1'),
                    dict(content_type='file', filename='会议录音.WAV', size=96044, url=ftn+'sound?fname=voice.WAV&key=a%2Bb'),
                ])
            elif i == 3 and appid == '100001' and not prefix:
                self.add('group', gid, '刚才那张图还有吗？', False, 11)
                self.add('group', gid, '有，我找一下', True, 10)
                self.add('group', gid, '谢谢！', False, 9)
                self.messages['group', gid][-1]['raw_message'] = json.dumps({
                    'd': {'group_openid': gid, 'union_group_openid': 'FROM_RECEIVED_EVENT'},
                })
                self.add('group', gid, '把两条消息一起发你', True, 8)
                url = '/api/media/0123456789abcdef0123456789abcdef.jpg'
                self.add('group',gid,'[群聊的聊天记录]\n=== 消息 1 ===\n[发送者] 冷曦Elaina\n'
                         f'[附件1] 类型:图片 文件名:示例.jpg 尺寸:640x640 大小:12KB URL:{url}\n'
                         '=== 消息 2 ===\n[消息内容] 我的id\n[发送者] 冷曦Elaina',True,7)
                self.messages['group',gid][-1]['raw_message'] = json.dumps({'d': {'parallel_message': {'msg_nodes': [
                    dict(author=dict(member_nickname='冷曦Elaina'),timestamp='2026-12-25 22:44:00',
                         attachments=[dict(content_type='image/jpeg',url=url)]),
                    dict(author=dict(member_nickname='冷曦Elaina'),timestamp='2026-12-25 23:11:00',content='我的id')
                ]}}},ensure_ascii=False)
                continue
            elif i == 4 and appid == '100001' and not prefix:
                # One group exercises both MathJax and the plugin's inline colored text.
                self.add('group', gid, r'勾股定理 $x^2+y^2=z^2$' '\n\n' r'$$\frac{1}{2}+\frac{1}{4}=\frac{3}{4}$$', False, 13)
                for j, (command, warning) in enumerate([
                    ('打劫 ID', '对方未创建角色！'),
                    ('打劫', '请打劫指定玩家：打劫 @对方'),
                ]):
                    self.add('group', gid, command, False, 12 - 2*j)
                    self.messages['group', gid][-1]['reference_id'] = f'REFIDX_command{j}'
                    colored = r'❌ $\textcolor{#E74C3C}{\text{\textbf{' + warning + r'}}}$'
                    self.add('group', gid, colored + '\n挑战精灵 财富榜 精灵菜单', True, 11 - 2*j)
                    self.messages['group', gid][-1].update(source='plugin', raw_available=False)
                self.messages['group', gid][-1]['reference'] = dict(id='REFIDX_command1', author='', text='')
                continue
            elif i == 5 and appid == '100001' and not prefix:
                for j, (sender, text) in enumerate([
                    (2, '今天讨论一下消息回复'), (1, '大家可以在群里试一下'), (3, '已开启自动回复'),
                    (0, '这个要怎么操作？'), (None, '长按消息就能看到菜单'), (0, '可以直接引用这条消息吗？'),
                ]):
                    self.add('group', gid, text, sender is None, 17-j)
                    if sender is not None:
                        uid = self.members[sender]['user_id']
                        self.messages['group', gid][-1].update(user_id=uid, nickname=self.names[uid],
                                                               raw_user_id=f'member+{sender}/5')
            elif i == 6 and appid == '100001' and not prefix:
                self.payload.update(bot_id='PROFILE100001', union_openid='UNION100001', bot_openids=['GROUP100001'])
                self.add('group', gid, '<@LATE100001> 菜单', False, 19)
                self.messages['group', gid][-1]['raw_available'] = False
                self.add('group', gid, '<@PROFILE100001> 签到', False, 18)
                self.add('group', gid, '<@!UNION100001> 帮助', False, 17)
                self.add('group', gid, '<@OTHERBOT> <@!MEMBER100001> <@U1000010>', False, 16)
                self.messages['group', gid][-1]['raw_message'] = json.dumps({'group_openid': gid, 'mentions': [
                    {'bot': True, 'id': 'OTHERBOT'}, {'is_you': True, 'member_openid': 'MEMBER100001'}, {'id': 'U1000010'}]})
                self.add('group', gid, '<@16BD900000000000000000000000C68F> 余额', False, 15)
                self.messages['group', gid][-1]['raw_available'] = False
                self.add('group', gid, '<@!16BD900000000000000000000000C68F> 领取利息', False, 14)
                self.messages['group', gid][-1]['raw_message'] = json.dumps({'t': 'GROUP_MESSAGE_CREATE', 'd': {
                    'group_openid': gid, 'mentions': [{'is_you': True, 'id': 'REAL100001'}]}})
                self.add('group', gid, '<@GROUP100001> 查询积分', False, 13)
                self.messages['group', gid][-1].update(raw_available=False, reference={
                    'author': '江山雾笼烟雨瑶', 'text': '<@16BD900000000000000000000000C68F> 余额'})
                continue
            if i == 6 and appid == '100001' and prefix:
                video = '/api/media/' + 'd'*32 + '.mp4'
                self.add('group', gid, '[视频]/api/media/' + 'e'*32 + '.mp4', False, 23)
                self.add('group', gid, '[视频]', False, 22)
                self.messages['group', gid][-1]['raw_message'] = json.dumps({
                    'd': {'attachments': [{'content_type': 'video/mp4', 'url': video}]}})
                self.add('group', gid, f'[视频]{video}\n之前拍的', True, 21)
                self.add('group', gid, '刚刚拍的小视频\n\n[视频]' + video, False, 20)
                self.messages['group', gid][-1]['reference'] = dict(author='星海', text='[视频]' + video)
            if i == 7 and appid == '100001' and not prefix:
                # Old stations can return an unrelated index with a correct preview.
                for n in range(70):
                    self.add('group', gid, f'更早的记录 {n}', False, 120 - n)
                rows = self.messages['group', gid]
                self.add('group', gid, 'ai', False, 35)
                original = rows[-1]
                original['reference_id'] = 'REFIDX_A+B/='
                self.add('group', gid, '表情', False, 34)
                self.add('group', gid, '回复一', False, 33)
                rows[-1].update(reference=dict(id='other-index', author='引用消息', text='ai'), raw_available=False)
                self.add('group', gid, 'ai', False, 32)
                second = rows[-1]
                uid = self.members[1]['user_id']
                second.update(user_id=uid, nickname=self.names[uid])
                self.add('group', gid, '回复二', False, 31)
                rows[-1].update(reference=dict(id='different-index', author='引用消息', text='ai'),
                                raw_message=json.dumps({'d': {'msg_elements': [
                                    {'message_type': 103, 'content': 'ai', 'author': {'member_openid': uid}}]}}))
                self.add('group', gid, '回复三', False, 30)
                rows[-1].update(reference=dict(id='REFIDX_A B%2F%3D', author='引用消息', text='ai'), raw_available=False)
                self.add('group', gid, '回复四', False, 29)
                rows[-1].update(reference=dict(id='unknown-index', author='引用消息', text='ai'),
                                raw_message=json.dumps({'d': {'message_scene': {'ext': ['msg_idx=unrelated']},
                                    'msg_elements': [{'content': 'ai', 'message_id': second['message_id']}]}}))
                self.add('group', gid, '回复五', False, 28)
                rows[-1].update(reference=dict(id='unavailable', author='引用消息', text='ai'), raw_available=False)
                self.add('group', gid, 'ai', False, 27)
                for n, stamp in enumerate([original['timestamp'], '']):
                    self.add('group', gid, f'同一成员的重复消息 {n}', False, 26-n)
                    rows[-1].update(reference=dict(id='old-index', author='引用消息', text='ai'),
                                    raw_message=json.dumps({'d': {'msg_elements': [
                                        {'content': 'ai', 'timestamp': stamp, 'author': {'member_openid': original['user_id']}}]}}))
            if i == 7 and appid == '100001' and prefix:
                self.add('group', gid, '以前发的语音\n[语音]', True, 21)
                self.messages['group', gid][-1]['raw_message'] = json.dumps({
                    'd': {'media': {'voice_wav_url': '/api/media/' + 'c'*32 + '.silk',
                                    'raw_url': '/api/media/' + 'b'*32 + '.silk'}}})
                self.add('group', gid, '[语音]/api/media/' + 'c'*32 + '.silk', False, 20)
                self.add('group', gid, '手机录音\n[语音]/api/media/' + 'a'*32 + '.silk', True, 19)
                self.add('group', gid, '[语音]/api/media/' + 'b'*32 + '.silk', True, 18)
            self.add('group', gid, preview, False, 1 + 2 * i)
            if not i:
                self.messages['group', gid][-1]['message_id'] = 'ROBOT1.0_' + '5Fb2Q6.aZpYwE74K' * 7
        for i, (uid, nickname) in enumerate(self.names.items()):
            self.contacts['user', uid] = dict(chat_id=uid, nickname=nickname)
            self.messages['user', uid] = []
            if i < 3:
                self.add('user', uid, f'你好，{name}', False, 18 + i)
                if i == 0:
                    self.contacts['user', uid]['raw_user_id'] = 'private+0'
                    self.messages['user', uid][-1]['raw_user_id'] = 'private+0'
        self.events = [
            dict(id=i, appid=appid, bot_name=name, type=kind, user_id=self.members[i]['user_id'],
                 group_id=self.groups[i]['group_id'] if kind.startswith('group') else '', extra='', timestamp=timestamp(30 - i))
            for i, kind in enumerate(('friend_add', 'group_add', 'group_del', 'friend_add'))
        ]
        # Distinct synthetic users and groups, including a legacy log with the ID only in extra.
        notices = (
            ('group_unknown', ''),
            ('group_join_request', 'A570EF9B8DE0464898C2E7698C5FE98B'),
            ('group_member_del', '27F3E9AD61DC46FCB034DB5945A87C20'),
            ('group_member_add', '76466A011AB04909809A59F064395899'),
            ('group_member_del', '85E50BA1381B49958D030BB6B186D387'),
            ('group_member_add', '3F61BBF21F5346E8A35C98D2CBB56A72'),
        )
        for i, (kind, uid) in enumerate(notices, start=4):
            self.events.append(dict(
                id=i, appid=appid, bot_name=name, type=kind, user_id='' if i == 8 else uid,
                group_id='AABBCCDD4567ABCD0123456789ABCDEF' if i == 7 else self.groups[i % 3]['group_id'],
                extra=json.dumps({'d': {'member_openid': uid, 'op_member_openid': 'other'}}) if i == 8 else '',
                timestamp=timestamp(10 - i),
            ))

    def add_group(self, i, label, size, full_access):
        gid = f'G{self.appid}{i}'
        profile = dict(group_name=self.prefix + label, group_member_num=size, is_admin=i % 2,
                       is_full_access=int(full_access), allow_proactive_msg=1, in_group=1)
        self.groups.append(dict(group_id=gid, **profile))
        self.contacts['group', gid] = dict(chat_id=gid, group_tags=[], admin_permissions=[], **profile)
        if i == 5:
            self.contacts['group', gid]['admin_permissions'] = [dict(permission='remove_member', group_authorized=True)]
        if i == 7:
            self.contacts['group', gid]['admin_permissions'] = [
                dict(permission='recall_others_message', group_authorized=False),
                dict(permission='remove_member', group_authorized=False),
            ]
        if not i:
            self.contacts['group', gid].update(
                owner_openid='AA71234B8F11EA5D5CD47F0AD27840BE',
                owner_union_openid='BC9861FADE40711A72D960AB7453BD08',
                bot_member_role='member', recv_msg_setting='all',
                admin_permissions=[
                    dict(permission=key, group_authorized=enabled)
                    for key, enabled in [('remove_member', False), ('recall_others_message', True), ('at_all_members', True)]
                ],
            )
        self.messages['group', gid] = []
        return gid

    def add_paged_contacts(self, remarks):
        """Push each of the four lists past 50 rows, keeping original conversations first."""
        for i in range(10, 60):
            gid = self.add_group(i, f'分页群聊{i}', 100 + i, True)
            remarks[gid] = dict(name=f'{self.prefix}分页备注{i}', qq='')
            self.add('group', gid, f'群消息 {i}', False, 12 + i)
            uid = f'U{self.appid}{i}'
            self.names[uid] = f'{self.prefix}分页用户{i}'
            self.members.append(dict(user_id=uid, allow_proactive_msg=1))
            self.contacts['user', uid] = dict(chat_id=uid, nickname=self.names[uid])
            self.add('user', uid, f'私聊消息 {i}', False, 12 + i)

    def add(self, kind, cid, text, own, minutes=0):
        self.serial += 1
        uid = cid if kind == 'user' else self.members[0]['user_id']
        stamp = timestamp(minutes)
        self.messages.setdefault((kind, cid), []).append(dict(
            id=self.serial, date=stamp[:10], timestamp=stamp, appid=self.appid, user_id='' if own else uid,
            nickname=self.name if own else self.names[uid], message_id=f'{self.appid}-{self.serial}',
            reference_id='', is_self=own, content=text, recalled=False, bot_qq='', source='web_panel' if own else '',
            raw_message='', raw_available=True, reference=None, nudge=None,
        ))

    def conversation(self, action, body):
        key = body.get('chat_type'), body.get('chat_id')
        if key not in self.messages and not (action == 'history' and key[0] == 'group' and key[1]):
            return error('无效会话')
        # A site-wide remark may refer to a group this bot has never seen.
        rows = self.messages.get(key, [])
        reply = next((row['message_id'] for row in reversed(rows) if not row['is_self']), '')
        if action == 'recall':
            group = self.contacts.get(key, {})
            admin = key[0] == 'group' and group.get('is_admin') and group.get('in_group') and not any(
                p['permission'] == 'recall_others_message' and not p['group_authorized']
                for p in group.get('admin_permissions', [])
            )
            row = next((r for r in rows if r['message_id'] == body.get('message_id') and (r['is_self'] or admin)), None)
            if not row:
                return error('不支持撤回此消息')
            row.update(recalled=True, raw_available=False)
            return ok()
        if action == 'history':
            if 'raw_id' in body:
                row = next((r for r in rows if r['id'] == body['raw_id'] and r['date'] == body['date']), None)
                raw = (row['raw_message'] or json.dumps({'id': row['id']})) if row and row['raw_available'] else ''
                return ok({'raw_message': raw})
            rows = [r for r in rows if r.get('visible_after',0)<=monotonic()]
            cursor = body.get('cursor')
            end = int(cursor) if cursor else len(rows)
            start = max(0, end - max(1, min(100, int(body.get('limit', 60)))))
            page = rows[start:end]
            if body.get('include_raw') is False:
                page = [dict(row, raw_message='') for row in page]
            result = dict(messages=page, last_msg_id='' if cursor else reply,
                          oldest_date=page[0]['date'] if page else '', has_more=start > 0, next_cursor=str(start) if start else '')
            if key == ('group', 'G1000016') and not self.prefix:
                # The first page predates the server learning this alias. No message changes on refresh.
                result['bot_openids'] = getattr(self, 'known_ids', [])
                self.known_ids = ['LATE100001']
            return ok(result)
        if body.get('msg_id') and body['msg_id'] != reply:
            return error('无效回复 ID')
        text = body.get('content', '').strip()
        kind = body.get('msg_type', 'text')
        if kind == 'media':
            label = {'1': '[图片]', '2': '[视频]', '3': '[语音]', '4': '[文件]'}.get(str(body.get('media_file_type')))
            if not label:
                return error('媒体类型无效')
            if body.get('media'):
                if text == '图片回显测试' and label == '[图片]':
                    label += '/api/media/0123456789abcdef0123456789abcdef.jpg'
                if label == '[语音]':
                    label += '/api/media/' + 'a'*32 + '.silk'
                if label == '[视频]':
                    label += '/api/media/' + 'd'*32 + '.mp4'
                text = f'{text}\n{label}' if text else label
            else:
                # Mirror the station's logged media label. Never fetch a submitted URL.
                url = urlsplit(text)
                if url.scheme not in ('http', 'https') or not url.hostname:
                    return error('附件数据为空')
                text = f'{label} {text}'
        elif kind in ('ark', 'card'):
            try:
                data = json.loads(text)
            except ValueError:
                return error('卡片格式错误')
            if kind == 'ark' and isinstance(data, list):
                text = f"[ARK:{body.get('ark_template_id', 23)}] {text[:200]}"
            elif kind == 'card' and isinstance(data, dict):
                text = f"[卡片:{body.get('card_type', 'tuwen')}] {text[:200]}"
            else:
                return error('卡片内容类型错误')
        elif kind not in ('text', 'markdown'):
            return error('消息类型无效')
        if not text:
            return error('消息内容为空')
        self.add(*key, text, True)
        if text in ('本地回显测试', '仅私聊可见') or text.startswith(('图片回显测试','[语音]/api/media/','[视频]/api/media/')):
            rows[-1]['visible_after'] = monotonic()+1.4
        # Outbound message_reference in compact history carries only the target ID.
        ref = body.get('message_reference_id') or body.get('quote_message_id')
        if ref and key == ('group', 'G1000015'):
            rows[-1]['raw_available'] = False
        elif ref:
            rows[-1]['reference'] = dict(id=ref, author='', text='')
        return web.json_response({'success': True, 'message': '发送成功'})


def chat_page(pair, remarks, body):
    kind, search = body.get('type', 'group'), body.get('search', '').lower()
    bots = [bot for bot in pair if not body.get('appid') or bot.appid == body['appid']]
    if not bots:
        return error('无效机器人')
    if kind not in ('group', 'user', 'full_access', 'remark'):
        return error('无效会话类型')

    def group_item(bot, gid):
        profile = bot.contacts.get(('group', gid), {})
        if not profile:
            full = any(row['group_id'] == gid and row['in_group'] and row['is_full_access']
                       for other in pair for row in other.groups)
            profile = dict(group_member_num=0, is_full_access=full, allow_proactive_msg=False, in_group=True)
        label = remarks.get(gid, {})
        name, remark = profile.get('group_name', ''), label.get('name', '')
        return dict(profile, chat_id=gid, appid=bot.appid, bot_name=bot.name, group_name=name, remark=remark,
                    nickname=remark or name or gid, group_qq=label.get('qq', ''), is_full_access=bool(profile['is_full_access']))

    if kind == 'remark':
        # The panel keeps one ordered remark map per site, even for groups outside this bot's profile.
        items = [group_item(bots[0], gid) for gid in remarks]
    elif kind == 'full_access':
        directory = {}
        for bot in bots:
            for row in bot.groups:
                gid = row['group_id']
                if gid and row['in_group'] and row['is_full_access']:
                    directory.setdefault(gid, bot)
        items = [group_item(bot, gid) for gid, bot in directory.items()]
    else:
        items = []
        today = timestamp()[:10]
        for bot in bots:
            for key, contact in bot.contacts.items():
                if key[0] != kind:
                    continue
                messages = [row for row in bot.messages[key] if row['date'] == today]
                if not messages:
                    continue
                last = messages[-1]
                item = group_item(bot, key[1]) if kind == 'group' else dict(contact, appid=bot.appid, bot_name=bot.name)
                items.append(dict(item, msg_count=len(messages), last_id=last['id'], last_time=last['timestamp'],
                                  last_date=last['date'], last_content=last['content'][:240]))
        items.sort(key=lambda item: (item['last_time'], item['last_id']), reverse=True)
    if search:
        items = [row for row in items if search in row['nickname'].lower() or search in row['chat_id'].lower()]
    return ok(dict(page_of(items, body, 'chats', 100), indexing=False, markdown_image_available=False))


def statistics(pair, index, appid):
    """Synthetic, internally consistent panel snapshots, independent of the short chat transcripts."""
    # Keep shared AppIDs distinct on both sites. An empty filter adds both robots' metrics.
    selected = [(bot, 2 + 2 * index - i) for i, bot in enumerate(pair) if not appid or bot.appid == appid]
    scale = sum(weight for _, weight in selected)
    today = [17, 12, 8, 5, 2, 2, 5, 16, 32, 47, 39, 56, 68, 44, 30, 25, 43, 49, 53, 71, 90, 65, 44, 0]
    yesterday = [10, 4, 2, 1, 0, 2, 4, 12, 23, 31, 44, 36, 59, 38, 20, 38, 29, 31, 45, 51, 61, 78, 56, 39]
    recent = [sum(today), sum(yesterday), 924, 583, 508, 702, 421]
    totals = dict(total_users=508 * scale, total_groups=34 * scale, total_friends=158 * scale)
    now = datetime.now().date()
    rows = []
    for n in reversed(range(30)):
        count = recent[n % 7]
        private, sent = count // 5, count // 3
        rows.append(dict(
            labels=(now - timedelta(days=n)).strftime('%m-%d'),
            msg_total=count * scale, msg_private=private * scale, msg_group=(count - private) * scale,
            msg_received=(count - sent) * scale, msg_sent=sent * scale,
            active_users=count // 9 * scale, active_groups=count // 43 * scale,
            ev_group_join=(n % 3 + 1) * scale, ev_group_leave=n % 2 * scale,
            ev_friend_add=(n % 4 + 4) * scale, ev_friend_remove=(n % 2 + 1) * scale,
        ))
    last = rows[-1]
    chart = {key: [row[key] for row in rows] for key in last}
    summary = dict(total_messages=last['msg_total'], private_messages=last['msg_private'],
                   received_messages=last['msg_received'], sent_messages=last['msg_sent'],
                   bots_count=len(pair), pending=False)
    active = dict(active_users=last['active_users'], active_groups=last['active_groups'], pending=False)
    events = {key[3:] + '_count': value for key, value in last.items() if key.startswith('ev_')}

    def ranking(key, counts):
        ranked = [{key: row[key], 'message_count': count * weight} for bot, weight in selected
                  for row, count in zip(bot.groups if key == 'group_id' else bot.members, counts, strict=False)]
        return sorted(ranked, key=lambda row: -row['message_count'])[:10]

    # Use the full API limit so a client truncating a ranking to five entries is visible.
    commands = [('签到', 93), ('菜单', 58), ('今日运势', 32), ('天气', 24), ('帮助', 16),
                ('查询积分', 12), ('活动列表', 9), ('排行榜', 7), ('提醒', 5), ('今日统计', 3)]
    return {
        'core': dict(summary=summary, active=active, pending=False),
        'totals': totals, 'chart': dict(chart, **totals, pending=False), 'events': events,
        'hourly': dict(today_hourly_distribution=[v * scale for v in today],
                       yesterday_hourly_distribution=[v * scale for v in yesterday], pending=False),
        'top': dict(top_groups=ranking('group_id', [148, 95, 61, 43, 29, 18, 12, 7]),
                    top_users=ranking('user_id', [24, 20, 18, 14, 11, 8, 6, 3]),
                    top_commands=[dict(command=k, count=v * scale) for k, v in commands], pending=False),
    }


async def link_test(request):
    """Unauthenticated local pages for exercising in-app link navigation."""
    detail = request.path.endswith('/next')
    title = '详情' if detail else '链接测试'
    body = (
        '<h1 id="detail">详情页</h1><p>点左上角的返回箭头，回到上一页。</p>' if detail else
        '<h1>应用内网页</h1><p>选择下方链接，查看详情页。关闭网页后可继续浏览之前的内容。</p>'
        '<a id="next" href="/link-test/next">查看详情</a>'
        '<a id="blank" href="/link-test/next" target="_blank">新窗口链接</a>')
    return web.Response(content_type='text/html', text=(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{title}</title><style>'
        'body{margin:0;background:#f3f6ff;color:#182238;font:15px/1.65 sans-serif}'
        'main{max-width:480px;margin:20px auto;padding:0 16px}'
        'article{background:white;border-radius:18px;padding:24px 20px}'
        'small{color:#147ad7;font-weight:600}h1{margin:8px 0 0;font-size:24px}'
        'p{color:#63718a;margin:6px 0 22px}'
        'a{display:block;border-radius:12px;padding:11px 0;margin-top:10px;text-align:center;'
        'background:#eaf5ff;color:#0876cc;text-decoration:none;font-weight:500}'
        '#next{color:white;background:#078aea}a:active{opacity:.72}</style>'
        f'<main><article><small>Elaina · 本地测试站点</small>{body}</article></main></html>'))


def starrail_html():
    """Assemble the same three static resources as the plugin, without importing it."""
    directory = Path(__file__).resolve().parents[3] / 'elaina-plugins-lengxi' / 'starrail'

    def read(filename):
        return (directory / filename).read_text(encoding='utf-8')

    return read('panel.html').replace('<!-- editor -->', read('editor.html')).replace('/* tasklist */', read('tasklist.js'))


async def starrail_response(path, request):
    if path == 'ext/starrail/settings':
        return web.json_response(dict(success=True, settings=dict(target='信用点', refresh=0, group_control=False,
                                                                 group_screenshot=False, menu_image=False)))
    body = await request.json()
    if path == 'ext/starrail/editor':
        if body.get('op') == 'status':
            return web.json_response(dict(success=True, status='idle', message='配置任务已完成'))
        if body.get('op') == 'names':
            return web.json_response(dict(success=True, names=['Default']))
        if body.get('op') == 'plan' and body.get('name') == 'Default':
            tasks = [dict(key='start', label='启动游戏', detail='扫码登录'),
                     dict(key='reward', label='领取奖励', detail='每日奖励'),
                     dict(key='battle', label='货币战争', detail='货币战争 1 次')]
            return web.json_response(dict(success=True, name='Default', revision='fixture', tasks=tasks, notes=[]))
    if path == 'ext/starrail/action':
        if body.get('command') == '活动记录':
            return web.json_response(dict(success=True, message='本地测试记录'))
        if body.get('command') == '截图':
            return web.Response(content_type='image/svg+xml', text=(
                '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="450" viewBox="0 0 800 450">'
                '<linearGradient id="bg" x2="1" y2="1"><stop stop-color="#2053ac"/>'
                '<stop offset="1" stop-color="#6542ac"/></linearGradient>'
                '<rect width="800" height="450" fill="url(#bg)"/>'
                '<text x="400" y="238" text-anchor="middle" font-family="sans-serif" font-size="38" '
                'fill="white">本地测试画面</text></svg>'))
    return error('测试站点仅提供只读示例数据', 403)


def site(index, starrail=None):
    labels = ('冷曦Elaina', '伊蕾娜助手') if not index else ('星海Elaina', '星海助手')
    pair = [Robot('100001', labels[0], '星海·' if index else '', True),
            Robot(str(100002 + index), labels[1], '星海助手·' if index else '助手·', False)]
    robots = {bot.appid: bot for bot in pair}
    remarks = {f'G{bot.appid}{i}': {'name': bot.prefix + label, 'qq': ''}
               for bot in pair for i, label in ((5, '签到交流群'), (8, '周末读书会'))}
    if index == 1:
        robots['100003'].add_paged_contacts(remarks)
    cookie = 'elaina_session_' + secrets.token_hex(16)
    sessions = {}
    message_feeds = {}
    pending_messages = []
    failures = 0
    # Read-only views used by the real SPA. Deliberately leave server-changing routes unregistered.
    pages = [
        dict(key='mobile-test', label='移动端测试页', source='plugin', source_name='移动端助手'),
        dict(key='module-test', label='定时任务', source='module', source_name='任务调度'),
        dict(key='check-in', label='签到管理', source='plugin', source_name='每日签到'),
        dict(key='welcome', label='入群欢迎语', source='plugin', source_name='群聊助手'),
    ]
    if starrail is not None:
        pages[-1] = dict(key='starrail', label='星铁自动化', source='plugin', source_name='星铁自动化')
    documents = {f"web-pages/{p['key']}": p['label'] for p in pages}
    stats = {appid: statistics(pair, index, appid) for appid in ('', *robots)}
    overview = stats['']
    info = dict(system_version='Linux' if index else 'Windows', cpu_percent=12.5,
                memory_percent=34.2, uptime=3600, bots_count=len(pair), system_uptime=7200,
                plugins_count=3, today_messages=overview['core']['summary']['total_messages'],
                today_active=overview['core']['active']['active_users'],
                active_groups=overview['core']['active']['active_groups'], **overview['totals'])
    packages = [
        dict(name='system', type='complete', author='ElainaBot', description='基础信息、机器人管理与指令查询',
             version='1.1.1', category='系统', installed=True, github='https://example.invalid/system'),
        dict(name='入群欢迎语', type='single', author='小夏', description='随新成员入群发送自定义欢迎卡片',
             version='1.2.0', category='群聊', installed=True, has_update=True, github='https://example.invalid/hello'),
        dict(name='每日签到', type='complete', author='小夏', description='签到排行与连续签到奖励',
             version='2.1.1', category='群聊', github='https://example.invalid/daily'),
        dict(name='image_hosting', type='module', author='ElainaBot', description='统一管理图片上传服务',
             version='2.5.0', category='服务', github='https://example.invalid/hosting'),
    ]
    dirs = [dict(directory=p['name'], enabled=i!=2, is_large=i!=1, is_system=i==0, meta=p,
                 description=p['description'], files=[dict(name='main.py', size=1290, enabled=i!=2, allowed_bots=[])],
                 commands=[dict(name='帮助', pattern='/帮助', desc='展示可用指令')], allowed_bots=[])
            for i,p in enumerate(packages[:3])]
    readonly = {
        'auth/password-status': {'is_default': False},
        'system/dependencies': {'python': {'version': '3.12', 'required': '>=3.11', 'status': 'ok'}, 'dependencies': []},
        'system/info': info,
        'robot/info': {'success': True,'name':labels[0],'qq':'1234567','description':'本地测试机器人','status':'在线'},
        'logs/framework': {'logs':[{'content':'站点初始化完成','level':'INFO','timestamp':timestamp()}],'page':1,'total_pages':1,'total':1},
        'logs/error': {'logs':[],'page':1,'total_pages':0,'total':0},
        'plugins/bots': {'success':True,'plugin_bots':{}},
        'web-pages': {'success': True, 'pages': pages},
        'plugins/scan-dirs': {'success': True, 'dirs': dirs},
        'plugins/scan': {'success': True, 'plugins': [dict(name=d['directory'],status='loaded' if d['enabled'] else 'disabled') for d in dirs]},
        'modules/scan': {'success': True, 'modules': [
            dict(**packages[-1],display_name='统一图床',enabled=True,persist_enabled=True,config_files=[
                dict(name='config.json', path='modules/image_hosting/data/config.json', format='json', size=85)]),
            dict(name='schedule',display_name='任务调度',description='管理定时任务和运行记录',
                 version='1.2.3',author='小夏',enabled=False,config_files=[])]},
        'market/local': {'success': True, 'plugins': [dict(name='system/main',path='system/main.py',type='file')]},
        'openapi/v2/status': {'success': True, 'logged_in': False, 'ready': False},
    }
    wrapped = {
        'logs/login': [],
        'config': {'bot': 'bots: []', 'settings': 'server:\n  port: 5200', 'templates': '{}'},
        'market/list': packages,
        'market/categories': ['系统','群聊','服务'],
        'message/remarks': remarks,
        'message/group-info/auto-refresh': {'enabled': False, 'has_history': False, 'total': sum(len(b.groups) for b in pair)},
        'update/version': {'version': '2.0 test', 'custom_mirror': ''},
        'update/environment': {'docker':False,'writable':True,'warnings':[]},
        'openapi/menu-panel/bots': dict(bots=[dict(appid=b.appid,name=b.payload['name']) for b in pair]),
        'openapi/menu-panel/panels': dict(records=[dict(panel_id='m1',panel={'remark':'快捷菜单'},target_type='specific')],is_end=True),
        'openapi/menu-panel/panel': dict(user_openids=['local-member'],group_openids=['local-group']),
        'update/mirrors': {'mirrors': [], 'fast_mirrors': []},
        'update/check': {'has_update': False},
        'update/changelog': [],
        'update/dependencies': {'stage': 'idle', 'is_updating': False, 'restart_required': False},
        'update/progress': {'stage': 'idle', 'is_updating': False, 'progress': 0},
    }

    async def login(request):
        nonlocal failures
        body = await request.json()
        if failures >= 5:
            return error('IP 已被封禁', 403)
        if body.get('password') != PASSWORD:
            failures += 1
            remaining = 5 - failures
            if not remaining:
                return error('登录错误次数过多，请重新启动测试站点', 403)
            return error(f'密码错误，还剩 {remaining} 次机会', 401, {'remaining': remaining})
        token = secrets.token_urlsafe(32)
        if len(sessions) >= 10:
            del sessions[next(iter(sessions))]
        sessions[token] = monotonic() + 604800
        response = ok({'is_weak': False})
        response.set_cookie(cookie, token, httponly=True, samesite='Strict', max_age=604800, path='/')
        return response

    async def panel(request):
        token = request.cookies.get(cookie)
        if sessions.get(token, 0) <= monotonic():
            return error('未登录或会话已过期', 401)
        origin = request.headers.get('Origin')
        if origin and urlsplit(origin).netloc.lower() != request.host.lower():
            return error('跨站请求已拒绝', 403)
        path = request.path.removeprefix('/lab').removeprefix('/api/')
        if path.startswith('media/'):
            if path == 'media/' + 'd'*32 + '.mp4':
                # Six seconds of generated blue frames with a white stripe, H.264, no audio.
                return web.FileResponse(Path(__file__).with_name('sample.mp4'))
            if path not in ('media/' + 'a'*32 + '.silk','media/' + 'b'*32 + '.silk'):
                raise web.HTTPNotFound()
            samples = await asyncio.to_thread(voice_samples)
            return web.Response(body=samples[int(path.startswith('media/b'))])
        if path == 'ext/fixture/settings':
            return web.json_response(dict(success=True, site=index))
        if path == 'ext/fixture/echo':
            return web.json_response(dict(success=True, site=index, body=await request.json()))
        if path == 'ext/fixture/image':
            return web.FileResponse(DIST / 'favicon.png', headers={'Content-Type': 'image/png', 'Cache-Control': 'no-store'})
        if starrail is not None:
            if path == 'web-pages/starrail':
                return web.Response(content_type='text/html', text=starrail)
            if path.startswith('ext/starrail/'):
                return await starrail_response(path, request)
        if path in ('/ws/panel', 'sse/panel'):
            channel = 'WS' if path == '/ws/panel' else 'SSE'
            packets = [{'type': 'init', 'data': {}}, {'type': 'new_log', 'data': {
                'log_type': 'framework', 'content': f'{channel}-SITE-{index}', 'timestamp': timestamp(), 'level': 'INFO'}}]
            if channel == 'WS':
                ws = web.WebSocketResponse(heartbeat=15, compress=False)
                await ws.prepare(request)
                for packet in packets:
                    await ws.send_json(packet)
                async for _ in ws:
                    if token not in sessions:
                        break
                return ws
            stream = web.StreamResponse(headers={'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store'})
            await stream.prepare(request)
            feed = asyncio.Queue()
            message_feeds.setdefault(token, set()).add(feed)
            try:
                for packet in packets:
                    await stream.write(f'data: {json.dumps(packet)}\n\n'.encode())
                while token in sessions and request.transport and not request.transport.is_closing():
                    try:
                        packet = await asyncio.wait_for(feed.get(), 1)
                        await stream.write(f'data: {json.dumps(packet, ensure_ascii=False)}\n\n'.encode())
                    except TimeoutError:
                        await stream.write(b': heartbeat\n\n')
            except ConnectionError:
                pass
            finally:
                message_feeds[token].discard(feed)
            return stream
        if path in readonly:
            return web.json_response(readonly[path])
        if path in wrapped and request.method == 'GET':
            return ok(wrapped[path])
        if path.startswith('statistics/'):
            appid = request.query.get('appid', '')
            if appid not in stats:
                return error('无效机器人')
            data = stats[appid][path.split('/')[1]]
            if path == 'statistics/chart':
                try:
                    days = max(1, min(30, int(request.query.get('days', '7'))))
                except ValueError:
                    return error('days 必须为整数')
                data = {k: v[-days:] if isinstance(v, list) else v for k, v in data.items()}
            return ok(data)
        if path == 'market/detail':
            name = (await request.json()).get('name')
            return ok(next((item for item in packages if item['name']==name), {}))
        if path == 'market/preview':
            return web.json_response(dict(success=True,files=[dict(name='README.md',content='测试插件说明')]))
        if path == 'plugins/config-files':
            return web.json_response(dict(success=True,config_files=[]))
        if path == 'config-file/read':
            sample = {'启用图床':True,'服务商':'本地存储','最大文件大小':10,'保存目录':'images','自动清理':False}
            return web.json_response(dict(success=True,format='json',parsed=sample,raw=json.dumps(sample,ensure_ascii=False,indent=2)))
        if path in documents:
            marker = 'MODULE' if path == 'web-pages/module-test' else 'PANEL'
            # localhost uses a different origin from the 127.0.0.1 station.
            links = ('<a id="out" href="http://localhost:15200/link-test">外部链接</a> '
                     '<a id="out-blank" href="http://localhost:15200/link-test" target="_blank">新窗口链接</a>'
                     if marker == 'PANEL' else '')
            # One legacy desktop extension and one with its own responsive phone layout.
            styles = 'body{min-width:1080px}aside{width:200px}' if marker == 'PANEL' else (
                'body{margin:0;background:#f7f8fa;color:#242e43;font:14px/1.5 sans-serif}'
                'nav{display:flex;gap:22px;padding:0 16px;background:#fff;border-bottom:1px solid #e7ebf1}'
                'nav button{font:inherit;color:#6b7687;border:0;background:none;padding:12px 0}'
                'nav .active{color:#4267dc;border-bottom:2px solid;font-weight:600}'
                'main{padding:0 14px}h2{font-size:17px;margin:20px 0 12px}'
                '.card{background:white;border-radius:12px;overflow:hidden}'
                'table{width:100%;text-align:left;border-collapse:collapse}'
                'th,td{padding:13px 10px}th{font-size:13px;color:#6b7687;background:#eef1f6}'
                'td{border-top:1px solid #edf0f6}td:last-child{color:#148462}')
            return web.Response(content_type='text/html', text=(
                f'<!doctype html><meta charset="utf-8"><style>{styles}</style>'
                '<aside><nav><button class="active" data-page="1">任务列表</button>'
                '<button data-page="2" onclick="document.querySelectorAll(\'button\')[0].classList.remove(\'active\');'
                'this.classList.add(\'active\');document.getElementById(\'result\').textContent=\'ok\'">运行记录</button></nav></aside>'
                f'<main class="content"><h2>{documents[path]}</h2><small id="fixture" hidden>{marker}-SITE-{index}</small>'
                '<div class="card"><table><thead><tr><th>任务名称</th><th>运行时间</th><th>状态</th></tr></thead>'
                '<tbody><tr><td>每日提醒</td><td>09:30</td><td>运行中</td></tr>'
                '<tr><td>消息周报</td><td>周日 20:00</td><td>运行中</td></tr></tbody></table></div>'
                f'{links}<p id="result"></p></main><script>fetch("/api/system/info").then(r=>r.json()).then(data=>'
                'document.body.dataset.platform=data.system_version)</script>'))
        if path == 'auth/logout':
            del sessions[token]
            print(f'LOGOUT site={index} remaining={len(sessions)}', flush=True)
            response = ok()
            response.del_cookie(cookie, path='/')
            return response
        if path == 'auth/check':
            return ok()
        if path == 'bots':
            return ok({'bots': [bot.payload for bot in pair]})
        if path == 'database/list':
            return ok({'databases': [dict(appid=bot.appid, bot_name=bot.name, name='data.db', path=bot.path, size=8192, date='') for bot in pair]})
        if path == 'logs/recent':
            appid = request.query.get('appid')
            kind = request.query.get('type')
            if appid and appid not in robots:
                return error('无效日志请求')
            logs = {'lifecycle': [r for bot in pair if not appid or bot.appid == appid for r in bot.events],
                    'framework': [dict(content=f'PANEL-SITE-{index}', level='INFO', timestamp=timestamp())],
                    'message': [], 'console': [], 'error': []}
            return web.json_response({kind: logs.get(kind, [])} if kind else logs)
        if request.content_type == 'multipart/form-data':
            body = {}
            async for field in await request.multipart():
                # Never persist uploaded files, even temporarily.
                body[field.name] = len(await field.read()) if field.name == 'media' else await field.text()
            if path == 'message/send' and body.get('content') == '附件大小测试':
                return ok({'bytes': body.get('media'), 'kind': body.get('media_file_type')})
        else:
            body = await request.json()
        if path == 'database/query':
            bot = next((bot for bot in pair if bot.path == body.get('path')), None)
            if not bot or body.get('table') not in ('members', 'groups_users'):
                return error('无效数据表')
            rows = bot.members if body['table'] == 'members' else bot.groups
            columns = [dict(name=k, type='TEXT' if isinstance(v, str) else 'INTEGER') for k, v in rows[0].items()]
            return ok(dict(page_of([dict(row, _rowid=i) for i, row in enumerate(rows, 1)], body, 'rows', 200), columns=columns))
        if path == 'message/nicknames':
            ids = body.get('user_ids')
            if not isinstance(ids, list) or not ids:
                return error('缺少用户ID列表')
            return ok({'nicknames': {uid: bot.names[uid] for bot in pair for uid in ids[:500] if uid in bot.names}})
        if path == 'message/chats':
            return chat_page(pair, remarks, body)
        gid = body.get('group_id')
        if path in ('message/remarks', 'message/remarks/delete'):
            if not gid:
                return error('缺少 group_id')
            name, qq = body.get('remark', '').strip(), body.get('group_qq', '').strip()
            if path.endswith('/delete') or not (name or qq):
                remarks.pop(gid, None)
            else:
                remarks[gid] = {'name': name, 'qq': qq}
            return ok()
        bot = robots.get(body.get('appid'))
        if not bot:
            return error('无效机器人')
        uid = body.get('user_id')
        if path == 'message/nickname':
            return ok(dict(user_id=uid, nickname=bot.names.get(uid, '')))
        if path == 'message/user-groups':
            return ok(dict(groups=[dict(appid=bot.appid, chat_id=g['group_id'], group_name=g['group_name'],
                                        member_role='member', last_active=timestamp()) for g in bot.groups[:3]]))
        if path == 'message/group-info/auto-refresh':
            state = wrapped[path]
            state.update(enabled=body['enabled'], running=body['enabled'], has_history=True)
            return ok(state)
        if gid:
            group = bot.contacts.get(('group', gid))
            if not group:
                return error('无效群聊')
            if path == 'message/group-info/refresh':
                if gid == 'G1000013':
                    return web.json_response({'success': False, 'left_group': True, 'removed': False,
                                              'message': '机器人当前不在该群，已保留历史资料'}, status=409)
                return ok(dict(group_info={
                    'group_name': group['group_name'], 'group_member_num': group['group_member_num'],
                    'union_group_openid': 'CC32A14513E32D8FB4EF98A3DA51C33C',
                    'owner_openid': 'DA10EF22AA14D620B5AA8FAF4B20CD89',
                    'owner_union_openid': 'BB893DFA579C88BA54AF48EAF30E0290',
                }, bot_state=dict(member_role='admin', recv_msg_setting='only_mention', allow_proactive_msg=False)))
            if path == 'message/group-blacklist':
                if not group['is_admin']:
                    return error('机器人不是该群管理员', 403)
                users = [dict(user_id=key, nickname=bot.names[key]) for group_id, key in bot.blacklisted if group_id == gid]
                return ok(dict(users=users, next_cursor=''))
            if path == 'message/group-roles' or path.startswith('message/group-member/'):
                roles = {k: dict(role={1: 'admin', 2: 'owner'}.get(i, 'member'),
                                 is_bot=i == 3 or (gid == 'G1000015' and i == 1))
                         for i, k in enumerate(bot.names) if (gid, k) not in bot.removed}
                admin = bool(group['is_admin'])
                can_remove = admin and any(p['permission'] == 'remove_member' and p['group_authorized']
                                           for p in group['admin_permissions'])
                if path == 'message/group-roles':
                    data = {k: roles[k] for k in body.get('user_ids', roles) if k in roles}
                    if gid == 'G1000011':
                        return web.json_response({'success': True, 'data': data, 'bot_is_admin': admin})
                    return web.json_response({'success': True, 'data': data, 'bot_is_admin': admin,
                                              'bot_can_unmute': admin, 'bot_can_remove': can_remove, 'bot_can_blacklist': admin})
                if path.endswith('/unblacklist'):
                    if not admin or (gid, uid) not in bot.blacklisted:
                        return error('解除拉黑目标或权限错误', 403)
                    bot.blacklisted.remove((gid, uid))
                    return ok({})
                if not admin or roles.get(uid) != {'role': 'member', 'is_bot': False}:
                    return error('无权管理此成员', 403)
                if path.endswith('/blacklist'):
                    if set(body) != {'appid', 'group_id', 'user_id'} or (gid, uid) in bot.blacklisted:
                        return error('拉黑参数错误或重复提交')
                    bot.blacklisted.add((gid, uid))
                    return ok({})
                if path.endswith('/unmute'):
                    if (gid, uid) not in bot.muted or 'minutes' in body:
                        return error('解禁目标或参数错误')
                    bot.muted.remove((gid, uid))
                    return ok({})
                if path.endswith('/remove'):
                    if not can_remove or set(body) != {'appid', 'group_id', 'user_id'}:
                        return error('移出权限或参数错误', 403)
                    bot.removed.add((gid, uid))
                    group['group_member_num'] -= 1
                    return ok({'removed_ids': [uid]})
                if not 1 <= body.get('minutes', 0) <= 43200:
                    return error('禁言时长无效')
                bot.muted.add((gid, uid))
                return ok({'mute_expire_at': timestamp(-body['minutes'])})
        if path in ('message/group-members', 'message/group-announces'):
            if ('group', body.get('group_id')) not in bot.contacts:
                return error('无效群聊')
            if path == 'message/group-members':
                members = [dict(user_id=uid, nickname=nickname, appid=bot.appid)
                           for uid, nickname in bot.names.items() if (gid, uid) not in bot.removed]
                if gid == 'G1000015':
                    # Put the owner and admin beyond the first 50 rows.
                    members[1:1] = [dict(user_id=f'visitor{i}', nickname=f'群友{i}', appid=bot.appid, member_role='member')
                                    for i in range(55)]
                return ok({'members': members})
            return ok({'announces': [{'type': 'notice', 'content': '已取消注册门禁，无需 QQ 进群即可进行交流。'}], 'next_cursor': ''})
        # Control the log flush independently from SSE, including a duplicate delivery.
        if path == 'message/send' and body.get('content') in ('实时预览测试', '实时聊天测试', '提交推送记录'):
            key = ('group', body['chat_id'])
            if body['content'] == '提交推送记录':
                bot.messages[key].extend(pending_messages)
                pending_messages.clear()
                return ok()
            bot.add(*key, body['content'], False)
            row = bot.messages[key].pop()
            row['raw_user_id'] = 'member+0/4'
            pending_messages.append(row)
            data = dict(log_type='message', appid=bot.appid, group_id=key[1], direction='receive',
                        raw_user_id=row['raw_user_id'],
                        user_id=row['user_id'], message_id=row['message_id'], timestamp=row['timestamp'], content=row['content'])
            if body['content'] == '实时聊天测试':
                # An older station kept just the first image in the compact log.
                base = 'https://multimedia.nt.qq.com.cn/download?appid=1407&fileid='
                first, second = (base + key + '&rkey=test%2Bkey%3D&spec=0' for key in ('album1', 'album2'))
                data['content'] = row['content'] = row['content'] + '<' + first + '>'
                data['raw_message'] = row['raw_message'] = json.dumps({'d': {'attachments': [
                    {'content_type': 'image/jpeg', 'url': first.replace('&', '&amp;')},
                    {'content_type': 'video/mp4', 'url': base + 'ignored'},
                    None, {'content_type': 'image/png', 'url': 'https://example.org/ignored.png'},
                    {'content_type': 'image/jpeg', 'url': second},
                    {'content_type': 'file', 'filename': 'album.zip', 'size': 23,
                     'url': 'https://njc-download.ftn.qq.com/ftn_handler/album?fname=album.zip'},
                ]}})
            events = [dict(data, appid='999999', content='其他机器人推送'), data, data]
            if body['content'] == '实时预览测试':
                bot.add(*key, '自动引用回复', True)
                reply = bot.messages[key].pop()
                reply.update(source='', reference=dict(id=row['message_id'], author='', text=''))
                pending_messages.append(reply)
                events.append(dict(data, is_bot=True, direction='send', user_id='', message_id=reply['message_id'],
                                   content=reply['content'], timestamp=reply['timestamp'],
                                   raw_message=json.dumps({'message_reference': {'message_id': row['message_id']}})))
            for feed in message_feeds.get(token, ()):
                for item in events:
                    feed.put_nowait(dict(type='new_log', data=item))
            return ok()
        if path == 'message/send' and body.get('content') in ('本地回显测试', '仅私聊可见'):
            # Plain text and Markdown use the framework's proactive sender. The
            # push can precede the HTTP acknowledgement or follow it, before the log flush.
            key = body['chat_type'], body['chat_id']
            private = key[0] == 'user'
            other = None
            if not private and not any(r['content'] == '其他设备发出的消息' for r in bot.messages[key]):
                bot.add(*key, '其他设备发出的消息', True)
                other = bot.messages[key][-1]
                other['visible_after'] = monotonic()+1.4
            response = bot.conversation('send', body)
            row = bot.messages[key][-1]
            row['source'] = ''
            data = dict(log_type='message', appid=bot.appid, is_bot=True, direction='send', plugin_name='proactive',
                        user_id=key[1] if private else '', group_id='' if private else key[1],
                        message_id='' if private else row['message_id'], timestamp=row['timestamp'], content=row['content'])
            for feed in message_feeds.get(token, ()):
                if other:
                    feed.put_nowait(dict(type='new_log', data=dict(data, plugin_name='WebPanel', source='web_panel',
                                      message_id=other['message_id'], timestamp=other['timestamp'], content=other['content'])))
                event = dict(type='new_log', data=data)
                if private:
                    asyncio.get_running_loop().call_later(0.15, feed.put_nowait, event)
                else:
                    feed.put_nowait(event)
            if not private:
                await asyncio.sleep(0.35)
            return response
        if path == 'message/send' and body.get('content') == '图片回显测试':
            await asyncio.sleep(0.35)
        if path=='message/send' and body.get('content')=='测试发送失败':
            return error('本地测试拒绝发送')
        return bot.conversation(path.split('/')[-1], body)

    app = web.Application(client_max_size=20 * 1024 * 1024)
    app.router.add_get('/link-test', link_test)
    app.router.add_get('/link-test/next', link_test)
    # Both mounts share this site's sessions and data, as behind a prefix-stripping reverse proxy.
    for prefix in ('', '/lab'):
        app.router.add_get(prefix + '/web', spa)
        app.router.add_get(prefix + '/web/{path:.*}', spa)
        app.router.add_get(prefix + '/ws/panel', panel)
        app.router.add_post(prefix + '/api/auth/login', login)
        app.router.add_get(prefix + '/api/media/{filename}', panel)
        if starrail is not None:
            app.router.add_get(prefix + '/api/ext/starrail/settings', panel)
            app.router.add_post(prefix + '/api/ext/starrail/editor', panel)
            app.router.add_post(prefix + '/api/ext/starrail/action', panel)
        for path in ('bots', 'auth/check', 'database/list', 'logs/recent', 'sse/panel', 'ext/fixture/settings', *documents,
                     *(f'statistics/{key}' for key in overview), *wrapped, *(key for key in readonly if key != 'openapi/v2/status')):
            app.router.add_get(prefix + '/api/' + path, panel)
        for path in ('auth/logout', 'database/query', 'message/nicknames', 'message/chats', 'message/history', 'message/send',
                     'message/group-members', 'message/group-announces', 'openapi/v2/status',
                     'plugins/config-files','config-file/read','market/detail','market/preview',
                     'message/nickname', 'message/recall', 'message/group-roles', 'message/group-member/mute',
                     'message/group-member/unmute', 'message/group-member/remove',
                     'message/group-member/blacklist', 'message/group-member/unblacklist', 'message/group-blacklist',
                     'message/user-groups', 'message/remarks', 'message/remarks/delete', 'message/group-info/refresh',
                     'message/group-info/auto-refresh', 'ext/fixture/echo', 'ext/fixture/image'):
            app.router.add_post(prefix + '/api/' + path, panel)
    return app


async def main():
    runners = []
    starrail = starrail_html() if '--starrail' in sys.argv else None
    try:
        for i, port in enumerate((15200, 15201)):
            runner = web.AppRunner(site(i, starrail))
            await runner.setup()
            runners.append(runner)
            await web.TCPSite(runner, '127.0.0.1', port).start()
            print(f'ElainaBot fixture at http://127.0.0.1:{port}', flush=True)
        if '--managed' in sys.argv:
            # Exit when test.ps1 closes its pipe, even if the runner was interrupted.
            await asyncio.to_thread(sys.stdin.readline)
        else:
            await asyncio.Event().wait()
    finally:
        for runner in runners:
            await runner.cleanup()


if __name__ == '__main__':
    with suppress(KeyboardInterrupt):
        asyncio.run(main())
