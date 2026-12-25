# 群生命周期订阅 · API v1

[开发文档](../README.md) · [模块入门](README.md) · [事件 Hook](event-hooks.md) · [群生命周期](group-lifecycle.md) · [连接状态](connection-status.md)

[监听进退群](#监听进退群) · [身份字段](#选择正确的身份字段) · [处理顺序](#处理顺序) · [读取结果](#在插件中读取结果) · [超时与卸载](#超时与卸载)

发[入群欢迎消息](../plugins/messages.md#回复平台事件)用插件订阅 `GROUP_MEMBER_ADD`。若后续群指令要等权限缓存更新，使用模块订阅。

## 监听进退群

**完整示例 · `modules/group_watch/main.py`**

```python
__module_meta__ = {
    'name': '群变动观察',
    'version': '1.0.0',
}


async def setup(ctx):
    if ctx.group_lifecycle_api_version != 1:
        raise RuntimeError('需要群生命周期 API v1')

    async def on_change(change):
        ctx.log.info(
            '群变动 %s，群标识可用=%s，成员标识可用=%s',
            change.event_type,
            bool(change.group_openid),
            bool(change.member_openid),
        )

    return ctx.subscribe_group_lifecycle(on_change, appid=None, timeout=5.0)
```

[启用模块](README.md#启用和验证)后，收到 `GROUP_MEMBER_ADD` 时查看日志。群和成员标识齐全时，两项均为 `True`。

| 参数 | 含义 |
| --- | --- |
| `callback` | 单参数 `async def` 函数，接收不可变的 `GroupLifecycleEvent` 快照 |
| `appid=None` | 默认订阅所有机器人。传字符串 AppID 时只订阅该机器人 |
| `timeout=5.0` | 每次回调独立计算的超时秒数，使用有限正数 |

订阅无需 `await`，返回 `GroupLifecycleSubscription`。本例可通过 `app.module_manager.get('group_watch')` 取得订阅对象。

## 选择正确的身份字段

| `change.event_type` | 变化主体 | 处理建议 |
| --- | --- | --- |
| `GROUP_MEMBER_ADD` | 成员加入 | 用 `appid + group_openid + member_openid` 定位该群里的成员 |
| `GROUP_MEMBER_REMOVE` | 成员退出 | 仍用群成员 OpenID。若平台另有提供，`user_openid` 可用于关联单聊身份 |
| `GROUP_ADD_ROBOT` | 机器人加入 | 用 `appid + group_openid` 定位机器人与群，`op_member_openid` 是操作人 |
| `GROUP_DEL_ROBOT` | 机器人移出 | 失效该机器人在该群的状态，不能把操作人当作退出的普通成员 |

### 通知快照字段

| 字段 | 来源和限制 |
| --- | --- |
| `appid`、`event_type` | 当前机器人 AppID 和上表四种事件之一 |
| `group_openid`、`member_openid`、`op_member_openid` | 原始 `d` 的同名字段。缺失或无效时为 `None`，不使用 `group_id`、`user_id` 或转换后的显示身份补齐 |
| `union_group_openid`、`user_openid` | 原始 `d` 中可选的跨应用群标识和用户标识，缺失时为 `None` |
| `event_id` | 顶层 `id` 或 `event_id`。缺失返回 `None`，不借用消息 ID |
| `delivery_id` | 每次本地接收单独生成的 UUID，用于关联这次通知和结果。重复投递也会生成新值 |
| `timestamp`、`received_at` | 前者取 `d.timestamp` 的原始字符串或数字，缺失时不补时间。后者是本进程的 `time.monotonic()` 值 |
| `sequence` | 本帧顶层整数 `s`，无效或缺失为 `None`，不能跨会话排序 |
| `transport`、`session_id` | `websocket`、`webhook` 或自定义适配器回退的 `internal`。只有已知会话时才有会话 ID |
| `connection_context` | 内置传输接收当时的[连接上下文](connection-status.md#关联事件与补发范围)，未接入的适配器可能为 `None` |

通知在插件去重前登记，可能重复、乱序或缺失。队列不持久化。`delivery_id` 只关联本次投递，不能用于平台去重。

重复退群可用 `cache.pop(key, None)` 安全失效缓存。缺少群或成员 ID 时先标记待核验，避免写入同一个 `None` 键。

## 处理顺序

**同一机器人的同群事件必须等前一次变动的所有回调产生结果。** 失败、超时和取消也算有结果，依赖权限的操作须另查更新是否成功。

| 情况 | 等待范围 |
| --- | --- |
| 同一次变动 | 各订阅者并发执行，独立计时 |
| 同群后续变动、消息或交互 | 在内置记录、欢迎回复和插件调度前等待 |
| 不同机器人或群 | 通常互不等待。同一回调可能同时处理多个群 |
| 变动缺少原生群 ID | 等待范围扩大到该机器人。其他群事件可用解析出的群 ID 排序，仍缺失时也按机器人等待 |
| 私聊、频道、好友事件 | 不等待 |
| 已开始的查询、历史记录写入、自建任务 | 不追溯等待，写回前复核版本或授权 |

在回调中直接 `await` 必须完成的操作。`create_task()` 启动的后台任务不计入结果。**不要等待同群的下一条指令**，它也在等当前回调。

## 在插件中读取结果

**可选插件 · `plugins/group_receipt/main.py`**

```python
from core.plugin.context import ctx
from core.plugin.decorators import handler

EVENTS = {
    'GROUP_MEMBER_ADD', 'GROUP_MEMBER_REMOVE',
    'GROUP_ADD_ROBOT', 'GROUP_DEL_ROBOT',
}


@handler(r'.*', event_types=EVENTS)
async def inspect_delivery(event, match):
    delivery = event.group_lifecycle_delivery
    if delivery is None:
        ctx.log.warning('当前事件缺少群变动回执')
        return
    results = await delivery.wait()
    if not results:
        ctx.log.info('本次没有匹配的群变动订阅结果')
        return
    for result in results:
        ctx.log.info('订阅者 %s，结果 %s', result.owner, result.status)
```

示例成功时记录「订阅者 群变动观察，结果 success」。无匹配订阅者时 `wait()` 返回空元组。

| 对象 | 可读信息 |
| --- | --- |
| `event.group_lifecycle_delivery` | 本次 `GroupLifecycleDelivery` 回执，其他事件为 `None`。`delivery.event` 是通知快照 |
| `delivery.results` | 处理中为 `None`，完成后为本次完整结果元组。取消等待不会取消通知 |
| `GroupLifecycleResult` | `event.delivery_id` 关联投递，`subscription_id` 区分同名或重载后的订阅。另含 `owner`、`status`、`error_type` 和单调时间 `started_at`、`finished_at` |
| `subscription.results` | 最近 100 条已结束结果的只读元组。审计记录需自行持久化 |

| `result.status` | 如何解释 |
| --- | --- |
| `success` | 回调正常返回，仅覆盖本次实际等待的工作 |
| `error` | 回调抛出异常，`error_type` 记录异常类型，不保存异常消息或载荷 |
| `timeout` | 到达超时，已请求取消，不能据此断言工作已停止或副作用已撤销 |
| `cancelled` | 回调任务自身被取消 |
| `unsubscribed` | 调用 `subscription.cancel()`，影响在途和已登记待执行的通知 |
| `unloaded` | 模块上下文关闭，含加载失败或取消，影响在途和待执行的通知 |
| `busy` | 同一订阅在该机器人上先前超时的调用仍未退出，本次没有调用回调 |

## 超时与卸载

- 取消依赖协程配合。避免阻塞事件循环或吞掉 `asyncio.CancelledError`。旧回调退出前应防止它写回新实例。
- `subscription.cancel()` 可重复调用。停用、重载或 `setup` 失败、取消时，框架关闭当前上下文的订阅。同名模块互不影响。
- 新订阅只接收登记后的通知。缺少历史数据时需主动查询。

## 传输与队列细节

- 内置 WebSocket 和 Webhook 在入队前通过同步的 `on_event_received` 登记顺序。只调用 `_on_event` 的适配器从协程开始执行时登记。
- WebSocket 按机器人、群和事件类别排队。每个队列一个处理任务，不合并事件，无硬性容量上限。
- 交互从接收时开始计时，等待群变动后才占用交互并发名额。等太久仍会默认确认。
- 关闭连接会取消等待或分发中的交互。已登记的群变动继续处理，独立插件任务需自行清理。[补发进度](connection-status.md#关联事件与补发范围)

实现见[群生命周期管理器](../../core/module/group_lifecycle.py)和[事件入口](../../core/bot/event.py)。平台实际下发的事件取决于权限与订阅设置，参见 [QQ 事件订阅与通知](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/event-emit.html)。
