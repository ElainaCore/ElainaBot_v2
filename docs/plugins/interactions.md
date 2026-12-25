# 按钮、订阅与菜单

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[完整示例](#让按钮触发回复) · [按钮字段](#按钮字段) · [订阅消息](#订阅消息) · [自定义菜单与指令面板](#自定义菜单与指令面板)

单聊中点选文字发指令，用[自动建议](messages.md#单聊自动建议)。要在后台处理点击，用 `type=1` 回调按钮。

## 让按钮触发回复

私聊发送 `状态面板`，点击「查看状态」后应收到「状态正常」。直接发送 `demo_status` 不触发回调。

**完整示例 · `plugins/button_demo/main.py`**

```python
from core.message.event import C2C_MESSAGE_CREATE, INTERACTION_CREATE
from core.plugin.decorators import handler


@handler(r'^状态面板$', event_types=[C2C_MESSAGE_CREATE])
async def show_panel(event, match):
    buttons = [[{'text': '查看状态', 'type': 1, 'data': 'demo_status'}]]
    await event.reply('请选择操作', msg_type=2, buttons=buttons)


@handler(r'^demo_status$', event_types=[INTERACTION_CREATE])
async def on_query_status(event, match):
    event.set_callback_code(0)
    await event.reply('状态正常', msg_type=0)
```

按钮的 `data` 会成为回调的 `event.content`。回调正则应匹配 `data`。

| 需求 | 写法 |
| --- | --- |
| 只处理回调 | `event_types=[INTERACTION_CREATE]` |
| 同时处理普通消息 | `event_types=MESSAGE_TYPES \| {INTERACTION_CREATE}` |
| 立即确认点击 | `event.set_callback_code(0)`。聊天消息另用 `await event.reply(...)` 发送 |
| 延长确认时间 | `event.set_ack_timeout(seconds)`。默认在分发结束或满 2 秒时确认 |

开启「机器人配置 → 消息处理 → 回调事件需显式订阅」后，处理器必须声明 `INTERACTION_CREATE`。配置键 `message.interaction_explicit_only` 默认关闭。

## 按钮字段

`buttons` 是二维列表，每个内层列表是一行。下例依次放置跳转、回调和输入按钮。

```python
buttons = [
    [
        {'text': '打开官网', 'link': 'https://example.com'},
        {'text': '查看状态', 'type': 1, 'data': 'demo_status'},
        {'text': '/帮助', 'type': 2, 'data': '/帮助'},
    ],
]

await event.reply('请选择操作', msg_type=2, buttons=buttons)
```

投票按钮用同一 `group_id` 在客户端互斥。服务端仍需校验投票权限和次数。

```python
buttons = [[
    {'text': '赞👍', 'type': 1, 'data': 'vote_up', 'group_id': 'vote'},
    {'text': '踩👎', 'type': 1, 'data': 'vote_down', 'group_id': 'vote'},
]]
await event.reply('请选择', msg_type=2, buttons=buttons)
```

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `id` | 自动编号 | 按整组键盘从 `0` 开始递增，也可显式指定稳定 ID |
| `text` | 空字符串 | 显示文字 |
| `type` | `2` | `0` 跳转、`1` 回调、`2` 输入、`4` 订阅 |
| `data` | 空字符串 | 链接、回调数据或输入内容 |
| `link` | 无 | 链接简写，会覆盖 `type` 和 `data` |
| `show` | `text` | 点击后的显示文字 |
| `style` | `1` | `0` 灰框、`1` 蓝框、`2` 黑框、`3` 红字、`4` 蓝底 |
| `enter` | `False` | 设为 `True` 后点击直接发送。若还开启 `message.button_enter_to_send`，`type=2` 会转成回调，也遵循显式订阅设置 |
| `reply` | `False` | 点击后作为引用回复发送 |
| `limit` | 无 | 点击次数限制 |
| `tips` | 无 | 客户端不支持时的提示 |
| `modal` | 无 | 二次确认内容，可传字符串或字典 |
| `subscribe` | 无 | 订阅模板 ID、ID 列表或原生订阅字典 |
| `group_id` | 无 | 互斥分组名，写入按钮根级 |

- 权限按 `permission`、`role`、`list`、`admin` 顺序取首个生效值，默认允许所有人。
- 原生字段支持 `action`、`render_data`、`subscribe_data`、`click_limit`、`unsupport_tips` 和 `anchor`。
- 整组字号可选 `small`、`middle`、`large`。下列写法任选其一。

```python
await event.reply('小按钮', msg_type=2, buttons=buttons, button_font_size='small')

keyboard = {'rows': buttons, 'style': {'font_size': 'small'}}
await event.reply('小按钮', msg_type=2, buttons=keyboard)
```

## 订阅消息

### 1. 发送订阅按钮

订阅按钮需附在 Markdown 消息上。以下群聊示例中的 `template_id` 换成当前机器人的模板 ID。

```python
template_id = '102134274_1749040268'
buttons = [[{
    'id': 'subscribe_report',
    'text': '订阅日报',
    'show': '已订阅',
    'subscribe': template_id,
    'modal': {
        'content': '确认订阅日报？',
        'confirm_text': '确认',
        'cancel_text': '取消',
    },
}]]

await event.reply('日报订阅', buttons=buttons, msg_type=2)
```

### 2. 等待平台确认授权

`SUBSCRIBE_MESSAGE_STATUS` 的授权结果在 `event.subscribe_results`。框架自动记录目标、模板和 `subscribe_id`。

单次授权模板写在 `config/bot.yaml` 对应机器人的 `subscribe` 下。ID 加引号以保留下划线。

```yaml
subscribe:
  once_template_ids: ["102134274_1749040268"]
```

- 列出的模板会同步更新已有记录的类型，保留授权状态。也可在处理通知时调用 `subscribe_record(..., once_template_ids=[...])`。
- 其他模板沿用已有类型，首次记录默认为永久授权。

### 3. 使用授权发送通知

发送前按群和模板查询授权。**缺少 `subscribe_id` 时跳过发送**，否则会变成普通主动消息。成功后只消费本次使用的单次授权。

```python
import asyncio

from core.application import get_app

template_id = '102134274_1749040268'
group_id = event.group_id
app = get_app()
bot = app.get_bot(event.appid) if app else None
if not group_id or not bot or not bot.log_service:
    return
records = await asyncio.to_thread(bot.log_service.subscribe_get_by_target, group_id)
record = next(
    (item for item in records if item['template_id'] == template_id),
    None,
)

if record and record.get('subscribe_id'):
    ok, data, payload = await event.send_to_group(
        group_id,
        '日报已生成',
        subscribe_id=record['subscribe_id'],
    )
    if ok and record['sub_type'] == 'once':
        await bot.log_service.subscribe_consume(template_id, group_id, record['subscribe_id'])
```

## 自定义菜单与指令面板

菜单仅在单聊生效。建议用 `owner_only=True` 限制操作。**更新会覆盖整个菜单**，先查询并保存现有配置。

```python
menu, error = await event.sender.get_global_menu(return_error=True)
```

以下调用将菜单替换为「帮助」和「官网」。

```python
ok, response = await event.sender.update_global_menu({
    'items': [
        {'type': 'send_message', 'name': '帮助', 'send_message': '/help'},
        {'type': 'link', 'name': '官网', 'link': 'https://example.com'},
    ],
})
```

### 菜单字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `items` | `list[MenuItem]` | 一级菜单，最多 10 项 |
| `MenuItem.name` | `str` | 按钮名称，最多 10 个字符 |
| `MenuItem.type` | `str` | `send_message`、`link`、`switch` 或 `menu` |
| `send_message` | `str` | `send_message` 类型填入聊天框的内容 |
| `link` | `str` | `link` 类型的 HTTPS 地址 |
| `switch` | `dict` | `{'switch_id': str, 'default': bool}` |
| `sub_menu_items` | `list[SubMenuItem]` | `menu` 类型的子菜单，最多 5 项 |
| `SubMenuItem` | `dict` | 支持 `name`、`type`、`send_message`、`link`，不可继续嵌套 |

### 菜单方法

| 方法 | 参数 | 返回值 |
| --- | --- | --- |
| `get_global_menu(*, return_error=False)` | `return_error=True` 可取得错误详情 | 数据或 `None`，详细模式为 `(data, error)` |
| `update_global_menu(menu=None)` | `menu` 为完整菜单，`None` 清空菜单 | `(ok, response)` |

### 指令面板

为当前群创建 `/签到` 入口。插件仍需注册对应指令。

```python
page = await event.sender.get_panels('group', limit=20)
panel = {
    'items': [
        {'type': 'command', 'name': '/签到', 'desc': '每日签到'},
    ],
    'remark': '群聊常用指令',
}

ok, response = await event.sender.create_panel(
    'group',
    panel,
    target_type='specific',
    group_openids=[event.group_id],
)
```

#### 面板方法

| 方法 | 参数 | 返回值 |
| --- | --- | --- |
| `get_panels(scope, *, cursor='', limit=20, return_error=False)` | `scope` 必填，`limit` 最大 50 | 分页数据或错误元组 |
| `create_panel(scope, panel, *, target_type='all', ...)` | 指定范围时传 `user_openids` 或 `group_openids` | `(ok, response)` |
| `get_panel(panel_id, *, return_error=False)` | `panel_id` 必填 | 详情或错误元组 |
| `update_panel(panel_id, panel)` | 覆盖 `items` 和 `remark` | `(ok, response)` |
| `delete_panel(panel_id)` | `panel_id` 必填 | `(ok, response)` |
| `update_panel_targets(panel_id, op, ...)` | `op` 为 `add` 或 `del` | `(ok, response)` |

#### 面板与指令项字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `panel.items` | `list[PanelItem]` | 面板元素，最多 20 项 |
| `panel.remark` | `str` | 开发者备注，最多 255 个字符，不展示给用户 |
| `PanelItem.type` | `str` | `command` 指令或 `link` 链接 |
| `PanelItem.name` | `str` | 名称，指令类型点击后会填入聊天框 |
| `PanelItem.desc` | `str` | 展示说明，最多 30 个字符 |
| `PanelItem.only_admin` | `bool` | 是否仅群或频道管理员可用 |
| `PanelItem.link` | `str` | 仅 `link` 类型使用 |

#### 指定可见范围

| 参数 | 说明 |
| --- | --- |
| `scope` | `c2c` 单聊、`group` 群聊、`channel` 文字子频道、`dm` 频道私信 |
| `target_type` | `all` 全局，`specific` 指定对象，仅支持 `c2c` 和 `group` |
| `user_openids` | 单聊指定用户列表，单次最多 20 个 |
| `group_openids` | 群聊指定群列表，单次最多 20 个 |

给已有面板添加一个群。

```python
ok, response = await event.sender.update_panel_targets(
    panel_id,
    'add',  # add 添加，del 移除
    group_openids=['group_openid'],
)
```

查询失败默认返回 `None`，传 `return_error=True` 可取错误详情。
