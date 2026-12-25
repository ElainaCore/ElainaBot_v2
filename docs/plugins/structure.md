# 插件结构、配置与生命周期

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[拆分示例](#把问候插件拆成三个文件) · [加载规则](#加载规则) · [插件元数据](#插件元数据) · [插件上下文](#插件上下文) · [配置下拉框](#配置下拉框) · [机器人配置](#机器人配置) · [生命周期钩子](#生命周期钩子)

## 把问候插件拆成三个文件

沿用[入门教程](README.md)的 `hello` 目录和两条指令。这次让「你好」和「问候 小明」共用一项设置。以后换问候语时，只改一个配置文件就行。

```text
plugins/hello/
├── main.py           # 框架加载这个入口
├── commands.py       # 注册指令、读取参数、发送回复
├── greeting.py       # 检查名字、生成回复
└── data/
    └── config.yaml   # 首次加载下面的代码时生成
```

下面是**三个文件的完整内容**，保留入门教程前两步的功能。建议先建两个新文件，最后替换入口，避免热重载时导入还没写好的文件。如果做了第三步的可选练习，替换前先把 `show_greetings` 连同它的 `@handler` 一起移到 `commands.py` 末尾。

### 1. 新建 `plugins/hello/greeting.py`

这个函数只接收字符串并返回字符串。测试名字过长等情况时，不用连接 QQ。

```python
def make_greeting(greeting: str, name: str | None) -> str:
    if not name:
        return '请在问候后加上名字，例如「问候 小明」。'
    if len(name) > 12 or '\n' in name:
        return '请用一行写下名字，最多 12 个字。'
    return f'{greeting}，{name}！'
```

### 2. 新建 `plugins/hello/commands.py`

开头的 `.greeting` 指同一目录下的 `greeting.py`。两个处理器共用加载时读到的 `settings`。

```python
from core.message.event import MESSAGE_TYPES
from core.plugin.context import ctx
from core.plugin.decorators import handler

from .greeting import make_greeting

settings = ctx.ensure_config({'greeting': '你好'})


@handler(r'^你好$', name='打招呼', event_types=MESSAGE_TYPES)
async def say_hello(event, match):
    await event.reply(f"{settings['greeting']}！", msg_type=0)


@handler(r'^问候(?:\s+(.+))?$', name='问候朋友', event_types=MESSAGE_TYPES)
async def greet_friend(event, match):
    text = make_greeting(settings['greeting'], match.group(1))
    await event.reply(text, msg_type=0)
```

### 3. 替换 `plugins/hello/main.py`

入口导入 `commands` 时，Python 会执行文件里的 `@handler`。旧处理器已经移到 `commands.py`，不需要再在入口里定义一遍。

```python
from . import commands  # noqa: F401

__plugin_meta__ = {
    'name': '问候助手',
    'description': '回复问候，支持指定名字',
    'version': '1.0.0',
}
```

### 4. 验证配置生效

确认重载后有 **2 个处理器**（保留菜单时有 3 个）。打开自动生成的 `plugins/hello/data/config.yaml`，把 `greeting` 的值改成下面这样。

```yaml
greeting: 早上好
```

在面板重载 `hello`。发送 `你好` 应收到「早上好！」。发送 `问候 小明` 应收到「早上好，小明！」。如果回复仍是「你好」，检查修改的是否为这个插件自己的配置文件。

## 加载规则

框架启动时扫描 `plugins/` 的一级子目录。放在 `plugins/` 根目录的 `.py` 不会加载。先按需求选择一种组织方式。

| 适用情况 | 路径示例 | 框架怎样加载 |
| --- | --- | --- |
| 普通插件，独立的小命令 | `plugins/alone/weather.py` | 目录里没有入口时，按文件名顺序加载该层不以 `_` 开头的 `.py` 文件，不递归导入子目录 |
| 包式插件，独立配置、多个文件或页面 | `plugins/hello/main.py` | 自动执行一个入口，其他文件由入口直接或间接导入 |

- **新建大型插件用 `main.py`**。为兼容旧插件，加载器按 `index.py`、`app.py`、`main.py` 的顺序找第一个入口。一个目录只保留一种入口。给 `alone/` 加入口会改变同目录其他插件的加载方式。
- 以 `_` 或 `.` 开头的一级目录会跳过。文件监视器检查已加载目录及其子目录里不以 `_` 开头的 `.py` 文件。它发现修改后重载整个插件目录。
- 目录中有 `requirements.txt` 时，框架加载前会检查并安装缺失的依赖。普通插件共用所在目录的依赖文件和 `data/`，建议给配置起独立文件名，如 `ctx.ensure_config({'city': '上海'}, filename='weather.yaml')`。
- 包式插件已注册为 `plugins.<目录名>`，用相对导入即可。继续拆分时可把命令放进 `handlers/commands.py`，在入口写 `from .handlers import commands`。无需修改 `sys.path`。

加载行为可对照[加载器](../../core/plugin/_loader.py)和[文件监视器](../../core/plugin/_watcher.py)。

## 插件元数据

在入口模块顶层声明 `__plugin_meta__`，Web 面板会读取其中的展示信息。以下字段按需填写。

```python
__plugin_meta__ = {
    'name': '我的插件',
    'author': 'YourName',
    'description': '插件功能说明',
    'version': '1.0.0',
    'github': 'https://github.com/example/repo',
    'homepage': 'https://example.com',
    'license': 'MIT',
}
```

| 字段 | 说明 |
| --- | --- |
| `name` | 展示名称 |
| `author` | 作者 |
| `description` | 简介 |
| `version` | 插件版本 |
| `github` | 源码仓库 |
| `homepage` | 项目主页 |
| `license` | 许可证 |

未列出或值为空的字段会被忽略。普通插件的目录级元数据取第一个成功加载的模块，面板还可以单独读取各文件中的字典。包式插件在入口统一声明。

## 插件上下文

`ctx` 代表当前插件目录。框架只在加载时临时设置 `core.plugin.context.ctx`。**在模块顶层导入并保存它**，处理器和钩子可以一直使用这个引用。在处理器里临时从 `core.plugin.context` 取值可能拿到 `None`。

**片段 · 文件顶部**。配置和运行数据都相对于插件的 `data/`，资源路径相对于插件根目录。

```python
from core.plugin.context import ctx

config = ctx.ensure_config({'enabled': True, 'timeout': 30})
asset_path = ctx.get_resource_path('assets/panel.html')
```

**片段 · 异步处理器内**。下面的写入会覆盖同名文件，文件不存在时 `read_data_async` 返回 `None`。

```python
await ctx.save_data_async('state.txt', 'ready')
state = await ctx.read_data_async('state.txt')
await event.reply(state or '暂无状态', msg_type=0)
```

| 方法 | 说明 |
| --- | --- |
| `read_config(filename='config.yaml')` | 读取 `data/` 下的 YAML，文件不存在或读取失败时返回空字典 |
| `save_config(data, filename='config.yaml', comments=None)` | 保存 YAML，可附带字段注释 |
| `ensure_config(defaults, filename='config.yaml', comments=None)` | 补齐缺少的顶层字段并返回配置 |
| `read_config_async(...)` / `save_config_async(...)` | 配置读写的异步版本 |
| `read_data(...)` / `save_data(...)` | 文本文件读写 |
| `read_data_async(...)` / `save_data_async(...)` | 文本读写的异步版本 |
| `data_exists(filename)` | 判断数据文件是否存在 |
| `list_data()` | 列出 `data/` 下的文件 |
| `get_data_path(filename)` | 返回数据文件绝对路径 |
| `get_resource_path(filename)` | 返回插件资源绝对路径 |
| `hook(hook_name, *, priority=100)` / `register_hook(hook_name, callback, *, priority=100)` | 用装饰器或已有函数注册[事件和发送钩子](extensions.md#插件事件钩子) |

`ensure_config()` 只补齐第一层键，不会递归合并嵌套字典。凭据、Token 和用户数据应保存在 `data/` 中。发布插件前应通过插件自己的忽略规则或打包清单排除敏感数据。

多个机器人共用同一插件目录。需要分开保存时，可用 `event.appid` 区分数据文件。文件名由插件决定，避免直接使用用户输入作为路径。

## 配置下拉框

插件和模块都可以在自己的根目录放一份 `config.options.yaml`，与 `main.py` 同级。Web 面板每次打开配置时读取声明，无需重新构建前端。第一层键是 `data/` 下的配置文件名，第二层键是用点分隔的字段路径。

例如，在 `plugins/hello/config.options.yaml` 写入以下声明，打开 `data/config.yaml` 时，面板会为 `mode` 和 `reply.style` 显示下拉框。

```yaml
config.yaml:
  mode: [auto, manual]
  reply.style:
    label: 回复样式
    help: 选择问候语的显示方式。
    default: short
    options:
      - {label: 简短, value: short, aliases: [brief]}
      - {label: 详细, value: long}
prefs.json:
  retries: [0, 1, 3]
```

- 简写列表直接使用选项值。完整写法中，`label` 用于显示，`value` 写入配置。字符串、数字、布尔值和 `null` 会保留类型，形似数字或布尔值的字符串请加引号。
- `default` 仅用于父级已存在、字段缺失的情况。打开配置不会写入默认值，运行时默认值仍由插件或模块提供。
- `aliases` 将旧值映射到对应选项，字符串匹配忽略首尾空白和大小写。未匹配的值以「当前值」显示。在用户另选之前，原值会保留。
- 选项可用 `group` 分组，也可用 `suffix_from` 指定另一个字段路径，把它的当前值显示在选项文字后面。可参考[图床的地域联动声明](../../modules/image_hosting/config.options.yaml)。
- 未声明或声明无效的字段使用原有控件。下拉框只影响可视化编辑，源码模式仍可填写其他值。

## 机器人配置

[机器人配置](../../config/bot.example.yaml)位于 `config/bot.yaml`。以下片段写在处理器里，`event.appid` 指定本次接收消息的机器人。

```python
from core.base.config import cfg

use_markdown = cfg.get_bot_setting(
    event.appid,
    'message.use_markdown',
    True,
)
bot_config = cfg.get_bot_config(event.appid)
server_port = cfg.get('settings', 'server.port', 5200)
```

面板「插件」中的「可用机器人」同时控制事件接收和机器人查询。例如，框架配置了 A、B 两个机器人，某插件只勾选 A，那么该插件的 `cfg.get_bot_configs()` 只列出 A，`cfg.get_bot_config(B)` 和 `get_app().get_bot(B)` 都返回 `None`。处理器、拦截器、加载与卸载钩子以及插件注册的 Web 路由遵循同一设置。

普通插件文件优先使用自己的绑定，没有单独设置时继承目录绑定。包式插件使用目录绑定。未设置绑定时可使用全部机器人。保存后，插件下一次查询就会使用新范围，包括已启动的异步任务。自行创建线程或专用线程池时，用 `contextvars.copy_context().run` 将当前插件上下文传入工作线程。

以下 YAML 是 `bots` 中单个机器人的 `non_at_message` 设置。合并时与 `message` 同级，注意保持原文件的缩进。

```yaml
non_at_message:
  enabled: true
  group_whitelist: []
  ignore_at_other_bot: true
  ignore_at_other_user: true
  ignore_bot_sender: true
  quiet_at_self: false
  strip_bot_name_at: false
```

平台已下发群全量消息时，此配置决定哪些未 @ 消息可以参与匹配。当 `enabled: false` 时，只有 `group_whitelist` 中的群和声明 `ignore_at_check=True` 的处理器可以响应未 @ 消息。

全量群里[戳当前机器人](events.md#戳一戳)会进入独立的 `@on_nudge()` 分发，不受未 @ 开关限制。`quiet_at_self: true` 会抑制戳或 @ 当前机器人时的默认回复、黑名单提示和维护提示，插件仍按各自的权限和匹配规则执行。

## 生命周期钩子

每次重载时，旧插件先停止任务，新插件再启动任务。钩子可以是同步或异步函数。下面的片段放在入口文件顶层，按需将每分钟记录一次日志的部分换成自己的工作。

```python
import asyncio

from core.plugin.context import ctx
from core.plugin.decorators import on_load, on_unload

worker = None


async def run_worker():
    while True:
        await asyncio.sleep(60)
        ctx.log.info('定时任务运行中')


@on_load
async def start_worker():
    global worker
    worker = asyncio.create_task(run_worker())


@on_unload
async def stop_worker():
    if worker:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass
```

| 钩子 | 执行时机 | 常见用途 |
| --- | --- | --- |
| `@on_load` | 插件导入并收集注册项后 | 启动任务、创建客户端、准备缓存 |
| `@on_unload` | 卸载或热重载前 | 取消任务、关闭客户端、注销页面 |

热重载会执行 `on_unload`，因此插件必须释放自己创建的任务、连接和其他外部资源。

需要在任务中发消息时，见[没有事件时如何获取机器人](messages.md#主动消息)。
