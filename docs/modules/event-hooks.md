# 事件 Hook

[开发文档](../README.md) · [模块入门](README.md) · [事件 Hook](event-hooks.md) · [群生命周期](group-lifecycle.md) · [连接状态](connection-status.md)

[改写指令](#给指令增加别名) · [执行顺序](#执行顺序) · [后置钩子](#事件处理结束后记录日志) · [自定义事件](#仅向显式订阅者分发) · [发送钩子](#观察消息发送) · [排错](#常见问题)

插件和模块使用同一套 Hook。插件在[文件顶部导入 `ctx`](../plugins/extensions.md#插件事件钩子)，模块在 `setup(ctx)` 中注册。两者可以改写事件、接管适配器事件或观察发送结果。

## 给指令增加别名

在匹配[公告插件](README.md#让插件调用模块)前，把单聊指令「看公告」改为「今日公告」。

**完整示例 · `modules/notice_alias/main.py`**

```python
from core.message.event import C2C_MESSAGE_CREATE

__module_meta__ = {'name': '公告指令别名', 'version': '1.0.0'}


async def setup(ctx):
    @ctx.hook('before_event', priority=20)
    async def rewrite_command(event):
        if event.event_kind != 'message' or event.event_type != C2C_MESSAGE_CREATE:
            return event
        if event.content == '看公告':
            event.content = '今日公告'
            ctx.log.info('已匹配公告别名')
        return event
```

[启用模块](README.md#启用和验证)后，单聊发 `看公告` 应出现「已匹配公告别名」日志。群聊和原指令不改写，`event.raw_content` 保留原文。

放行时记得 **`return event`**。漏写会隐式返回 `None`，跳过内置处理和插件分发。

## 执行顺序

WebSocket、Webhook 和接入框架事件流程的适配器共用以下顺序。

1. 确认机器人存在，等待已登记的[群生命周期通知](group-lifecycle.md)。
2. 跳过已下线事件，按配置去重、转换身份。
3. 执行 `before_event`。返回 `None` 时直接进入第 5 步，已完成的通知仍然有效。
4. 按事件类型执行内置处理和记录，再把可分发事件交给插件。
5. 广播 `after_event`，按优先级依次等待各回调完成，忽略返回值。

普通消息和戳一戳可能有相同的 `event_type`。用 [`event_kind`](../plugins/events.md#消息与身份) 区分 `message` 和 `nudge`。

### 注册和返回值

| 方式 | 写法 | 用途 |
| --- | --- | --- |
| 装饰器 | `@ctx.hook('before_event', priority=20)` | 在插件文件顶层或模块的 `setup(ctx)` 内声明回调 |
| 直接注册 | `ctx.register_hook('before_event', callback, priority=20)` | 复用已有函数或实例方法，只注册一次 |
| 管道 | `result = await ctx.pipeline('my_module.prepare', data)` | 上一个回调返回的数据交给下一个回调，返回 `None` 立即终止 |
| 广播 | `await ctx.emit('my_module.changed', data)` | 按顺序等待每个回调，忽略各自的返回值 |

- **顺序**按 `priority` 从小到大（默认 `100`），同值按注册顺序。插件 `@handler` 则从大到小。
- **前置钩子**可以返回原事件或新事件。最终 `appid` 改变会抛出 `ValueError`。
- **异常**会记录并继续，原地修改不会回滚。需要拦截时在 `before_event` 中显式返回 `None`。
- 同步 Hook 在线程中运行，每一步都会等待，外部请求应设置超时。群生命周期和连接订阅只支持异步回调。
- 插件 Hook 遵循可用机器人设置，卸载或重载时按插件身份清理。模块 Hook 按模块显示名分组注销。提前注销用 `get_app().hook_manager.unregister('before_event', callback)`，传入注册时保存的同一对象。

## 事件处理结束后记录日志

每个进入 `before_event` 阶段的事件都会触发一次 `after_event`，无需同时注册前置钩子。框架会先等待匹配的插件处理链结束。事件被拦截、未匹配到插件、只记日志或异常退出时也会触发。找不到机器人、事件类型已下线或被去重时，两个钩子都会跳过。

**完整示例 · `modules/event_log/main.py`**

```python
__module_meta__ = {'name': '事件结束日志'}


async def setup(ctx):
    @ctx.hook('after_event')
    async def log_event(event):
        ctx.log.info('事件处理结束 appid=%s type=%s', event.appid, event.event_type)
```

- 前置管道放行后，回调收到最终事件。管道返回 `None` 时，回调收到传入管道的原事件，保留原地修改。
- 优先读取 `event.event_type`、`event.user_id` 等已解析字段。插件处理链可能已释放 `event.raw`，未分发时 `event.sender` 可能为空。
- `after_event` 只表示本次处理结束。要确认普通回复发送成功，用 [`after_send`](#观察消息发送)。单独调用 `plugin_manager.dispatch()` 不会触发全局事件钩子。

## 仅向显式订阅者分发

适配器发出 `CUSTOM_TASK_COMPLETE` 时，模块校验 `d.task_id`，只转发给订阅该事件的插件。

**完整示例 · `modules/task_bridge/main.py`**

```python
import re

from core.application import get_app

__module_meta__ = {'name': '任务事件转发'}


async def setup(ctx):
    @ctx.hook('before_event', priority=10)
    async def forward_task(event):
        if event.event_type != 'CUSTOM_TASK_COMPLETE':
            return event

        try:
            task_id = event.get('d/task_id')
            if not isinstance(task_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', task_id):
                ctx.log.warning('跳过无效的任务 ID')
                return None

            app = get_app()
            bot = app.get_bot(event.appid) if app else None
            if bot is None or app.plugin_manager is None:
                ctx.log.warning('任务事件暂时无法分发')
                return None

            event.content = f'task:{task_id}'
            await app.plugin_manager.dispatch(
                event, bot.sender, explicit_only=True, wait_handlers=True,
            )
        except Exception:
            ctx.log.exception('任务事件分发失败')
        return None
```

**配套插件 · `plugins/task_observer/main.py`**

```python
from core.plugin.context import ctx
from core.plugin.decorators import handler


@handler(r'^task:([A-Za-z0-9_-]+)$', event_types=['CUSTOM_TASK_COMPLETE'])
async def observe_task(event, match):
    ctx.log.info('已完成任务 %s', match.group(1))
```

用测试适配器向已注册机器人投递以下事件。插件应记录一次「已完成任务 job_7」。缺少 `task_id` 时仅记录校验提示。

```json
{"t":"CUSTOM_TASK_COMPLETE","d":{"task_id":"job_7"}}
```

| 写法 | 作用 |
| --- | --- |
| `bot.sender` | 此时 `event` 尚未绑定发送器，自定义事件通常没有回复端点 |
| `explicit_only=True` | 仅匹配显式声明此事件的处理器，保留正则、绑定、权限和优先级等规则 |
| `wait_handlers=True` | 等待处理链结束。`dispatch` 返回值不代表业务成功，结束后 `event.raw` 可能释放 |
| `return None` | 避免内置流程重复分发 |

## 观察消息发送

下表适用于 `event.reply()`。主动推送和流式分片跳过前两个 Hook。群聊和单聊主动推送失败也会触发 `send_failed`。

| Hook | 回调参数中的字段 | 应如何返回 |
| --- | --- | --- |
| `before_send` 管道 | `appid`、`event`、`endpoint`、`payload`、`content` | 返回字典继续，`None` 取消发送。实际请求采用返回的 `payload`，只改 `content` 不会改消息正文 |
| `after_send` 广播 | `appid`、`event`、`payload`、`success`、`data` | 普通回复成功后执行，无需返回数据 |
| `send_failed` 管道 | `appid`、`event`、`endpoint`、`data`、`code`、`message` | 只观察时原样返回，确认已补救才返回 `None`。主动推送时 `event` 可能为 `None` |

在 `setup(ctx)` 返回前注册以下回调，记录成功回复的消息类型。

```python
@ctx.hook('after_send')
async def record_type(data):
    ctx.log.info('已发送消息，类型为 %s', data['payload'].get('msg_type'))
```

`send_failed` 的 `code` 取自 QQ 响应的 `err_code`。补救失败不会递归触发。默认错误模板见[发送失败与重试](../plugins/troubleshooting.md#发送失败与重试)。

## 常见问题

| 现象 | 先检查 |
| --- | --- |
| 启用模块后其他指令全部失效 | 管道中的每个放行分支是否返回了数据 |
| 同一条消息触发两遍 | 是否同时使用装饰器和直接注册，或手动分发后仍返回事件 |
| 执行顺序不符合预期 | 同名 Hook 按优先级从小到大混合排列，插件 `@handler` 在分发阶段单独排序 |
| 关闭一个模块影响另一个 | 两个模块的显示名是否相同，普通 Hook 会按 owner 批量注销 |

实现可对照 [Hook 管理器](../../core/module/hook.py)、[事件入口](../../core/bot/event.py)和[发送回调](../../core/message/_sender_log.py)。
