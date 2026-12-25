# ElainaBot v2 插件开发文档

用一个 Python 文件，让机器人先回复「你好」，再学会按名字问候朋友。只要框架已经能运行，就不用额外安装依赖。

[开发文档](../README.md) · [AI 开发指南](../AI.md) · [按功能查 API](#按功能查阅) · [排查问题](troubleshooting.md) · [参考已有插件](#参考实现)

## 第一步 让机器人回复「你好」

先按 [README](../../README.md) 配好机器人，确认它能上线。下文的路径都从项目根目录算起，也就是能看到 `main.py` 和 `plugins/` 的那一层。

在 `plugins` 下新建 `hello` 文件夹，再在里面新建 **`main.py`**，用 UTF-8 保存以下完整代码。最终路径是 `plugins/hello/main.py`。项目根目录原来的 `main.py` 保持不动。

```python
from core.message.event import MESSAGE_TYPES
from core.plugin.decorators import handler


@handler(r'^你好$', name='打招呼', event_types=MESSAGE_TYPES)
async def say_hello(event, match):
    await event.reply('你好！', msg_type=0)
```

**加载插件并测试**

1. **首次加载**。框架会导入插件文件，无需单独运行它。
   - 如果框架还没启动，在项目根目录运行 `python main.py`。
   - 如果框架已经在运行，刷新 Web 面板的「插件」列表，找到 `hello`。显示「未加载」时，打开插件开关。若开关已经打开，关掉再打开即可加载。也可以重启框架。
2. **发一条消息**。确认 `hello` 已启用，加载结果为 **1 个处理器**。私聊机器人发送 `你好`，应收到 `你好！`。在群里测试时，先通过 QQ 的 @ 功能选中机器人，再发 `你好`。
3. **试试热重载**。把代码里的 `'你好！'` 改成 `'收到！'`，保存并等日志出现 `插件热重载: hello`，再次发送 `你好`。看到新回复就说明改动生效了。

> 文件监视器约每 2 秒检查一次**已加载目录**中的 Python 文件。新建目录需要首次加载。修改已加载插件的配置或资源后，可在面板点击「重载插件」。遇到问题可按[现象排查](troubleshooting.md#按现象排查)。

### 这几行代码做了什么

| 代码 | 作用 |
| --- | --- |
| `from … import …` | 从框架引入要用的名字，放在文件开头 |
| `@handler(...)` | 把紧跟着的函数登记为处理器。`name` 是面板里的名称 |
| `r'^你好$'` | 指令的匹配规则。`^` 表示开头，`$` 表示结尾，所以「你好呀」不会命中 |
| `event_types=MESSAGE_TYPES` | 只接收普通消息，跳过戳一戳、按钮回调、入群通知等事件 |
| `async def say_hello(event, match)` | 框架在命中时调用这个异步函数。`event` 是本次事件，`match` 是匹配结果 |
| `await event.reply(...)` | 等待框架回复当前会话。`msg_type=0` 指定纯文本 |

想改成「早安」指令，只需把 `r'^你好$'` 改成 `r'^早安$'`，再改回复文字。函数名和面板名称都不会改变触发词。

## 第二步 给指令加一个参数

保留第一步的代码，把下面这段**追加到同一个文件末尾**。`@handler` 从行首写起，函数体每层缩进 4 个空格。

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

保存后应有 **2 个处理器**。逐条发送下面的消息，观察这个插件的回复。

| 发送内容 | 预期结果 | 验证了什么 |
| --- | --- | --- |
| `问候 小明` | 你好，小明！ | 能从指令中取出名字 |
| `问候` | 请在问候后加上名字，例如「问候 小明」。 | 漏填名字时给出提示，`return` 结束本次函数 |
| `问候 1234567890123` | 请用一行写下名字，最多 12 个字。 | 示例自己限制了名字长度 |
| `问候小明` | 这个处理器不回复 | 指令和名字之间需要空白 |
| `你好` | 第一步设置的回复 | 旧指令仍然可用 |

### 怎样读懂这条匹配规则

以 `问候 小明` 为例，按顺序看 `r'^问候(?:\s+(.+))?$'` 里的几个部分。

- `\s+` 匹配「问候」和「小明」之间的一个或多个空白。
- `(.+)` 记下后面的文字，`match.group(1)` 取出「小明」。
- 外层 `(?:…)?` 允许省略「空白和名字」。只发「问候」也会进入函数，这时 `name` 是 `None`。

最后，`f'你好，{name}！'` 把名字填进回复。想再加一个参数，可以参考[常用正则](events.md#常用正则)。

## 第三步 把接口示例用到自己的指令里

在[消息 API](messages.md#单聊自动建议)中，`suggest_prompt` 可以让用户点击建议，直接发出下一条消息。要把这种片段放进插件，先确定适用场景，再把调用放进处理器。例如下面这段只在 QQ 单聊使用。

**可选练习**。把下面的代码追加到 `plugins/hello/main.py` 末尾，保留前两条指令。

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

少量指令放在一个文件里就够了。想让多条命令共用设置时，可以跟着[把问候插件拆成三个文件](structure.md#把问候插件拆成三个文件)继续做。

| 要改的内容 | 建议位置 | 例子 |
| --- | --- | --- |
| 插件名称、版本、加载哪些命令 | `main.py` | 引入 `commands.py` |
| 谁能触发、怎么取参数、回复到哪里 | `commands.py` | `@handler`、`event.reply()` |
| 不依赖 QQ 的计算和判断 | `greeting.py` | 检查名字长度、生成回复文字 |
| 使用者可修改的设置 | `data/config.yaml` | 问候语，首次加载时由代码生成 |

## 按功能查阅

每篇的「完整示例」都标明了文件路径。标为「片段」的代码按说明放在文件顶部或已有函数内，带 `await` 的语句要写在 `async def` 内。示例中的网址、OpenID 和模板 ID 要换成自己的值。

| 我想做什么 | 去哪里看 |
| --- | --- |
| 拆分文件、写配置、加载资源、启动和停止定时任务 | [插件结构](structure.md) · [配置与数据](structure.md#插件上下文) · [生命周期钩子](structure.md#生命周期钩子) |
| 限定群聊或主人、获取用户信息、处理指令冲突 | [处理器参数](events.md#处理器参数) · [事件类型](events.md#事件类型) · [Event 字段](events.md#event-字段) · [匹配顺序](events.md#匹配顺序) |
| 在单聊、群 @ 和群全量模式下回应戳一戳 | [用 `@on_nudge()` 接收独立事件](events.md#戳一戳) |
| 回复文字、图片、语音、文件，引用或撤回消息 | [消息 API](messages.md) · [Markdown 图片素材](messages.md#markdown-图片素材) · [引用与撤回](messages.md#引用与撤回) |
| 给单聊加建议、分段回复、定时推送 | [单聊自动建议](messages.md#单聊自动建议) · [私聊流式消息](messages.md#私聊流式消息) · [主动消息](messages.md#主动消息) |
| 做可点击的按钮、订阅通知、设置菜单 | [按钮与回调](interactions.md) · [订阅消息](interactions.md#订阅消息) · [菜单与指令面板](interactions.md#自定义菜单与指令面板) |
| 查群资料、审批入群、移除成员、禁言 | [群管理 API](groups.md) · [入群申请](groups.md#入群申请事件) · [群成员管理](groups.md#群成员管理) · [群禁言](groups.md#群禁言) |
| 给 Web 面板加页面、注册 HTTP 路由、调用图床 | [Web 面板扩展](extensions.md) · [图床与模块](extensions.md#图床模块) |
| 查加载失败、没有回复、重复回复或平台错误 | [调试与排错](troubleshooting.md) · [发送失败与重试](troubleshooting.md#发送失败与重试) · [错误码速查表](../reference/qq-api-errors.json) |

## 参考实现

- [示例插件](../../plugins/alone/示例插件.py) 展示媒体、按钮、流式回复、群管理和 Web 页面。许多测试命令设有 `owner_only=True`，测试前先检查当前机器人的主人配置。
- [系统插件入口](../../plugins/system/main.py) 展示如何按顺序导入多个子模块并注册加载、卸载钩子。
- [机器人配置示例](../../config/bot.example.yaml) 列出了主人、消息格式、未 @ 消息和订阅设置。
