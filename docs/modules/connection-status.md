# 连接与会话状态 · API v1

[开发文档](../README.md) · [模块入门](README.md) · [事件 Hook](event-hooks.md) · [群生命周期](group-lifecycle.md) · [连接状态](connection-status.md)

[订阅状态](#订阅状态) · [同步查询](#同步查询) · [状态转换](#状态转换) · [补发范围](#关联事件与补发范围) · [回调结果](#回调结果与卸载) · [异常排查](#异常排查)

先确定要判断哪件事。连接建立、会话恢复、业务处理完成发生在不同阶段。

| 想知道什么 | 应检查什么 |
| --- | --- |
| WebSocket 是否已建立 | `phase='connected'` 表示连接刚建立，鉴权流程还在后面 |
| 是否登录了一个新会话 | `phase='ready'`，`login_kind` 为 `first` 或 `new` |
| 旧会话这一轮服务端补发是否结束 | `phase='replay_complete'` 且 `continuity='resumed'`，同时核对来源与本轮恢复标识 |
| Webhook 能否收到下一次平台推送 | 需要另行监测 HTTP 服务和实际投递。此接口只记录本地来源的创建、停止与接收上下文 |
| 业务数据是否全部更新 | 关联事件回执、数据库写入和自有任务结果。只看 READY、RESUMED 或连接通知成功无法判断 |

## 订阅状态

**完整示例 · `modules/connection_watch/main.py`**。它记录状态变化，不控制连接，不发送聊天消息。

```python
__module_meta__ = {'name': '连接状态观察', 'version': '1.0.0'}


async def setup(ctx):
    if ctx.connection_status_api_version != 1:
        raise RuntimeError('需要连接状态 API v1')

    async def observe(status):
        kind = '当前快照' if status.is_snapshot else '状态变化'
        ctx.log.info(
            '%s appid=%s transport=%s phase=%s continuity=%s reason=%s',
            kind, status.appid, status.transport, status.phase,
            status.continuity, status.reason,
        )

    return ctx.subscribe_connection_status(
        observe, appid=None, transport=None, timeout=5.0, replay_current=True,
    )
```

按[模块入门](README.md#启用和验证)启用后查看日志。验证订阅无需人为断开生产连接。

- 机器人已经注册时，默认先收到每个匹配来源的「当前快照」。例如已登录的 WebSocket 可能是 `ready`，Webhook 通常为 `unknown`。
- 框架启动时模块先于机器人加载。此时可以没有初始快照，随后会收到「状态变化」。重新启用模块会建立新订阅。
- 只看一个机器人时传字符串 AppID。只看 WebSocket 时传 `transport='websocket'`。两个参数默认都是 `None`，表示不限范围。
- `replay_current=False` 只接收之后发布的变化。默认的初始快照带 `is_snapshot=True`，沿用现有 `revision`，不会回放整段连接历史。

## 同步查询

以下片段放在接收 `ctx` 的模块方法里，或作为独立辅助函数使用。调用 `read_status(ctx, appid)` 即可，查询不需要 `await`。

```python
def read_status(ctx, appid, transport='websocket'):
    current = ctx.get_connection_status(appid, transport=transport)
    if current is None:
        return '该机器人尚未注册此传输'
    return f'{current.phase} / {current.continuity} / {current.capabilities.reason}'
```

| API | 返回 |
| --- | --- |
| `ctx.get_connection_status(appid, *, transport='websocket')` | 不可变 `ConnectionStatus`，未知来源返回 `None` |
| `ctx.connection_statuses` | 当前可见来源的快照元组，可能包含已停止的旧来源 |
| `ctx.get_connection_capabilities(appid, *, transport='websocket')` | 当前 `ConnectionCapabilities` 或 `None`。处理历史通知时优先用该通知自带的 `status.capabilities` |

`None` 表示当前查询没有对应来源。`phase='unknown'` 表示已登记来源但当前阶段不确定。`phase='stopped'` 保留最后一次停止事实，不能据此推断新机器人实例的状态。

### 传输能力

| `capabilities.reason` | `transport_disconnect` | `session_resume` | `replay_boundary` |
| --- | --- | --- | --- |
| `qq_official_ws` | 是 | 是 | 是 |
| `unverified_gateway` | 是 | 否 | 否 |
| `http_callback` | 否 | 否 | 否 |

官方能力只在通过默认官方 API 发现受认可的 `wss` 网关后报告。当前 API 基址为 `https://api.bot.qq.com` 或 `https://api.sgroup.qq.com`，网关使用上述主机之一、默认 TLS 端口且不含用户名。能力会随网关发现结果变化。

手动指定 WS 地址（即使填入官方 URL）、自定义 API 或其他网关均为 `unverified_gateway`。这些连接即使尝试 Resume，也不能仅凭名为 RESUMED 的事件推断连续性。Webhook 收到 HTTP 事件或名为 READY、RESUMED 的回调，也不会生成 WebSocket 的断线恢复通知。

## 状态转换

```mermaid
stateDiagram-v2
    [*] --> unknown
    unknown --> connecting
    connecting --> connected
    connecting --> unknown: 连接未建立
    unknown --> reconnecting: 准备重试
    connected --> identifying: Identify
    identifying --> ready: READY
    ready --> disconnected
    disconnected --> reconnecting
    reconnecting --> connecting
    connected --> resuming: Resume
    resuming --> replay_complete: 可信的 RESUMED
    resuming --> resume_failed: 会话无效或补发中断
    resuming --> unknown: 无法确认连续性
    resume_failed --> disconnected
    replay_complete --> disconnected
```

图中列出常见路径。任何阶段都可以因本地关闭进入 `stopped`。连接已建立后断开报告 `disconnected`，建连前失败报告 `unknown`。自动重连时随后进入 `reconnecting`，**等待 1 秒再尝试，次数不限**。主动关闭或停用机器人会停止重连。

### 怎样读 `continuity` 和 `login_kind`

| 字段 | 含义 |
| --- | --- |
| `continuity='unknown'` | 当前没有跨断线连续性证明。首次登录、新会话、断开、停止、Webhook 或未验证网关都可能出现 |
| `continuity='pending'` | 正在恢复同一已知官方会话，尚未收到本轮可信的补发结束标志 |
| `continuity='resumed'` | 同一会话的本轮官方服务端补发已经结束 |
| `login_kind='first'` | 当前机器人实例第一次有效 READY |
| `login_kind='new'` | 同一实例收到后续有效的新 READY，旧会话已替换 |
| `login_kind='resume'` | 尝试或完成旧会话恢复。其他阶段可为 `None` |

自动重连时，仍保存会话 ID 和序列号的客户端会尝试 Resume。成功恢复保持 `bot_generation`、`session_id`、`session_generation`，更换 `connection_generation`、`resume_attempt_id`。若会话不可恢复，框架清除协议会话 ID 与序列号，下一次 Hello 使用 Identify。允许恢复的无效会话仍可重试 Resume。

## 关联事件与补发范围

`ConnectionStatus.context`、内置传输的 `Event.connection_context` 和 `GroupLifecycleEvent.connection_context` 都使用不可变的 `ConnectionContext`。未接入的自定义适配器可能没有这个上下文。

| 字段 | 如何使用 |
| --- | --- |
| `appid`、`transport` | 机器人原始 AppID 和 `websocket` 或 `webhook`。状态对象也可直接读取这两个属性 |
| `runtime_id` | 状态管理器实例标识。应用或进程重启后改变，不持久化 |
| `bot_generation` | 机器人实例标识。凭据重建、移除后重新创建都会更换 |
| `connection_generation` | 每次 WS 连接尝试的新标识，包括握手失败。Webhook 为 `None` |
| `session_generation`、`session_id` | 有效 READY 产生的本地会话标识和平台原始会话 ID。Resume 时保留，Webhook 或尚无会话时可为空 |
| `resume_attempt_id` | 每次发起 Resume 都有独立标识，新连接尝试或 Identify 清除 |
| `receive_index` | 当前 WSClient 已读 JSON 对象帧计数，短断重连继续递增。HTTP 为当前机器人实例读取的回调计数 |
| `sequence` | 该帧实际整数 `s`。缺失或非法时为 `None`，不代表业务完成位置 |

标识符只用于判断是否相等。新的机器人实例或 WSClient 可能重新计数，不能跨代比较 `receive_index`，也不能按 UUID 排序。

### 一次断线恢复的例子

以下数字只用于说明读取位置与平台序号的区别。假设同一机器人、同一会话的本次恢复标识为 R。

| 时刻 | 本地 `receive_index` | 平台序号 | 可以得出什么结论 |
| --- | --- | --- | --- |
| 发起 Resume | 100 | `resume_from_sequence=41` | 本轮尝试从平台序号 41 恢复 |
| 收到补发的退群事件 | 101 | `sequence=42` | 已接收，模块处理可能尚未结束 |
| 收到可信 RESUMED | 102 | `replay_end_sequence=43` | `replay_end_receive_index=102` 固定，本轮服务端补发结束 |
| 继续收到普通消息 | 103 | `sequence=44` | 即便仍带标识 R，也已超出本轮补发范围 |

`resuming` 通知携带起点 `resume_from_sequence`。原始 seq 非整数时起点为 `None`，布尔值也不算整数。`replay_complete` 额外携带实际结束序号和固定结束位置。下面的辅助函数只判断**接收位置是否落在同一轮内**，不证明事件已按业务要求处理完成。

```python
def received_during_replay(event, completed):
    if completed is None or completed.phase != 'replay_complete' or completed.continuity != 'resumed':
        return False
    current = event.connection_context
    end = completed.context
    if current is None or not end.resume_attempt_id or completed.replay_end_receive_index is None:
        return False
    fields = (
        'runtime_id', 'appid', 'transport', 'bot_generation',
        'connection_generation', 'session_generation', 'resume_attempt_id',
    )
    return (
        all(getattr(current, field) == getattr(end, field) for field in fields)
        and current.receive_index < completed.replay_end_receive_index
    )
```

如果接收时要登记任务，先保存必要的身份和位置，等完成通知到达后再关联。需要确认退群处理成功时，再检查[群生命周期回执](group-lifecycle.md#在插件中读取结果)。其他插件、持久化和自建任务需要各自记录完成情况。应用重启后没有上一进程的恢复证明。

### 快照可能落后于查询

- `status.revision` 在当前管理器发布新状态时递增。普通读帧可以更新查询结果里的 `context`，无需增加 `revision`。之前交给回调的不可变快照不会变化。
- 旧来源被替换后不能覆盖新来源。已经排队的旧通知仍会送达。要按当前状态采取行动，重新查询并对比 `runtime_id`、机器人与连接标识以及 `revision`。
- `status.reason` 说明状态变化原因。`status.capabilities.reason` 说明能力来源。通知不包含凭据、配置快照或异常消息。

## 回调结果与卸载

`ctx.subscribe_connection_status()` 只接受单参数异步回调和有限正数超时秒数。返回 `ConnectionStatusSubscription`，可读取 `subscription_id`、`owner`、`appid`、`transport`、`timeout`、`active` 和 `results`。

状态在读取或启停路径上同步更新并入队。回调由独立任务执行，同一订阅、同一机器人、同一传输按顺序处理，不同组合互不等待。每个组合使用一个队列处理任务，积压仍会消耗内存，不提供持久队列或全局限流。

`subscription.results` 保留最近 100 个 `ConnectionStatusResult`。`result.status` 是原状态快照，**处理结果看 `result.outcome`**。另有 `subscription_id`、`owner`、`error_type`。

| `outcome` | 含义 |
| --- | --- |
| `success` | 本次回调正常返回，不包含其他模块或自行派生的后台任务 |
| `error` | 调用或等待回调时异常，含参数绑定错误。只保留异常类型 |
| `timeout`、`cancelled` | 超时已请求取消，或回调自行取消 |
| `unsubscribed`、`unloaded` | 手动取消或上下文关闭，涵盖排队和在途通知 |
| `busy` | 同一订阅、机器人和传输上一次被取消的回调尚未退出，本次没有执行 |

`subscription.cancel()` 可重复调用。停用、重载、`setup` 失败或取消都会关闭原上下文的订阅。新实例使用新订阅身份。取消是协作式的，旧任务若迟迟不退出仍可能产生副作用。回调失败会记录日志，不改变连接事实或暂停其他消费者。

## 异常排查

| `reason` 或现象 | 解释 |
| --- | --- |
| `server_reconnect`、`socket_eof`、`connection_error` | 服务端要求重连、读取正常结束、连接异常 |
| `invalid_session` | 会话无效。正在恢复时可先看到 `resume_failed`，下一次鉴权取决于会话能否恢复 |
| `connect_cancelled`、`start_failed`、`superseded` | 接收任务取消、启动失败、来源被替换 |
| `unexpected_ready`、`invalid_ready` | 非预期 READY 或缺少有效会话 ID，不能用它建立新会话 |
| `unexpected_resumed`、`unproven_resumed` | 未发起本轮恢复，或网关、会话、序号不足以确认本轮结束。补发序号缺失、非法或倒退均会影响判断 |
| `unexpected_hello` | 同一连接重复 Hello，不重发鉴权也不更换恢复轮次。本轮失去连续性证明，新的连接仍可尝试恢复 |
| `invalid_payload` | 无法解析为 JSON 对象，本轮恢复不再授予连续性证明 |
| `unknown_opcode`、`invalid_opcode` | 不支持的整数 opcode，或缺少整数 `op`（含布尔值、浮点数）。保持 `unknown`，不触发对应协议动作。帧仍按接收规则处理序号，单凭这一项不撤销本轮后续有效 RESUMED 的证明资格 |
| 重复 READY 或 RESUMED | 同一连接已经接受的有效消息不会重复创建会话或补发结束位置 |

### 自定义传输集成

`WSClient.connect()` 是返回协程的同步工厂，支持 `await client.connect()` 和 `asyncio.create_task(client.connect())`。不能依赖 `inspect.iscoroutinefunction(WSClient.connect)` 判断它能否等待。

调用时记录所属的启动代际。`await client.close()` 使此前创建但尚未执行的连接协程失效，这些协程不会再建连或发布状态。主动关闭还会清除协议恢复参数。对当前客户端重新调用 `connect()` 才会重新启动，使用 Identify，并在有效 READY 时创建新会话。已被替换的旧客户端不能通过排队连接或再次调用 `connect()` 取回状态来源。

实现见[连接状态管理器](../../core/module/connection_status.py)和 [WebSocket 客户端](../../core/network/websocket.py)。平台协议参见 [QQ 事件订阅与通知](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/event-emit.html)。
