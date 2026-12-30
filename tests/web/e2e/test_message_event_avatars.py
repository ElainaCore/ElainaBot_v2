"""聊天记录和实时事件使用同一位成员的头像，头像加载失败时仍可查看群聊。"""

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.e2e


async def test_group_event_avatars(e2e_client, auth_cookies):
    playwright = pytest.importorskip('playwright.async_api')
    origin = str(e2e_client.make_url('/'))
    errors, sockets, queries, sends = [], [], [], []
    user = dict(appid='bot', group_id='group', user_id='member+1/2', nickname='小花', timestamp='2026-12-25 15:35:00')
    avatar = 'https://q.qlogo.cn/qqapp/bot/member%2B1%2F2/0'
    swapped = dict(user, user_id='union', raw_user_id=user['user_id'])
    nudge = dict(swapped, id=3, message_id='nudge', nudge=dict(from_name='小花', to_name='伊蕾娜', action='戳一戳', is_you=True))
    history = [
        dict(user, id='lc_1', event_type='member_add'),
        dict(user, id='lc_2', user_id='failed', nickname='🐾小白', event_type='member_remove'),
        nudge,
        dict(swapped, id=4, message_id='incoming', content='有人在吗？', is_self=False),
        dict(user, id=5, message_id='outgoing', content='收到', is_self=True),
    ]
    lifecycle = [
        dict(user, type='group_join_request'),
        dict(user, type='group_bot_permission_change', user_id=''),
    ]

    async def respond(route):
        url = urlsplit(route.request.url)
        if url.netloc == 'q.qlogo.cn' and url.path != '/qqapp/bot/failed/0':
            return await route.fulfill(content_type='image/svg+xml', body=(
                '<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48">'
                '<rect width="48" height="48" fill="#bcd7fa"/><circle cx="24" cy="18" r="10" fill="#395fa9"/>'
                '<circle cx="24" cy="47" r="17" fill="#395fa9"/></svg>'
            ))
        if url.netloc != urlsplit(origin).netloc:
            return await route.abort()
        if not url.path.startswith('/api/'):
            return await route.continue_()
        if url.path == '/api/message/user-groups':
            queries.append(route.request.post_data_json)
        if url.path == '/api/message/send':
            sends.append(route.request)
        chat = dict(appid='bot', chat_id='group', group_name='机器人测试群')
        if url.path == '/api/message/chats' and route.request.post_data_json.get('type') == 'user':
            chat = dict(appid='bot', chat_id='union', raw_user_id=user['user_id'], nickname='小花')
        data = {
            '/api/bots': {'bots': [{'appid': 'bot', 'name': '伊蕾娜'}]},
            '/api/message/chats': {'chats': [chat], 'total': 1},
            '/api/message/history': {'messages': history},
            '/api/logs/recent': {'message': [nudge], 'lifecycle': lifecycle},
        }.get(url.path, {})
        await route.fulfill(json={'success': True, 'data': data})

    async with playwright.async_playwright() as engine:
        channel = None
        if not Path(engine.chromium.executable_path).exists():
            if sys.platform != 'win32':
                pytest.skip('Playwright Chromium 未安装')
            channel = 'msedge'
        browser = await engine.chromium.launch(channel=channel)
        try:
            page = await browser.new_page(base_url=origin)
            page.on('pageerror', lambda exc: errors.append(str(exc)))
            await page.context.add_cookies([{'name': name, 'value': value, 'url': origin} for name, value in auth_cookies.items()])
            await page.route('**/*', respond)
            await page.route_web_socket('**/ws/panel', lambda socket: sockets.append(socket))
            await page.goto('/web/messages')
            await page.locator('.chat-select').first.click()
            rows = page.locator('.event-row')
            joined = rows.filter(has_text='加入了群聊').first
            assert await joined.locator('img').get_attribute('src') == avatar
            assert await page.locator('.nudge-notice img').get_attribute('src') == avatar
            await rows.filter(has_text='退出了群聊').locator('.message-avatar').get_by_text('🐾', exact=True).wait_for()
            assert await joined.locator('.event-notice').evaluate('n => n.clientHeight < 42')
            await joined.locator('img').click()
            await page.get_by_text('暂无该用户的群成员记录').wait_for()
            assert queries == [{'user_id': user['user_id'], 'appid': 'bot'}]
            await page.keyboard.press('Escape')

            editor = page.locator('.message-editor')
            sender = page.locator('.timeline-avatar:enabled').first
            assert await sender.locator('img').get_attribute('src') == avatar
            assert await page.locator('.timeline-avatar:disabled').count() == 1
            await editor.fill('你好 ，收到啦')
            await editor.evaluate('input => input.setSelectionRange(3, 3)')
            await sender.click(delay=620)
            mention = f"<@{swapped['user_id']}>"
            assert await editor.input_value() == f'你好 {mention}，收到啦'
            assert await editor.evaluate('input => document.activeElement === input && input.selectionStart') == 3 + len(mention)
            assert len(queries) == 1 and not sends
            await sender.click()
            await page.get_by_text('暂无该用户的群成员记录').wait_for()
            assert len(queries) == 2 and queries[-1]['user_id'] == swapped['user_id']
            await page.keyboard.press('Escape')

            live = dict(swapped, log_type='message', message_id='live', content='实时消息', timestamp='2026-12-25 15:36:00')
            sockets[-1].send(json.dumps({'type': 'new_log', 'data': live}))
            assert await page.locator('.message-row').filter(has_text='实时消息').locator('.timeline-avatar img').get_attribute('src') == avatar
            await page.get_by_role('button', name='私聊', exact=True).click()
            assert await page.locator('.chat-select img').get_attribute('src') == avatar
            await page.locator('.chat-select').first.click()
            assert await page.locator('.conversation-header img').get_attribute('src') == avatar

            await page.set_viewport_size({'width': 375, 'height': 740})
            await page.reload()
            await page.locator('.chat-select').first.click()
            await joined.wait_for()
            await sender.dispatch_event('pointerdown', {'isPrimary': True, 'button': 0, 'pointerType': 'touch'})
            await sender.dispatch_event('pointermove', {'clientY': 28, 'pointerType': 'touch'})
            await page.wait_for_timeout(550)
            await sender.dispatch_event('pointerup', {'pointerType': 'touch'})
            assert await editor.input_value() == ''
            await sender.click(delay=620)
            assert await editor.input_value() == mention
            assert len(queries) == 2 and not sends
            for kind, uid in [('group_member_add', 'new'), ('group_member_del', 'left'), ('group_member_del', '')]:
                live = dict(user, type=kind, user_id=uid, log_type='lifecycle', nickname='名字很长的用户' * 12, timestamp='2026-12-25 15:36:00')
                sockets[-1].send(json.dumps({'type': 'new_log', 'data': live}))
            await rows.nth(4).wait_for()
            for index, uid in [(2, 'new'), (3, 'left')]:
                assert await rows.nth(index).locator('img').get_attribute('src') == f'https://q.qlogo.cn/qqapp/bot/{uid}/0'
            assert await rows.nth(4).locator('img').count() == 0
            assert await rows.nth(4).get_by_role('button').is_disabled()
            assert await page.locator('.event-notice').evaluate_all('nodes => nodes.every(n => n.scrollWidth <= n.clientWidth + 1)')

            scope = '将消息接收范围从「@ 消息及上下文」改为「仅 @ 消息」'
            history[:] = [dict(user, id='lc_3', event_type='group_bot_recv_scope_change', event_id='scope', content=scope)]
            await page.reload()
            await page.locator('.chat-select').first.click()
            notices = rows.locator('.group-change')
            await notices.get_by_text(scope, exact=True).wait_for()
            change = dict(event_type='group_member_role_change', event_id='role', user_id=user['user_id'], content='将机器人设为了管理员')
            state = dict(bot_member_role='admin', is_admin=True)
            live = dict(user, type=change['event_type'], user_id='bot-self', log_type='lifecycle', group_state=state, group_notice=change)
            for gid in ('other', 'group', 'group'):
                sockets[-1].send(json.dumps({'type': 'new_log', 'data': dict(live, group_id=gid)}))
            grant = notices.filter(has_text=change['content'])
            assert await grant.locator('img').get_attribute('src') == avatar
            assert await notices.count() == 2
            assert await notices.evaluate_all('nodes => nodes.every(n => n.scrollWidth <= n.clientWidth + 1)')
            await grant.get_by_role('button').click()
            await page.get_by_text('暂无该用户的群成员记录').wait_for()
            assert queries[-1] == {'user_id': user['user_id'], 'appid': 'bot'}

            await page.goto('/web/logs')
            assert await page.locator('.t-uid img').get_attribute('src') == avatar
            await page.get_by_role('button', name='事件', exact=True).click()
            assert await page.locator('.t-uid img').get_attribute('src') == avatar
            assert await page.locator('.term-line').filter(has_text='管理员权限变更').locator('img').count() == 0
            live = dict(user, type='group_member_role_change', user_id='operator', log_type='lifecycle')
            sockets[-1].send(json.dumps({'type': 'new_log', 'data': live}))
            assert await page.locator('.t-uid img').nth(1).get_attribute('src') == 'https://q.qlogo.cn/qqapp/bot/operator/0'
            assert not errors
        finally:
            await browser.close()
