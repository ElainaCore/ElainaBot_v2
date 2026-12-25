# 连接与会话状态 · API v1

[开发文档](../README.md) · [模块入门](README.md) · [事件 Hook](event-hooks.md) · [群生命周期](group-lifecycle.md) · [连接状态](connection-status.md)

[订阅状态](#订阅状态) · [同步查询](#同步查询) · [状态转换](#状态转换) · [补发范围](#关联事件与补发范围) · [回调结果](#回调结果与卸载) · [异常排查](#异常排查)

| 判断目标 | 检查项 |
| --- | --- |
| WebSocket 已连接 | `phase='connected'`，尚未鉴权 |
| 新会话已登录 | `phase='ready'`，`login_kind` 为 `first` 或 `new` |
| 本轮服务端补发已结束 | `phase='replay_complete'` 且 `continuity='resumed'`，再核对[本轮恢复标识](#关联事件与补发范围) |
| Webhook 可达 | 另查 HTTP 服务和实际投递。此接口只记录本地状态 |
| 业务已完成 | 查事件回执、数据库写入和任务结果 |

## 订阅状态

**完整示例 · `modules/connection_watch/main.py`**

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

[启用模块](README.md#启用和验证)后查看日志。启动时模块先于机器人加载，可能没有初始快照。

| 订阅参数 | 作用 |
| --- | --- |
| `observe` | 接收单个 `ConnectionStatus` 的异步函数 |
| `appid=None`、`transport=None` | 默认不限来源，可指定字符串 AppID 或 `transport='websocket'` |
| `timeout=5.0` | 每次回调的超时秒数，须为有限正数 |
| `replay_current=True` | 先发每个已注册来源的当前快照，`is_snapshot=True`，沿用原 `revision`。设为 `False` 只收新变化 |

## 同步查询

在模块中调用 `read_status(ctx, appid)`，无需 `await`。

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

`unknown` 表示来源已登记、阶段待定。`stopped` 只说明该来源已停止，查询新实例时需核对 `bot_generation`。

### 传输能力

| `capabilities.reason` | `transport_disconnect` | `session_resume` | `replay_boundary` |
| --- | --- | --- | --- |
| `qq_official_ws` | 是 | 是 | 是 |
| `unverified_gateway` | 是 | 否 | 否 |
| `http_callback` | 否 | 否 | 否 |

- 官方网关需由默认 API 自动发现。API 和网关主机为 `api.bot.qq.com` 或 `api.sgroup.qq.com`，网关使用 `wss`、默认 TLS 端口且不含用户名。
- 手动指定 WS 地址（含官方 URL）或使用自定义 API 时，按 `unverified_gateway` 处理。此时收到 RESUMED 也无法证明连续性。
- Webhook 收到 READY 或 RESUMED 不会生成 WebSocket 恢复通知。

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

本地关闭可从任何阶段进入 `stopped`。断开或建连失败后每隔 1 秒重连，直到主动关闭或停用机器人。

### 怎样读 `continuity` 和 `login_kind`

| 字段 | 含义 |
| --- | --- |
| `continuity='unknown'` | 当前没有跨断线连续性证明。首次登录、新会话、断开、停止、Webhook 或未验证网关都可能出现 |
| `continuity='pending'` | 正在恢复同一已知官方会话，尚未收到本轮可信的补发结束标志 |
| `continuity='resumed'` | 同一会话的本轮官方服务端补发已经结束 |
| `login_kind='first'` | 当前机器人实例第一次有效 READY |
| `login_kind='new'` | 同一实例收到后续有效的新 READY，旧会话已替换 |
| `login_kind='resume'` | 尝试或完成旧会话恢复。其他阶段可为 `None` |

有会话 ID 和序列号时，重连会尝试 Resume。

- 成功恢复保留 `bot_generation`、`session_id`、`session_generation`，更换 `connection_generation` 和 `resume_attempt_id`。
- 允许恢复时可重试。不可恢复时清除会话 ID 和序列号，下次 Hello 改用 Identify。

## 关联事件与补发范围

状态的 `context` 和普通事件、群变动事件的 `connection_context` 都是不可变的 `ConnectionContext`。自定义适配器可能未提供。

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

标识符只比较相等性，`receive_index` 只在同一实例内比较。

### 一次断线恢复的例子

假设本次 `resume_attempt_id` 为 R。

| 时刻 | 本地 `receive_index` | 平台序号 | 可以得出什么结论 |
| --- | --- | --- | --- |
| 发起 Resume | 100 | `resume_from_sequence=41` | 本轮尝试从平台序号 41 恢复 |
| 收到补发的退群事件 | 101 | `sequence=42` | 已接收，模块处理可能尚未结束 |
| 收到可信 RESUMED | 102 | `replay_end_sequence=43` | `replay_end_receive_index=102` 固定，本轮服务端补发结束 |
| 继续收到普通消息 | 103 | `sequence=44` | 即便仍带标识 R，也已超出本轮补发范围 |

`resuming` 的 `resume_from_sequence` 只接受整数，布尔值或其他类型记为 `None`。判断补发范围时，核对恢复标识和接收位置。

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

接收事件时保存上下文，等补发结束再关联。处理是否成功需查[群生命周期回执](group-lifecycle.md#在插件中读取结果)或业务记录。应用重启后不能关联上一进程的恢复。

### 快照可能落后于查询

- 发布新状态时 `revision` 递增。读帧可单独更新查询到的 `context`，已发快照保持不变。
- 已替换来源的通知仍可能出队。使用前重查并比较 `runtime_id`、机器人、连接标识和 `revision`。
- `status.reason` 是变化原因，`status.capabilities.reason` 是能力来源。

## 回调结果与卸载

状态同步入队，回调异步执行。同一订阅、机器人和传输的回调串行执行。队列不持久化，积压会占用内存。

- `ConnectionStatusSubscription` 提供 `subscription_id`、`owner`、`appid`、`transport`、`timeout`、`active`。
- `subscription.results` 保留最近 100 条 `ConnectionStatusResult`，含订阅标识、所属模块及 `error_type`。
- **回调结果看 `result.outcome`**，`result.status` 是触发回调时的状态快照。

| `outcome` | 含义 |
| --- | --- |
| `success` | 本次回调正常返回，不包含其他模块或自行派生的后台任务 |
| `error` | 调用或等待回调时异常，含参数绑定错误。只保留异常类型 |
| `timeout`、`cancelled` | 超时已请求取消，或回调自行取消 |
| `unsubscribed`、`unloaded` | 手动取消或上下文关闭，涵盖排队和在途通知 |
| `busy` | 同一订阅、机器人和传输上一次被取消的回调尚未退出，本次没有执行 |

`subscription.cancel()` 可重复调用。停用、重载或 `setup` 失败、取消时自动注销。取消需协程配合，旧任务仍可能运行。回调失败只记录日志，不改变连接状态。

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
| `unknown_opcode`、`invalid_opcode` | `op` 未知或非整数时保持 `unknown`。仍处理序号，后续有效 RESUMED 仍可确认本轮恢复 |
| 重复 READY 或 RESUMED | 同一连接已经接受的有效消息不会重复创建会话或补发结束位置 |

### 自定义传输集成

`WSClient.connect()` 是返回协程的同步方法，支持 `await client.connect()` 或 `asyncio.create_task(client.connect())`。

- `await client.close()` 清除恢复参数，并使先前创建但未执行的连接协程失效。
- 当前客户端再次 `connect()` 会使用 Identify，有效 READY 创建新会话。被替换的旧客户端不能重新接管状态。

实现见[连接状态管理器](../../core/module/connection_status.py)和 [WebSocket 客户端](../../core/network/websocket.py)。平台协议参见 [QQ 事件订阅与通知](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/event-emit.html)。
