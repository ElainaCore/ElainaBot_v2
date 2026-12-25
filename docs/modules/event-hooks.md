# 事件 Hook

[开发文档](../README.md) · [模块入门](README.md) · [事件 Hook](event-hooks.md) · [群生命周期](group-lifecycle.md) · [连接状态](connection-status.md)

[改写指令](#给指令增加别名) · [执行顺序](#执行顺序) · [后置钩子](#事件处理结束后记录日志) · [自定义事件](#仅向显式订阅者分发) · [发送钩子](#观察消息发送) · [排错](#常见问题)

插件和模块使用同一套 Hook。插件在[文件顶部导入 `ctx`](../plugins/extensions.md#插件事件钩子)，模块在 `setup(ctx)` 中注册。两者可以改写事件、接管适配器事件或观察发送结果。

## 给指令增加别名

**完整示例 · `modules/notice_alias/main.py`**。配合[模块入门](README.md)里的「今日公告」插件使用。在指令匹配之前，把单聊里的「看公告」改成「今日公告」。

```python
from core.message.event import C2C_MESSAGE_CREATE

__module_meta__ = {'name': '公告指令别名', 'version': '1.0.0'}


async def setup(ctx):
    @ctx.hook('before_event', priority=20)
    async def rewrite_command(event):
        if event.event_type == C2C_MESSAGE_CREATE and event.content == '看公告':
            event.content = '今日公告'
            ctx.log.info('已匹配公告别名')
        return event
```

[加载模块](README.md#启用和验证)后按下面的顺序验证。若只安装了本页的模块，也能通过第一行日志验证改写。

| 操作 | 预期结果 |
| --- | --- |
| 单聊发送 `看公告` | 记录一次「已匹配公告别名」，公告插件像收到「今日公告」一样执行 |
| 单聊发送 `今日公告` | 原指令仍然生效，不记录别名日志 |
| 群聊发送 `看公告` | 模块原样放行，不改写群消息 |
| 停用别名模块后单聊发送 `看公告` | 不再改写，公告插件仍可响应原指令 |

`event.raw_content` 仍保留原文。最后的 `return event` 和外面的 `if` 对齐，保证不相关的事件也能继续。Python 函数漏写 `return` 会隐式返回 `None`，跳过内置处理和插件分发。

## 执行顺序

WebSocket、Webhook 和进入框架事件处理流程的自定义适配器共用 `before_event` 和 `after_event`。

```text
确认机器人存在
  → 等待已登记的群生命周期通知
  → 跳过已下线事件，按配置去重、转换用户身份
  → before_event 管道
  → 按事件类型进入内置生命周期处理、静默记录、未知事件报告或消息记录
  → 对可分发事件执行插件规则
  → after_event 广播
```

因此在 `before_event` 中返回 `None` 能阻止后续插件分发和内置处理，仍会执行 `after_event`。已经完成的群生命周期通知不会被撤销。要在插件去重前接收进退群通知，使用[群生命周期订阅](group-lifecycle.md)。

模块在 `before_event` 中可以用 `event.event_kind == 'nudge'` 区分[戳一戳](../plugins/events.md#戳一戳)和普通消息。两者的 `event.event_type` 可能相同。只处理普通消息时使用 `event.event_kind == 'message'`。

### 注册和返回值

| 方式 | 写法 | 用途 |
| --- | --- | --- |
| 装饰器 | `@ctx.hook('before_event', priority=20)` | 在插件文件顶层或模块的 `setup(ctx)` 内声明回调 |
| 直接注册 | `ctx.register_hook('before_event', callback, priority=20)` | 复用已有函数或实例方法，只注册一次 |
| 管道 | `result = await ctx.pipeline('my_module.prepare', data)` | 上一个回调返回的数据交给下一个回调，返回 `None` 立即终止 |
| 广播 | `await ctx.emit('my_module.changed', data)` | 按顺序等待每个回调，忽略各自的返回值 |

- Hook 默认 `priority=100`，**数字小的先执行**。同优先级按注册顺序。插件 `@handler` 的优先级规则相反。
- `before_event` 接收一个 `Event`。原样返回、修改后返回，或返回另一个保留原 `appid` 的事件。框架检查管道最终结果，跨机器人替换会抛出 `ValueError`。
- 普通异常会被记录，后续回调继续接收当前数据。原地修改不会随异常回滚。需要接管事件时，在模块中处理预期错误并明确返回 `None`。
- 非异步回调在线程中执行。每一步都会等待回调完成，外部请求应设置超时。连接状态与群生命周期订阅只支持异步回调。
- 插件 Hook 遵循可用机器人设置，卸载或重载时按插件身份清理。框架按模块显示名注销普通 Hook。需提前注销时，通过 `get_app().hook_manager.unregister('before_event', callback)` 传入注册时的**同一个回调对象**。实例方法应预先保存引用。不同模块使用不同显示名。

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

假设适配器产生了 `CUSTOM_TASK_COMPLETE`，原始数据的 `d.task_id` 是字符串。下面的模块校验任务 ID 并生成可匹配的文本，只有显式订阅该事件的插件能收到它。此事件由适配器提供，发一条同名聊天消息无法触发。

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

用测试适配器提交 `{"t":"CUSTOM_TASK_COMPLETE","d":{"task_id":"job_7"}}`，同时为事件提供已注册机器人的 AppID。插件应记录一次「已完成任务 job_7」。省略 `task_id` 时，只应看到模块的校验提示。

- 此时框架还没有给 `event` 绑定消息发送器，使用当前机器人的 `bot.sender`。自定义事件通常没有默认回复端点。
- `explicit_only=True` 只匹配 `event_types` 明确包含该事件的处理器。正则、插件绑定、场景、权限、优先级和 `block` 仍生效。机器人开启 `message.interaction_explicit_only` 后，按钮回调也要求显式声明。配置默认关闭，不能放宽调用方给出的显式限制。
- `wait_handlers=True` 等待本次处理链，默认普通分发可在调度后返回。`dispatch` 的布尔结果不能证明插件业务已成功。分发完成后返回 `None`，防止同一事件再次进入内置处理。插件处理链结束后 `event.raw` 可能被释放。

## 观察消息发送

以下接口以普通 `event.reply()` 为例。不同发送方法走的路径不同。主动 `send_to_group()` 和 `send_to_user()` 失败时也可触发 `send_failed`，成功时不经过普通回复的 `before_send` 和 `after_send`。流式分片也不经过这对 Hook。

| Hook | 回调参数中的字段 | 应如何返回 |
| --- | --- | --- |
| `before_send` 管道 | `appid`、`event`、`endpoint`、`payload`、`content` | 返回字典继续，`None` 取消发送。实际请求采用返回的 `payload`，只改 `content` 不会改消息正文 |
| `after_send` 广播 | `appid`、`event`、`payload`、`success`、`data` | 普通回复成功后执行，无需返回数据 |
| `send_failed` 管道 | `appid`、`event`、`endpoint`、`data`、`code`、`message` | 只观察时原样返回，确认已补救才返回 `None`。主动推送时 `event` 可能为 `None` |

**片段 · 追加到已有模块的 `setup(ctx)` 函数内**。整段缩进一级，放在 `return` 之前。示例只记录成功回复的消息类型。

```python
@ctx.hook('after_send')
async def record_type(data):
    ctx.log.info('已发送消息，类型为 %s', data['payload'].get('msg_type'))
```

`send_failed` 中的 `code` 由框架读取 QQ 响应的 `err_code` 得到。补救请求本身失败不会递归触发补救。未补救成功且开启 `message.send_error_response` 时，框架可发送一次 `api_error` 模板。详见[错误处理](../plugins/troubleshooting.md#发送失败与重试)。

## 常见问题

| 现象 | 先检查 |
| --- | --- |
| 启用模块后其他指令全部失效 | 管道中的每个放行分支是否返回了数据 |
| 同一条消息触发两遍 | 是否同时使用装饰器和直接注册，或手动分发后仍返回事件 |
| 执行顺序不符合预期 | 同名 Hook 按优先级从小到大混合排列，插件 `@handler` 在分发阶段单独排序 |
| 关闭一个模块影响另一个 | 两个模块的显示名是否相同，普通 Hook 会按 owner 批量注销 |

实现可对照 [Hook 管理器](../../core/module/hook.py)、[事件入口](../../core/bot/event.py)和[发送回调](../../core/message/_sender_log.py)。
