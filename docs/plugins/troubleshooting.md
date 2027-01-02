# 调试与排错

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[按现象排查](#按现象排查) · [记录日志](#记录一次指令的处理过程) · [处理超时](#处理超时) · [发送失败与重试](#发送失败与重试) · [错误码与本地数据](#错误码与本地数据)

## 按现象排查

| 现象 | 先检查 | 下一步 |
| --- | --- | --- |
| 面板里找不到插件 | 路径应为 `plugins/hello/main.py` | 确认扩展名是 `.py`，刷新[插件列表](structure.md#加载规则) |
| 显示「未加载」 | 入口开关是否开启 | 启用或关掉再打开，仍失败则查日志 |
| 报错或显示 0 个处理器 | 日志中首个插件文件名和行号 | 检查语法、缩进、依赖。包式插件的入口需导入命令文件 |
| 保存后回复没变 | 是否出现 `插件热重载` 日志 | 配置、资源和 `_` 开头的文件需手动重载 |
| 私聊、群聊都没反应 | 面板有无消息记录，插件是否启用 | 核对机器人绑定、黑名单、维护、`owner_only` 和 `event_types`，再试[最小示例](README.md) |
| 仅群聊没反应 | 在群里 @ 机器人再试 | 检查接收范围、`direct_only` 和[未 @ 设置](structure.md#群全量消息) |
| 戳一戳没反应 | 从消息记录确认接收者，核对 [`@on_nudge()` 的接收范围](events.md#消息内容与交互事件) | 普通处理器或拦截器中的 `event.is_nudge` 判断移到 `@on_nudge()`。[示例插件](../../plugins/alone/示例插件.py)需取消导入和处理器两处注释 |
| 同一条消息回复两次 | 是否有多个处理器命中 | 用 `^` 和 `$` 限定匹配，按需设置 [`priority` 和 `block`](events.md#匹配顺序) |
| 点击按钮没反应 | 按钮类型、`data` 和正则 | [回调处理器](interactions.md#让按钮触发回复)声明 `event_types=[INTERACTION_CREATE]` |
| `NoneType` 缺少方法 | 哪个对象为空 | [在文件顶部导入上下文](structure.md#插件上下文)，检查机器人和接口返回值 |
| 命中后收不到回复 | 有无 `await`，事件能否回复 | 查[返回值](messages.md#返回值)、[错误码](#发送失败与重试)、目标 ID 和权限 |

默认模板只在处理器和兜底都未命中时发送。检查「机器人配置 → 功能开关」、排除正则和[群静默设置](structure.md#群全量消息)。

| 默认回复范围 | 所需开关 |
| --- | --- |
| 普通消息 | 「无指令回复」`message.send_default_response` |
| 同时包含戳一戳 | 另开「戳一戳触发无指令回复」`message.default_response_on_nudge`（默认关闭） |

## 记录一次指令的处理过程

**完整示例 · `plugins/check_reply/main.py`**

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

私聊发送 `测试回复`，在日志里核对事件类型和消息 ID。重发前检查错误码和追踪号，避免记录凭据、消息正文或用户资料。

捕获已知异常时，在文件顶部导入 `from core.base.logger import PLUGIN, report_error`。

```python
try:
    text = await ctx.read_data_async('notice.txt')
except OSError as error:
    report_error(PLUGIN, ctx.name, error)
    await event.reply('读取公告失败，请稍后再试。', msg_type=0)
    return
await event.reply(text or '暂无公告', msg_type=0)
```

`report_error` 写入错误中心。只需日志堆栈时，在 `except` 内调用 `ctx.log.exception('读取公告失败')`。

## 处理超时

每个处理器最多等待 **300 秒**。网络请求、渲染和外部命令应设更短的超时。

- 同步处理器超时后，本次分发停止，线程仍会运行。正常停机时框架会等线程退出。
- 异步处理器用 `asyncio.to_thread()` 执行同步 I/O。后台任务在[卸载时清理](structure.md#生命周期钩子)。

## 发送失败与重试

即使 HTTP 返回 200，也要检查 `ok` 或 [`err_code`](https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/api-call-guide.html)。保留 `trace_id`，避免循环重发。

| 情况 | 框架行为 |
| --- | --- |
| `50000000` 至 `59999999` | 指数退避并加入随机抖动，消息请求最多重试两次。重发消息需原 `msg_id` 和 `msg_seq` |
| `40011027` | 刷新一次凭证 |
| 图片、语音、视频 URL 上传失败 | 下载后改用文件内容上传。`reply_file()` 失败返回 `None`，可改传本地路径 |
| 回复或主动推送最终失败 | 保留原响应，触发 [`send_failed`](../modules/event-hooks.md#观察消息发送)。补救未成功且开启 `message.send_error_response` 时，按下方规则决定是否发送一次 `api_error` 模板 |

以下[错误模板拦截规则](../../core/message/_status.py)只适用于 [群聊消息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_messages.post.html) 和 [单聊消息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_messages.post.html)。框架根据实际发送路径和最终的 `err_code` 判断，插件向同一会话补救时也适用。频道、子频道和频道私信沿用原有模板配置。

- 群聊中机器人被禁言（`40054002`）、全群禁言（`40054008`）、机器人已退群或群推送达到日限额（`40034146`）。
- 单聊中无好友关系、用户拒收、未开启推送或达到用户日限额（`40034145`）。
- 两类会话中回复已过期、发送限频、无主动推送权限、目标失效、机器人下线或刷新凭证后仍返回 `40011027`。
- 消息已去重、已提交审核或已发出，发送失败提示可能造成误解。

内容过长、Markdown 格式错误等仍按配置提示。

后续发送由 QQ 判定，本地关系、开关和日限额记录不拦截新请求。启用 Union ID 转换时优先用映射的单聊 OpenID，无映射时沿用传入值。

### 连接中断与凭证续期

- WebSocket 断开或建连失败后每隔 1 秒重试，直到主动关闭或停用机器人。旧配置 `reconnect_interval`、`max_reconnects` 无效。
- 凭证续期失败后依次等待 30、60、120、240、300 秒，此后每 300 秒重试，成功后恢复正常续期。

### 错误码与本地数据

QQ OpenAPI 请求最终失败后，框架按下表更新当前机器人的 `data.db`。通过 `sender` 或 `token_manager` 的共享客户端发起的请求都适用。其他错误见[速查表](../reference/qq-api-errors.json)。

| 错误码 | 框架处理 |
| --- | --- |
| `40011028` | 用户失效时删除 `users` 和 `members` 中的对应记录，并使旧单聊映射失效。群失效时删除群及其成员记录。请求指向单个群成员时只移除该群中的目标成员。 |
| `40054004`、`40054013` | 无好友关系或用户拒收（拉黑）时，从好友表 `members` 中移除用户，使旧单聊映射失效，保留用户资料。 |
| `40034101`、`40011026`、`40054003` | 将 `groups_users.in_group` 设为 `0` 并清除机器人在群内的权限，保留群资料和成员记录。 |
| `40011036` | URL 查询参数无效，先核对 `user_id` 等参数。框架不修改用户、好友、群或成员数据。 |
| `40034105` | 将对应群的 `allow_proactive_msg` 设为 `0`，记录平台返回的权限状态。 |
| `40034145`、`40034146` | 记录平台返回的用户或群主动消息日限额错误，不在本地计时。 |

- `40011028` 按请求目标清理。群消息撤回失败也可能清理整个群。批量请求无法确定唯一目标时只记错误。
- 并行刷新群资料和状态时，两个请求结束后统一处理，群不存在优先于已退群。第三方响应不触发清理。
