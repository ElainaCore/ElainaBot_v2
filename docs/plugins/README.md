# ElainaBot v2 插件开发文档

[开发文档](../README.md) · [AI 开发指南](../AI.md) · [按功能查 API](#按功能查阅) · [排查问题](troubleshooting.md) · [参考已有插件](#参考实现)

## 第一步 让机器人回复「你好」

[启动框架](../../README.md)并确认机器人在线。在项目根目录新建 `plugins/hello/main.py`，用 UTF-8 保存以下代码。

```python
from core.message.event import MESSAGE_TYPES
from core.plugin.decorators import handler


@handler(r'^你好$', name='打招呼', event_types=MESSAGE_TYPES)
async def say_hello(event, match):
    await event.reply('你好！', msg_type=0)
```

1. 在 Web 面板刷新「插件」列表，启用 `hello`。确认加载了 **1 个处理器**。若已开启却显示「未加载」，关闭再开启。
2. 私聊发送 `你好`，应收到 `你好！`。群里测试时先 @ 机器人。
3. 把回复改为 `'收到！'` 并保存。日志出现 `插件热重载: hello` 后，再发 `你好` 验证新回复。

热重载只监视已加载目录的 Python 文件。修改配置或资源后，在面板点击「重载插件」。[加载规则](structure.md#加载规则) · [排查问题](troubleshooting.md#按现象排查)

### 这几行代码做了什么

| 代码 | 作用 |
| --- | --- |
| `@handler(...)` | 把紧跟着的函数登记为处理器。`name` 是面板里的名称 |
| `r'^你好$'` | 指令的匹配规则。`^` 表示开头，`$` 表示结尾，所以「你好呀」不会命中 |
| `event_types=MESSAGE_TYPES` | 只接收[普通消息](events.md#消息内容与交互事件) |
| `async def say_hello(event, match)` | 框架在命中时调用这个异步函数。`event` 是本次事件，`match` 是匹配结果 |
| `await event.reply(...)` | 等待框架回复当前会话。`msg_type=0` 指定纯文本 |

## 第二步 给指令加一个参数

把以下代码追加到 `plugins/hello/main.py` 末尾。

```python
@handler(r'^问候(?:\s+(.+))?$', name='问候朋友', event_types=MESSAGE_TYPES)
async def greet_friend(event, match):
    name = match.group(1)
    if not name:
        await event.reply('请在问候后加上名字，例如「问候 小明」。', msg_type=0)
        return
    if len(name) > 12 or '\n' in name:
        await event.reply('请用一行写下名字，最多 12 个字。', msg_type=0)
        return
    await event.reply(f'你好，{name}！', msg_type=0)
```

保存后应有 **2 个处理器**。

| 发送内容 | 预期回复 |
| --- | --- |
| `问候 小明` | 你好，小明！ |
| `问候` | 请在问候后加上名字，例如「问候 小明」。 |
| `问候 1234567890123` | 请用一行写下名字，最多 12 个字。 |
| `问候小明` | 不匹配，名字前需要空白 |

### 怎样读懂这条匹配规则

在 `r'^问候(?:\s+(.+))?$'` 中，`\s+` 匹配空白，`(.+)` 捕获名字。外层 `(?:…)?` 允许省略整个参数。

发送 `问候 小明` 时，`match.group(1)` 返回 `'小明'`。只发 `问候` 时返回 `None`。[更多正则示例](events.md#常用正则)

## 第三步 把接口示例用到自己的指令里

可选练习。在同一文件末尾追加[单聊自动建议](messages.md#单聊自动建议)，让用户点选前两条指令。

```python
@handler(r'^问候菜单$', event_types=['C2C_MESSAGE_CREATE'])
async def show_greetings(event, match):
    await event.reply(
        '想试哪条指令？',
        msg_type=0,
        suggest_prompt=['你好', '问候 小明'],
    )
```

私聊发送 `问候菜单`，点击「问候 小明」，第二步的处理器就会回复「你好，小明！」。如果你改过触发词，记得同步修改建议文字。

## 什么时候拆分文件

少量指令用一个文件即可。多条指令共用设置时，参考[拆分问候插件](structure.md#把问候插件拆成三个文件)。

## 按功能查阅

完整示例按标注路径保存。带 `await` 的片段放在 `async def` 内。网址、OpenID 和模板 ID 换成实际值。

| 我想做什么 | 去哪里看 |
| --- | --- |
| 拆分文件、写配置、加载资源、启动和停止定时任务 | [插件结构](structure.md) · [配置与数据](structure.md#插件上下文) · [生命周期钩子](structure.md#生命周期钩子) |
| 监听事件、限定场景和权限、处理指令冲突 | [处理器参数](events.md#处理器参数) · [事件类型](events.md#事件类型) · [Event 字段](events.md#event-字段) · [匹配顺序](events.md#匹配顺序) |
| 回复文字、图片、语音、文件，引用或撤回消息 | [消息 API](messages.md) · [Markdown 图片素材](messages.md#markdown-图片素材) · [引用与撤回](messages.md#引用与撤回) |
| 给单聊加建议、分段回复、定时推送 | [单聊自动建议](messages.md#单聊自动建议) · [私聊流式消息](messages.md#私聊流式消息) · [主动消息](messages.md#主动消息) |
| 做可点击的按钮、订阅通知、设置菜单 | [按钮与回调](interactions.md) · [订阅消息](interactions.md#订阅消息) · [菜单与指令面板](interactions.md#自定义菜单与指令面板) |
| 查群资料、审批入群、移除成员、禁言 | [群管理 API](groups.md) · [入群申请](groups.md#入群申请事件) · [群成员管理](groups.md#群成员管理) · [群禁言](groups.md#群禁言) |
| 给 Web 面板加页面、注册 HTTP 路由、调用图床 | [Web 面板扩展](extensions.md) · [图床与模块](extensions.md#图床模块) |
| 查加载失败、没有回复、重复回复或平台错误 | [调试与排错](troubleshooting.md) · [发送失败与重试](troubleshooting.md#发送失败与重试) · [错误码速查表](../reference/qq-api-errors.json) |

## 参考实现

- [示例插件](../../plugins/alone/示例插件.py)包括媒体、按钮、群管理和 Web 页面。部分命令只限主人。
- [系统插件](../../plugins/system/main.py)演示多文件注册和生命周期钩子。
- [机器人配置示例](../../config/bot.example.yaml)包含主人、消息格式、未 @ 消息和订阅设置。
