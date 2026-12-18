# 调试与排错

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[按现象排查](#按现象排查) · [记录日志](#记录一次指令的处理过程) · [处理超时](#处理超时) · [发送失败与重试](#发送失败与重试) · [错误码与本地数据](#错误码与本地数据)

沿着 **插件加载 → 收到事件 → 命中处理器 → 发出回复** 的顺序检查，找到第一处看不到预期结果的地方。

## 按现象排查

| 现象 | 先检查 | 下一步 |
| --- | --- | --- |
| 面板里找不到新插件 | 文件路径是否为 `plugins/hello/main.py`，是否误存为 `main.py.txt` | 刷新插件列表，确认文件放在运行中的框架目录里。[加载规则](structure.md#加载规则) |
| 显示「未加载」，重载按钮是灰色的 | 新目录还没加载，或入口已停用 | 在面板启用插件，若开关已打开则关闭后再打开。仍未加载时检查错误日志 |
| 加载报错或显示 0 个处理器 | 日志里第一个指向插件的文件名和行号 | `SyntaxError` 查引号和括号，`IndentationError` 查缩进，`ModuleNotFoundError` 查相对导入和依赖。包式插件还要在入口导入命令文件 |
| 保存后仍是旧回复 | 日志是否出现 `插件热重载` | 确认改的是已加载目录中的 `.py`。修改下划线开头的文件、配置或资源后手动重载 |
| 私聊、群聊都没反应 | 面板是否收到这条消息，插件是否启用 | 核对「可用机器人」、黑名单、维护开关、`owner_only` 和 `event_types`，再试[最小示例](README.md) |
| 私聊能用，群里不行 | 先在群里 @ 机器人再发指令 | 核对群消息接收范围、`direct_only` 和 [未 @ 消息设置](structure.md#机器人配置) |
| 同一条消息回复两次 | 是否同时保留了新旧处理器，或另一个插件也匹配了该命令 | 用 `^` 和 `$` 限制匹配范围，再按需设置 [`priority` 和 `block`](events.md#匹配顺序) |
| 点击按钮没有反应 | 按钮是输入还是回调，`data` 是否能命中正则 | 对回调处理器显式声明 `event_types=[INTERACTION_CREATE]`。[完整示例](interactions.md#让按钮触发回复) |
| 提示 `NoneType` 没有某个方法 | 出错的是 `ctx`、`bot` 还是接口结果 | 在[导入时保存上下文](structure.md#插件上下文)，确认机器人可见，读取响应前判空 |
| 能进入函数，收不到回复 | 有无漏写 `await`，本次事件是否允许回复 | 查看[返回值](messages.md#返回值)与 [`err_code`](#发送失败与重试)，检查目标 ID、权限和消息类型 |

面板「插件」可以启用、禁用或重载插件。禁用状态保存在框架根目录的 `data/plugins_disabled.json`。

## 记录一次指令的处理过程

**完整示例 · `plugins/check_reply/main.py`**。私聊发送 `测试回复`。正常时可在日志中看到事件类型和发送结果，并收到「已收到测试指令」。测试后可以在面板禁用此插件。

```python
from core.message.event import MESSAGE_TYPES
from core.message.response import extract_message_id
from core.plugin.context import ctx
from core.plugin.decorators import handler


@handler(r'^测试回复$', event_types=MESSAGE_TYPES)
async def check_reply(event, match):
    ctx.log.info('收到测试指令，事件类型为 %s', event.event_type)
    data = await event.reply('已收到测试指令', msg_type=0)
    if not isinstance(data, dict):
        ctx.log.warning('没有回复数据，请检查当前事件的回复条件和发送日志')
    elif extract_message_id(data):
        ctx.log.info('已取得消息 ID')
    else:
        ctx.log.warning('没有消息 ID，err_code=%s', data.get('err_code'))
```

拿不到消息 ID 时，先查看日志再决定是否重发。排查时记录事件类型、错误码和请求追踪号即可，避免输出凭据、整条消息或用户资料。

**片段 · 捕获可预期的异常**。在插件文件顶部导入 `from core.base.logger import PLUGIN, report_error`，下面的代码放进异步处理器，`ctx` 的导入同上。

```python
try:
    text = await ctx.read_data_async('notice.txt')
except OSError as error:
    report_error(PLUGIN, ctx.name, error)
    await event.reply('读取公告失败，请稍后再试。', msg_type=0)
    return
await event.reply(text or '暂无公告', msg_type=0)
```

`report_error` 会写入框架错误中心。只需要在日志中查看异常堆栈时，可在 `except` 内使用 `ctx.log.exception('读取公告失败')`。未捕获的处理器异常也会由框架记录。

## 处理超时

框架最多等待每个处理器 300 秒。同步处理器超时后，框架释放本次分发名额并停止该事件的后续处理链。已经启动的 Python 线程会继续运行，进程正常关闭时会等它返回再释放机器人的资源。因此，插件中的网络请求、渲染和外部命令应设置更短的业务超时。

同步 handler 在线程池中运行。需要 `await` 时用 `async def` 定义 handler，并用 `asyncio.to_thread()` 或 executor 执行同步 I/O，避免阻塞事件循环。后台任务和客户端的清理见[生命周期钩子](structure.md#生命周期钩子)。

## 发送失败与重试

按 [QQ API 调用指南](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/api-call-guide.html) 检查 `err_code`。框架只根据这个字段判断 QQ OpenAPI 业务错误。HTTP 200 也可能包含业务错误。插件应检查返回的 `ok` 或错误码，保留 `trace_id` 便于排查。

- 消息请求层最多重试两次。服务端错误 `50000000` 至 `59999999` 采用指数退避和随机抖动。消息重发需要原有的 `msg_id` 和 `msg_seq`，缺少去重条件时不会因服务端错误自动重发。
- `40011027` 会触发一次凭证刷新。其他业务错误需先修正请求或等待状态改变，插件不要循环重发。
- 框架不会因先前的错误、好友关系、退群记录、主动消息开关或日限额拦截后续发送。新请求由 QQ 平台判定。启用 Union ID 转换时，框架优先使用有效的单聊 OpenID，没有有效映射时沿用调用方传入的 ID。
- 普通回复和主动推送失败时，框架保留原始响应，所有错误码都可以触发 `send_failed`。插件未补救成功且启用了 `message.send_error_response` 时，框架按配置发送一次 `api_error` 模板。模板发送失败不会递归触发补救。
- 图片、语音或视频的 URL 直传失败时，框架尝试下载后改用文件内容上传。两个上传步骤均不直接发送消息。`reply_file()` 直接传 URL 失败时会返回 `None`，需要时可改用本地文件路径。

### 连接中断与凭证续期

- WebSocket 每次连接失败或断开后等待 1 秒再重连，次数不限。主动关闭连接或停用机器人时停止重试。旧配置中的 `reconnect_interval` 和 `max_reconnects` 不再生效。
- 后台凭证续期遇到临时故障时，每轮失败后依次等待 30、60、120、240、300 秒，之后保持 300 秒。凭证有效后恢复正常续期。

### 错误码与本地数据

框架对所有 QQ 机器人 OpenAPI 请求统一处理 `err_code`，包括消息收发、资料查询、群管理、撤回、上传和插件调用。通过 `sender`、`token_manager.get_api_resource()` 或 `await token_manager.get_client()` 取得的共享客户端发起请求时，框架根据请求路径、查询参数和请求体识别目标。请求最终失败后，框架按下表更新当前机器人的 `data.db`，插件无需重复清理。其他错误码可查阅[错误码速查表](../reference/qq-api-errors.json)。

| 错误码 | 框架处理 |
| --- | --- |
| `40011028` | 用户失效时删除 `users` 和 `members` 中的对应记录，并使旧单聊映射失效。群失效时删除群及其成员记录。请求指向单个群成员时只移除该群中的目标成员。 |
| `40054004` | 从好友表 `members` 中移除用户，使旧单聊映射失效，保留用户资料。 |
| `40034101`、`40011026`、`40054003` | 将 `groups_users.in_group` 设为 `0` 并清除机器人在群内的权限，保留群资料和成员记录。 |
| `40054013` | 从 `members` 中移除用户，保留用户资料和单聊映射。 |
| `40011036` | URL 查询参数无效，先核对 `user_id` 等参数。框架不修改用户、好友、群或成员数据。 |
| `40034105` | 将对应群的 `allow_proactive_msg` 设为 `0`，记录平台返回的权限状态。 |
| `40034145`、`40034146` | 记录平台返回的用户或群主动消息日限额错误，不在本地计时。 |

例如，撤回请求 `DELETE /v2/groups/{group_openid}/messages/{message_id}` 返回 `40011028` 时，也会清理该群及其成员。批量请求无法定位唯一失效对象时，只记录错误。并行刷新群资料和机器人状态时，框架等待两个请求完成后统一处理一次，群不存在优先于已退群。第三方站点的响应不会触发关系清理。
