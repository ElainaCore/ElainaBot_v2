# 模块开发入门

[开发文档](../README.md) · [AI 开发指南](../AI.md) · [事件 Hook](event-hooks.md) · [群生命周期](group-lifecycle.md) · [连接状态](connection-status.md) · [图床](image-hosting.md)

响应指令、处理按钮或按机器人绑定运行[事件钩子](../plugins/extensions.md#插件事件钩子)，可以直接写插件。多个插件需要共享同一服务实例，或需要订阅群生命周期、连接状态时，适合写模块。

本例由模块读取公告，插件响应「今日公告」。

## 创建第一个模块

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

- `__module_meta__` 用顶层字典字面量，还支持 `author`、`github`、`releases`。显示名应唯一，框架按此名称注销普通 Hook。
- `setup(ctx)` 接收 `ModuleContext`，返回服务实例。省略函数或返回 `None` 时，管理器用 `True` 表示已启用。
- `ensure_config()` 只补齐缺少的顶层键。本例每次查询都读配置，改公告无需重载。[配置下拉框](../plugins/structure.md#配置下拉框)
- 额外依赖写入模块目录的 `requirements.txt`。

## 让插件调用模块

每次按模块目录名取实例，避免重载后继续使用旧实例。

**完整示例 · `plugins/notice_reader/main.py`**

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

模块未发现、未启用或启用失败时，`get()` 返回 `None`。模块内部拆分文件用相对导入，插件通过管理器调用。

## 启用和验证

保存两个文件后重启框架，让管理器发现新模块。确认插件已加载。每次操作后私聊发送 `今日公告`。

| 操作 | 预期回复 |
| --- | --- |
| 保持模块默认关闭 | 公告服务未启用。 |
| 在面板启用「今日公告服务」 | 今天也欢迎你！ |
| 修改 `modules/notice_board/data/config.yaml` 中的 `notice` 为 `明天休息` | 明天休息 |
| 将 `notice` 改为 `''` | 暂无公告。 |
| 停用模块 | 公告服务未启用。 |

修改模块代码后停用再启用。模块启用失败时，查 `module_manager.list_modules()` 的 `error`。

- `is_enabled(name)` 表示实例是否在运行。
- `persist_enabled` 是 `modules/modules_enabled.json` 中的启动开关。

## 管理资源

启动顺序为模块 → 插件 → 机器人。等事件到达或服务被调用时再查 `get_app().get_bot(appid)`，先判空。

| 阶段 | 框架会做什么 | 模块需要做什么 |
| --- | --- | --- |
| 发现 | 检查一级目录的 `main.py` 语法并静态读取元数据，跳过 `_` 开头的目录 | 将入口放在正确层级，保证元数据是字面量字典 |
| 启用 | 检查依赖，导入入口，调用 `setup(ctx)` | 注册 Hook 和订阅，返回服务实例 |
| 启动异常或取消 | 注销上下文订阅及所属 Hook，清理导入缓存 | 在 `setup` 内清理已经创建的资源，此时不会自动调用 `teardown` |
| 停用 | 关闭上下文订阅，调用无参数 `teardown()`，再注销所属 Hook | 取消并等待自己的任务，关闭自己创建的连接和文件 |
| 重载 | 重新导入入口并调用新的 `setup`，保留原持久化开关 | 丢弃旧实例、旧上下文和旧订阅 |
| 框架关闭 | 依次停用正在运行的模块，保留启动设置 | 让清理函数能够正常结束 |

`setup` 和 `teardown` 均支持同步或异步函数。下例管理一个长期任务，合并到已有 `setup` 时保留原返回值。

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

`ctx.module_dir` 和 `ctx.data_dir` 指向模块目录和数据目录。配置、资源和数据读写同[插件上下文](../plugins/structure.md#插件上下文)。多机器人共用一个实例，按需用 `appid` 区分数据。

实现可对照[模块管理器](../../core/module/manager.py)、[应用启动顺序](../../core/application.py)和[图床模块](../../modules/image_hosting/main.py)。
