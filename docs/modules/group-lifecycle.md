# 群生命周期订阅 · API v1

[开发文档](../README.md) · [模块入门](README.md) · [事件 Hook](event-hooks.md) · [群生命周期](group-lifecycle.md) · [连接状态](connection-status.md)

[监听进退群](#监听进退群) · [身份字段](#选择正确的身份字段) · [处理顺序](#处理顺序) · [读取结果](#在插件中读取结果) · [超时与卸载](#超时与卸载)

如果只想收到入群通知后发一条欢迎消息，插件用 `@handler` 订阅 `GROUP_MEMBER_ADD` 即可，发送限制见[主动消息](../plugins/messages.md#主动消息)。如果成员退群后，要先让本地权限缓存失效，再允许后续群指令读取缓存，就用模块订阅。

## 监听进退群

**完整示例 · `modules/group_watch/main.py`**。模块只记事件类型和身份字段是否存在，不发送消息，也不依赖插件。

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

按[模块入门](README.md#启用和验证)启用。测试环境收到带 `group_openid` 和 `member_openid` 的 `GROUP_MEMBER_ADD` 时，日志应出现「群变动 GROUP_MEMBER_ADD，群标识可用=True，成员标识可用=True」。发送普通群消息不会触发这个回调。

| 参数 | 含义 |
| --- | --- |
| `callback` | 单参数 `async def` 函数，接收不可变的 `GroupLifecycleEvent` 快照 |
| `appid=None` | 默认订阅所有机器人。传字符串 AppID 时只订阅该机器人 |
| `timeout=5.0` | 每次回调独立计算的超时秒数，使用有限正数 |

`ctx.subscribe_group_lifecycle()` 无需 `await`，返回 `GroupLifecycleSubscription`。示例直接返回订阅对象，其他代码可通过 `app.module_manager.get('group_watch')` 取得。也可以在自己的服务实例中保存订阅。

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

通知登记在插件去重之前。重复、迟到或同秒投递都可能进入回调，`delivery_id` 不能用作平台去重键。Webhook 接收次序和时间戳都无法独立确定平台上的先后关系。框架不会持久化这条通知队列，也不保证恰好投递一次。

**缓存处理示例**。同一条退群通知重复到达时，两次执行 `cache.pop(key, None)` 都安全。若缺少群或成员原生身份，先把相关范围标记为待核验，避免把不同对象写入同一个 `None` 键。若业务需要阻止未核验的操作，在查询或执行处检查该标记。

## 处理顺序

假设同一机器人依次收到 A 群的退群通知、A 群的查询指令、B 群的查询指令。A 群指令要等退群通知所有匹配回调产生结果。B 群指令通常可以立即继续。

```text
A 群退群通知 → 并发运行订阅者 → 收齐每个订阅者的结果 → A 群后续消息继续
B 群查询指令 → 正常处理
```

这里的等待只覆盖已登记的生命周期回调。**收齐结果包括失败、超时和取消**。业务要在失败时拒绝访问，应在模块或插件中明确检查数据是否有效。

| 情况 | 框架如何安排 |
| --- | --- |
| 同一机器人、同一群连续收到两次变动 | 后一通知等待前一通知的所有结果。同一通知的各订阅者并发执行，超时独立 |
| 同群后续收到普通消息、群交互或其他群事件 | 在内置事件记录、欢迎回复、插件调度前等待相关群变动。不会等所有历史插件任务完成 |
| 不同机器人或不同群 | 一般互不等待。同一回调可能并发处理多个群，业务数据必须区分作用域 |
| 进退群通知缺少原生群标识 | 等待范围扩大到该机器人。其他群业务事件可用解析后的群 ID 帮助本地排序，仍缺身份时也按该机器人保守等待 |
| 私聊、频道、好友事件 | 不参加群生命周期等待 |
| 已经开始的查询、历史记录后台写入、插件自行创建的任务 | 不会被追溯等待。长期查询在写回前应复核自己的版本或授权状态 |

在回调中，需要计入完成结果的工作必须直接 `await`。调用 `asyncio.create_task()` 后立即返回，框架只能确认回调已返回。不要在回调内等待同群的下一条指令，否则该指令也在等待当前回调。

## 在插件中读取结果

**可选插件 · `plugins/group_receipt/main.py`**。它读取这次进退群事件的结果。无需在插件中再次订阅模块 API。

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

仅启用本页示例模块和插件时，收到一次正常通知应看到「订阅者 群变动观察，结果 success」。停用该模块后再次收到通知，插件仍能处理事件，若无其他订阅者则得到空元组。

- `event.group_lifecycle_delivery` 是本次通知的回执对象 `GroupLifecycleDelivery`，其他事件上为 `None`。`delivery.event` 是本次通知快照。`delivery.results` 在处理中为 `None`，完成后为结果元组。取消调用者对 `delivery.wait()` 的等待不会取消实际通知。
- `GroupLifecycleResult` 包含 `event`、`subscription_id`、`owner`、`status`、`error_type` 和单调时间 `started_at`、`finished_at`。用 `result.event.delivery_id` 关联投递，用 `subscription_id` 区分同名模块或重载前后的订阅。
- `subscription.results` 为最近 100 条已结束结果的只读元组快照。`delivery` 保留本次完整结果。若需要审计记录，模块要自行持久化。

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

- Python 采用协作式取消。不要吞掉 `asyncio.CancelledError`，阻塞事件循环的代码也无法被超时机制强行打断。超时任务真正退出前，同一订阅在**该机器人**上的其他群也可能收到 `busy`。其他订阅仍可工作。
- `subscription.cancel()` 可重复调用。停用、重载、卸载以及 `setup` 异常或取消时，框架自动关闭本上下文的订阅，旧上下文不能重新订阅。订阅按上下文隔离，同名模块不共享订阅所有权。
- 新订阅只接收登记后的通知。旧任务如果仍在运行，需要防止它把结果写回新实例。缺历史数据时应主动查询并核验，不能把订阅成功当作同步完成。

## 传输与队列细节

内置 WebSocket 和 Webhook 通过同步的 `on_event_received` 在入队或启动分发前登记接收顺序。配置更新创建的新客户端也会接入。只调用异步 `_on_event` 的适配器从协程开始执行时才登记，无法还原先前的传输接收顺序。这一步不改变 READY 或 RESUMED。

- WebSocket 等待中的普通事件和群变动通知按机器人与群排队。每类队列每个作用域只运行一个处理任务，每个事件仍保留自己的数据和完成凭据。队列不合并事件，也没有硬性容量上限，持续积压会增加内存占用。
- 交互确认倒计时从接收开始。WebSocket 交互先等群变动结果，再占用交互并发名额。等待过长仍会返回默认确认。关闭连接会取消等待或分发中的交互，清理计时器和队列，已经独立运行的插件任务需自行清理。
- 已登记的生命周期通知由通知管理器继续处理。仅关闭连接不会把通知标成成功或取消。若还需判断服务端补发进度，请结合[连接状态](connection-status.md)和业务回执。

实现见[群生命周期管理器](../../core/module/group_lifecycle.py)和[事件入口](../../core/bot/event.py)。平台实际下发的事件取决于权限与订阅设置，参见 [QQ 事件订阅与通知](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/event-emit.html)。
