# 按钮、订阅与菜单

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[完整示例](#让按钮触发回复) · [按钮字段](#按钮字段) · [订阅消息](#订阅消息) · [自定义菜单与指令面板](#自定义菜单与指令面板)

只想让用户点一下就发送一条单聊指令，可以先用[单聊自动建议](messages.md#单聊自动建议)。要在后台处理点击，可以给按钮设置 `type=1` 并监听交互事件。

## 让按钮触发回复

**完整示例 · `plugins/button_demo/main.py`**。私聊发送 `状态面板`，应收到一个「查看状态」按钮。点击后应收到「状态正常」。直接发送 `demo_status` 不会触发回调。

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

第一个处理器发送按钮，第二个处理器接收点击。`text` 是用户看到的文字，`data` 会成为回调的 `event.content`。修改 `data` 时，同步修改第二个处理器的匹配规则。

`event.set_callback_code(0)` 立即确认点击，`await event.reply(...)` 发送聊天消息。框架默认在 2 秒或分发结束时返回回调码 `0`。确需等待较长处理时，可先调用 `event.set_ack_timeout(seconds)`。通常不需要旧式 `await event.ack_interaction(...)` REST 应答。

机器人开启「回调事件需显式订阅」时，每个接收按钮的处理器都要在 `event_types` 里声明 `INTERACTION_CREATE`。若同一入口还需处理普通消息，从 `core.message.event` 导入 `MESSAGE_TYPES` 和 `INTERACTION_CREATE`，再用 `event_types=MESSAGE_TYPES | {INTERACTION_CREATE}`。无人匹配时框架仍会发送默认确认。

## 按钮字段

本节都是**异步处理器内的片段**。按钮按行排列，外层列表是整块键盘，内层每个列表是一行。下例在一行内放入跳转、回调和输入三种按钮。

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

将按钮的 `group_id` 设为相同值即可启用互斥。这里的 `group_id` 是按钮分组名。要处理投票，再按上例为 `vote_up` 和 `vote_down` 注册回调。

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
| `group_id` | 无 | 相同值的按钮由客户端互斥，框架自动写入最终按钮根级 |

框架依次检查 `permission`、`role`、`list` 和 `admin`，采用首个生效的权限设置。默认允许所有人。平台原生 `action`、`render_data`、`subscribe_data`、`click_limit`、`unsupport_tips` 和 `anchor` 也可直接传入。客户端互斥不代替服务端业务校验。

设置整组按钮字号时，复用上面定义的 `buttons`，以下两种写法任选其一。

```python
await event.reply(
    '小按钮',
    msg_type=2,
    buttons=buttons,
    button_font_size='small',  # small / middle / large
)

await event.reply(
    '自定义小按钮样式',
    msg_type=2,
    buttons={'rows': buttons, 'style': {'font_size': 'small'}},
)
```

## 订阅消息

### 1. 发送订阅按钮

以下片段放在群消息处理器内。把 `template_id` 换成当前机器人的有效模板 ID。订阅按钮必须附加在 Markdown 消息上。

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

状态变化会产生 `SUBSCRIBE_MESSAGE_STATUS` 事件，结果位于 `event.subscribe_results`。框架会自动记录目标、模板和 `subscribe_id`。

在 `bot.yaml` 的对应机器人下，将平台的单次授权模板 ID 填入 `subscribe.once_template_ids` 列表。例如 `once_template_ids: ["102134274_1749040268"]`，引号可避免 YAML 将数字间的下划线当作分隔符。框架会同步修正这些模板已有记录的类型，保留授权状态。其余模板沿用该目标已有的授权类型，首次入库时默认为永久。插件也可在处理同一通知时调用 `subscribe_record(..., once_template_ids=[...])` 补充单次类型。

### 3. 使用授权发送通知

下面的片段放在另一个负责发日报的异步群聊处理器内，使用同一个模板 ID。没有授权记录或缺少 `subscribe_id` 时跳过发送。省略 `subscribe_id` 会被当作普通主动消息处理。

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

以下是配置管理片段，建议放在仅主人可用的异步指令中。自定义菜单仅在单聊窗口生效。**更新会覆盖完整配置**，先查询并保存现有菜单，确认需要替换后再执行写操作。

```python
menu, error = await event.sender.get_global_menu(return_error=True)
```

只需要查询时到这里为止。下面的片段会把菜单替换成两个选项。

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

指令面板支持 `c2c`、`group`、`channel`、`dm`。下面的片段在群聊里执行，给当前群创建指令入口。还要在插件中注册相应的命令处理器，点击后才有功能。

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

以下片段给已有面板添加一个群。请将 `panel_id` 和 `group_openid` 换成目标面板 ID 和群 OpenID。

```python
ok, response = await event.sender.update_panel_targets(
    panel_id,
    'add',  # add 添加，del 移除
    group_openids=['group_openid'],
)
```

查询方法默认失败返回 `None`。需要错误详情时传 `return_error=True`。写操作
统一返回 `(ok, response)`。
