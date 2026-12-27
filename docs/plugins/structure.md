# 插件结构、配置与生命周期

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[拆分示例](#把问候插件拆成三个文件) · [加载规则](#加载规则) · [插件元数据](#插件元数据) · [插件上下文](#插件上下文) · [配置下拉框](#配置下拉框) · [机器人配置](#机器人配置) · [生命周期钩子](#生命周期钩子)

## 把问候插件拆成三个文件

让[入门教程](README.md)中的「你好」和「问候 小明」共用一项配置。

```text
plugins/hello/
├── main.py           # 框架加载这个入口
├── commands.py       # 注册指令、读取参数、发送回复
├── greeting.py       # 检查名字、生成回复
└── data/
    └── config.yaml   # 首次加载下面的代码时生成
```

按以下顺序创建文件，最后替换入口。要保留可选菜单，将 `show_greetings` 和它的装饰器一起移到 `commands.py` 末尾。

### 1. 新建 `plugins/hello/greeting.py`

```python
def make_greeting(greeting: str, name: str | None) -> str:
    if not name:
        return '请在问候后加上名字，例如「问候 小明」。'
    if len(name) > 12 or '\n' in name:
        return '请用一行写下名字，最多 12 个字。'
    return f'{greeting}，{name}！'
```

### 2. 新建 `plugins/hello/commands.py`

两个处理器共用加载时读取的 `settings`。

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

导入 `commands` 时注册处理器，删除入口里的旧定义以免重复回复。

```python
from . import commands  # noqa: F401

__plugin_meta__ = {
    'name': '问候助手',
    'description': '回复问候，支持指定名字',
    'version': '1.0.0',
}
```

### 4. 验证配置生效

确认加载了 2 个处理器（保留菜单时为 3 个）。修改 `plugins/hello/data/config.yaml`。

```yaml
greeting: 早上好
```

在面板重载 `hello`。发 `你好` 应收到「早上好！」，发 `问候 小明` 应收到「早上好，小明！」。

## 加载规则

框架扫描 `plugins/` 的一级子目录，跳过 `_` 或 `.` 开头的目录和根目录散放的 `.py` 文件。

| 形式 | 加载规则 | 示例 |
| --- | --- | --- |
| 包式插件 | 按 `index.py`、`app.py`、`main.py` 顺序只加载第一个入口。其他文件用相对导入 | `plugins/hello/main.py` |
| 普通插件 | 无入口时按文件名顺序加载本层非 `_` 开头的 `.py` 文件 | `plugins/alone/weather.py` |

- 新包用 `main.py`。**不要给 `alone/` 加入口**，否则同目录其他文件不会自动加载。
- 目录内的插件共用 `requirements.txt` 和 `data/`。启用 `pip.auto_install` 时，插件依赖缺失或版本不匹配会交给 pip 安装或调整。关闭自动安装或安装失败时，依赖未满足的插件会跳过加载。独立配置可用 `ctx.ensure_config({}, filename='weather.yaml')`。
- [文件监视器](../../core/plugin/_watcher.py)约每 2 秒检查插件目录及子目录下非 `_` 开头的 `.py` 文件。入口或已加载的受监视文件存在语法错误时，旧实例继续运行。导入阶段报错时，旧实例可能已经卸载。修正并保存受监视的文件后，框架会重新尝试加载。
- 禁用状态保存在 `data/plugins_disabled.json`。禁用包式插件的子文件后，[加载器](../../core/plugin/_loader.py)会跳过该文件的处理器和拦截器。入口显式导入的子文件仍会执行顶层代码，`@on_load` 和 `@on_unload` 随整包执行。

## 插件元数据

在入口顶层声明 `__plugin_meta__`。以下字段均可选，面板忽略未知字段和空值。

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

普通插件的目录信息取自首个成功加载的文件，面板也可读取各文件自己的元数据。

## 插件上下文

框架只在加载时设置 `ctx`，请**在文件顶部导入**。在处理器内临时导入可能得到 `None`。

```python
from core.plugin.context import ctx

config = ctx.ensure_config({'enabled': True, 'timeout': 30})
asset_path = ctx.get_resource_path('assets/panel.html')
```

`ctx.data_dir` 指向插件的 `data/`。写入会覆盖同名文件，读取不存在的文件返回 `None`。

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

多机器人共用插件目录，按 `event.appid` 区分文件。避免用用户输入拼接路径。发布时排除 `data/` 中的凭据和用户数据。

市场整包更新只保留插件的 `data/` 和 `config/`，同名文件以本地为准。根目录文件随新包替换，请把持久化数据放在这两个目录中。通过市场接口卸载目录插件时，显式传入 `keep_data=true` 可保留这两个目录和根目录的普通 JSON 文件。重新安装时，根目录的同名 JSON 文件以新包为准。

## 配置下拉框

在插件或模块入口旁创建 `config.options.yaml`。第一层是 `data/` 下的文件名，第二层是字段路径。面板每次打开配置时读取。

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

| 写法 | 面板行为 |
| --- | --- |
| 值列表 | 直接显示选项值。数字、布尔值和 `null` 保留类型，字符串有歧义时加引号 |
| `label`、`value` | 显示 `label`，保存 `value` |
| `default` | 父级存在且字段缺失时显示，不写入文件。运行时默认值由代码提供 |
| `aliases` | 匹配旧值，忽略首尾空白和大小写。未匹配时显示「当前值」，用户改选前保留原值 |
| `group`、`suffix_from` | 分组选项或追加另一字段的当前值，见[地域联动示例](../../modules/image_hosting/config.options.yaml) |

未声明或声明无效时使用原控件。源码模式不受下拉选项限制。

## 机器人配置

在处理器中用 `event.appid` 读取当前机器人的[配置](../../config/bot.example.yaml)。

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

### 限定可用机器人

面板「插件 → 可用机器人」限制处理器、拦截器、钩子和 Web 路由的可见范围。

- 普通插件优先使用文件绑定，其次继承目录绑定。包式插件用目录绑定。未绑定时可用全部机器人。
- `cfg.get_bot_configs()` 只列出可见机器人。范围外的 `cfg.get_bot_config(appid)` 和 `get_app().get_bot(appid)` 返回 `None`。
- 保存后下次查询即生效，包括已有异步任务。自建线程用 `contextvars.copy_context().run` 传递插件上下文。

### 群全量消息

在 `config/bot.yaml` 的单个机器人下配置，与 `message` 同级。只影响平台已下发的群全量消息。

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

- `enabled: false` 时，未 @ 消息仅对白名单群或设了 `ignore_at_check=True` 的处理器生效。戳当前机器人不受此限制。
- `quiet_at_self: true` 抑制 @ 或戳机器人时的默认回复、黑名单和维护提示，插件仍按权限匹配。

## 生命周期钩子

在入口顶层定义同步或异步钩子。热重载时先卸载旧插件，再加载新插件。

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

定时发送消息见[定时推送](messages.md#定时推送)。
