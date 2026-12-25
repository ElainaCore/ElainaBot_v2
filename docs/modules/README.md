# 模块开发入门

[开发文档](../README.md) · [AI 开发指南](../AI.md) · [事件 Hook](event-hooks.md) · [群生命周期](group-lifecycle.md) · [连接状态](connection-status.md) · [图床](image-hosting.md)

响应指令、处理按钮或按机器人绑定运行[事件钩子](../plugins/extensions.md#插件事件钩子)，可以直接写插件。多个插件需要共享同一服务实例，或需要订阅群生命周期、连接状态时，适合写模块。

下面做一个公告服务。模块负责读取公告，插件接收用户的「今日公告」指令。停用模块后，插件仍能解释为什么读不到公告。

## 创建第一个模块

在项目根目录下创建 `modules/notice_board/main.py`。先写这一个文件即可。

```text
modules/notice_board/
├── main.py            # 模块入口
├── data/config.yaml   # 首次启用后生成
└── requirements.txt   # 有额外依赖时再添加
```

**完整示例 · `modules/notice_board/main.py`**

```python
__module_meta__ = {
    'name': '今日公告服务',
    'description': '给插件提供可配置的公告',
    'version': '1.0.0',
}


class NoticeBoard:
    def __init__(self, ctx):
        self.ctx = ctx

    async def read_notice(self):
        config = await self.ctx.read_config_async()
        text = config.get('notice') if isinstance(config, dict) else None
        return text.strip() if isinstance(text, str) else ''


async def setup(ctx):
    ctx.ensure_config({'notice': '今天也欢迎你！'})
    ctx.log.info('公告服务已启用')
    return NoticeBoard(ctx)
```

- `__module_meta__` 写在文件顶层。框架会静态读取字典，还支持 `author`、`github`、`releases`。`name` 是显示名。建议不同模块使用不同的显示名，普通 Hook 按这个名字成组注销。
- `setup(ctx)` 在启用时运行。`ctx` 是当前模块的 `ModuleContext`。返回值就是其他代码可以取得的实例。如果省略 `setup` 或返回 `None`，管理器会用 `True` 表示已启用。
- `ctx.ensure_config()` 只补齐缺少的顶层键。本例每次查询都会重新读取配置，所以修改公告后无需重载。仅读取一次并缓存配置的模块需要主动刷新或重新启用。
- 如需在 Web 面板给配置字段添加下拉框，在模块根目录创建 `config.options.yaml`。模块和插件共用[配置下拉框的声明格式](../plugins/structure.md#配置下拉框)。

## 让插件调用模块

**完整示例 · `plugins/notice_reader/main.py`**。每次收到指令时重新取实例，模块重载后就能用到新实例。

```python
from core.application import get_app
from core.message.event import MESSAGE_TYPES
from core.plugin.decorators import handler


@handler(r'^今日公告$', event_types=MESSAGE_TYPES)
async def read_notice(event, match):
    app = get_app()
    board = app.module_manager.get('notice_board') if app and app.module_manager else None
    if board is None:
        await event.reply('公告服务未启用。', msg_type=0)
        return
    text = await board.read_notice()
    await event.reply(text or '暂无公告。', msg_type=0)
```

`get('notice_board')` 用的是目录名。未发现、未启用或启用失败时返回 `None`。模块本身通过相对导入拆分服务文件，例如 `from .service import NoticeBoard`。插件通过管理器取得服务，不直接导入模块入口。

## 启用和验证

1. 保存两个入口后启动框架。运行中手动新建模块目录时，重启框架让模块管理器发现它。面板能扫描到文件时，运行中的管理器可能还没有登记新目录。
2. 新模块默认关闭。确认插件已加载，私聊发送 `今日公告`，预期收到「公告服务未启用。」
3. 在 Web 面板的模块列表启用「今日公告服务」。确认日志出现「公告服务已启用」，再次发指令，应收到「今天也欢迎你！」。
4. 编辑 `modules/notice_board/data/config.yaml`，把 `notice` 改成 `明天休息`，再次发指令验证新内容。把值改成 `''`，应收到「暂无公告。」
5. 停用模块再测试一次，应回到步骤 2 的提示。已发现模块修改 Python 文件后可停用再启用。插件的文件监视器只监视插件目录。

模块开关由框架记录在 `modules/modules_enabled.json`。`module_manager.is_enabled(name)` 表示当前实例是否已启动，`list_modules()` 还会提供持久化开关 `persist_enabled` 和最近的 `error`。配置标为启用时也可能因依赖或初始化失败而没有运行。

## 管理资源

框架启动时依次发现模块、启动已启用模块、加载插件，之后才注册机器人。`setup` 里适合注册回调或初始化本地资源。需要机器人时，等到事件到达或服务方法被调用，再用 `get_app().get_bot(appid)` 查询并判空。

| 阶段 | 框架会做什么 | 模块需要做什么 |
| --- | --- | --- |
| 发现 | 检查一级目录的 `main.py` 语法并静态读取元数据，跳过 `_` 开头的目录 | 将入口放在正确层级，保证元数据是字面量字典 |
| 启用 | 检查依赖，导入入口，调用 `setup(ctx)` | 注册 Hook 和订阅，返回服务实例 |
| 启动异常或取消 | 注销上下文订阅及所属 Hook，清理导入缓存 | 在 `setup` 内清理已经创建的资源，此时不会自动调用 `teardown` |
| 停用 | 关闭上下文订阅，调用无参数 `teardown()`，再注销所属 Hook | 取消并等待自己的任务，关闭自己创建的连接和文件 |
| 重载 | 重新导入入口并调用新的 `setup`，保留原持久化开关 | 丢弃旧实例、旧上下文和旧订阅 |
| 框架关闭 | 依次停用正在运行的模块，保留启动设置 | 让清理函数能够正常结束 |

`setup` 和 `teardown` 可同步或异步。以下是独立的**文件级片段**，适用于确实需要长期任务的模块。若已有 `setup`，将初始化逻辑合并进去，保留原服务返回值。

```python
import asyncio
from contextlib import suppress

worker = None


async def run_worker(ctx):
    while True:
        await asyncio.sleep(60)
        ctx.log.info('定时任务运行中')


async def setup(ctx):
    global worker
    worker = asyncio.create_task(run_worker(ctx))


async def teardown():
    global worker
    if worker is not None:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
        worker = None
```

## 选择事件接口

| 需求 | 接口 | 回调对后续流程的影响 |
| --- | --- | --- |
| 为现有指令增加别名 | [`@ctx.hook('before_event')`](event-hooks.md) | 返回事件继续，返回 `None` 接管 |
| 事件处理结束后记录日志 | [`@ctx.hook('after_event')`](event-hooks.md#事件处理结束后记录日志) | 被拦截或未命中也会执行，忽略返回值 |
| 成员退群时让旧缓存失效 | [`ctx.subscribe_group_lifecycle()`](group-lifecycle.md) | 同群后续事件等待本次订阅结果 |
| 连接断开时记录状态 | [`ctx.subscribe_connection_status()`](connection-status.md) | 通知异步排队，传输读取不会等待业务回调 |
| 插件要发 Markdown 图片 | [图床模块](image-hosting.md) | 按需调用上传方法并检查返回值 |

模块的 `ctx.module_dir` 指向本模块目录。`ctx.data_dir`、`get_resource_path()`、`read_data_async()`、`save_data_async()` 等用法与[插件上下文](../plugins/structure.md#插件上下文)相同。多机器人共用一个实例，缓存、计数和文件按业务需要区分 `appid`。

实现可对照[模块管理器](../../core/module/manager.py)、[应用启动顺序](../../core/application.py)和[图床模块](../../modules/image_hosting/main.py)。
