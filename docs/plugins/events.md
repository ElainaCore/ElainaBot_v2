# 事件与处理器

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[处理器参数](#处理器参数) · [事件类型](#事件类型) · [Event 字段](#event-字段) · [匹配顺序](#匹配顺序) · [拦截与兜底](#拦截与兜底)

## 把指令限定在特定场景

**完整示例 · `plugins/scene_demo/main.py`**

```python
from core.message.event import MESSAGE_TYPES
from core.plugin.decorators import handler


@handler(r'^当前场景$', name='场景测试', event_types=MESSAGE_TYPES, group_only=True)
async def show_scene(event, match):
    await event.reply('这是群聊', msg_type=0)
```

群里 @ 机器人发 `当前场景`，应收到「这是群聊」。私聊不触发。

| 场景 | 替换示例中的筛选参数 |
| --- | --- |
| 所有普通消息 | `event_types=MESSAGE_TYPES` |
| 仅 QQ 单聊 | `event_types=['C2C_MESSAGE_CREATE']` |
| 仅群内的机器人主人 | `event_types=MESSAGE_TYPES, group_only=True, owner_only=True` |
| [按钮点击](interactions.md#让按钮触发回复) | `event_types=['INTERACTION_CREATE']`，正则匹配按钮的 `data` |
| [入群申请](groups.md#入群申请事件) | `event_types=['GROUP_JOIN_REQUEST']`，正则用 `r'.*'` |

## 处理器参数

`@handler(pattern, ...)` 支持同步和异步函数。`event` 是事件，`match` 是 `re.Match` 对象。除正则外，参数按名称传入。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `pattern` | 必填 | 正则表达式，使用 `re.DOTALL` 编译并通过 `search()` 匹配 |
| `name` | 函数名 | Web 面板和日志中的处理器名称 |
| `desc` | 空字符串 | 功能描述 |
| `priority` | `0` | 数字越大越先匹配、先执行 |
| `owner_only` | `False` | 校验当前机器人的 `owner_ids`，群管理员不自动获得权限 |
| `group_only` | `False` | 仅群聊场景 |
| `direct_only` | `False` | 私聊场景，含频道私信 |
| `channel_only` | `False` | 频道场景，含频道私信 |
| `nudge_self_only` | `False` | 旧写法。`True` 仅匹配戳当前机器人的事件，保留 `(event, match)` 和一次正则匹配。新代码用 `@on_nudge()` |
| `event_types` | `None` | 传列表或集合，如 `[C2C_MESSAGE_CREATE]`。单个字符串会被拆成字符 |
| `cooldown` | `0` | 兼容参数，限频需自行实现 |
| `ignore_at_check` | `False` | 允许匹配框架已收到的未 @ 群消息，无法让平台额外下发消息 |
| `block` | `False` | 命中后停止收集排在后面的处理器，包括同优先级 |
| `fallback` | `False` | 普通消息未命中时[兜底](#拦截与兜底)，可传 `True` 或同步判断函数 |

### 常用正则

| 规则 | 示例输入 | 能取到的内容 |
| --- | --- | --- |
| `r'^帮助$'` | `帮助` | `match.group(0)` 是「帮助」 |
| `r'^天气\s+(\S+)$'` | `天气 上海` | `match.group(1)` 是「上海」 |
| `r'^加法\s+(\d+)\s+(\d+)$'` | `加法 12 30` | `match.groups()` 是 `('12', '30')`，计算前用 `int()` 转换 |
| `r'签到'` | `取消签到` | 也会命中，因为默认用 `search()` 查找子串 |

`.*` 也匹配空串和换行。监听通知时用 `event_types` 限定事件。

## 事件类型

[`MESSAGE_TYPES`](../../core/message/event.py) 包含下表前六种。WebSocket 接收频道事件需开启 `websocket.subscribe_channel_events`。

| 分类 | 常量 | 含义 |
| --- | --- | --- |
| 群消息 | `GROUP_AT_MESSAGE_CREATE` | 群聊 @ 机器人消息 |
| 群消息 | `GROUP_MESSAGE_CREATE` | 群聊全量消息 |
| 私聊 | `C2C_MESSAGE_CREATE` | 单聊消息 |
| 频道 | `AT_MESSAGE_CREATE` | 频道 @ 机器人消息 |
| 频道 | `MESSAGE_CREATE` | 频道公开消息 |
| 频道 | `DIRECT_MESSAGE_CREATE` | 频道私信 |
| 交互 | `INTERACTION_CREATE` | 按钮或其他交互回调 |
| 群生命周期 | `GROUP_ADD_ROBOT` / `GROUP_DEL_ROBOT` | 机器人加入或退出群 |
| 群生命周期 | `GROUP_MEMBER_ADD` / `GROUP_MEMBER_REMOVE` | 用户加入或退出群 |
| 群管理 | `GROUP_JOIN_REQUEST` | 用户提交入群申请 |
| 单聊状态 | `C2C_MSG_REJECT` / `C2C_MSG_RECEIVE` | 用户关闭或开启[单聊推送](messages.md#单聊推送资格) |
| 群状态 | `GROUP_BOT_PROACTIVE_MSG_CHANGE` | 机器人主动消息开关变更 |
| 群状态 | `GROUP_BOT_RECV_SCOPE_CHANGE` | 机器人接收消息范围变更 |
| 群状态 | `GROUP_MEMBER_ROLE_CHANGE` | 机器人自身群角色变更 |
| 群状态 | `GROUP_BOT_PERMISSION_CHANGE` | 一项或多项管理员权限变更 |
| 好友 | `FRIEND_ADD` / `FRIEND_DEL` | 添加或删除机器人好友 |
| 订阅 | `SUBSCRIBE_MESSAGE_STATUS` | 用户开启或关闭消息订阅 |

省略 `event_types` 或传空列表时，`@handler` 默认匹配普通消息、回调和通知。

- `MESSAGE_REACTION_ADD`、`MESSAGE_REACTION_REMOVE`、`GUILD_UPDATE` 只记日志。
- 开启「回调事件需显式订阅」后，每个回调处理器都要声明 [`INTERACTION_CREATE`](interactions.md#让按钮触发回复)。
- 黑名单或维护模式拦截消息和回调时，仍可显式订阅入退群等通知。`owner_only` 仍会校验发起人。

### 消息内容与交互事件

聊天兜底用 `@handler(r'^.+$', event_types=MESSAGE_TYPES, fallback=True)`，避免把按钮数据和通知当作聊天。

| 收到的内容 | 框架如何分发 |
| --- | --- |
| 文本 `0`、ARK 卡片 `3`、并行消息 `101`、聊天记录 `102`、引用消息 `103` | 走普通消息处理器。图片、语音和文件等附件见 `event.attachments` |
| <a name="戳一戳"></a>戳一戳（顶层 `message_type=104`） | [单聊](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/c2c_message_create.html)、[群 @](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_at_message_create.html) 和[群全量](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_message_create.html)均由 `@on_nudge()` 接收。引用中的 `104` 不触发 |
| 用户点击[单聊自动建议](messages.md#单聊自动建议) | QQ 将建议文字作为用户消息发送，可能匹配普通指令和聊天兜底 |
| [指令按钮](interactions.md#按钮字段)填入或自动发送的文字 | 发出后按消息处理，转为回调的按钮除外 |
| 回调按钮、快捷菜单回调、消息反馈 | 属于 `INTERACTION_CREATE`，可用 `event.interaction_data` 查看原始交互数据 |
| 入退群、好友或订阅状态变化 | 各有独立的通知类型，建议在 `event_types` 中逐项声明 |

例如，在 `plugins/nudge/main.py` 中回复戳当前机器人的事件。无需额外订阅或开启面板开关，文案为空也能触发。

```python
from core.plugin.decorators import on_nudge


@on_nudge()
async def reply_to_nudge(event):
    await event.reply('我在呢！', msg_type=0)
```

`@on_nudge()` 只传 `event`，支持同步和异步函数。名称、权限和优先级同 [`@handler`](#处理器参数)。

- 用 `direct_only=True` 限单聊，`group_only=True` 限群聊，`event_types=['GROUP_MESSAGE_CREATE']` 限群全量。
- 默认只响应戳机器人（`self_only=True`）。设为 `False` 也接收戳其他成员的事件，后者仍受[未 @ 设置](structure.md#群全量消息)限制，可加 `ignore_at_check=True` 跳过检查。

平台字段见 [QQ 消息类型](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/type/overview.html)和[互动事件](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/interaction_create.html)。

## Event 字段

`event` 是 `core.message.event.Event` 实例。OpenID 由平台提供，不能用 QQ 号代替。

### 消息与身份

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `event.appid` | `str` | 当前机器人 AppID |
| `event.event_kind` | `str` | 框架分发类别，普通消息为 `message`，戳一戳为 `nudge`，按钮回调为 `interaction`，其余为 `notification` |
| `event.event_type` | `str` | 平台原始事件类型，例如 `GROUP_MESSAGE_CREATE` |
| `event.event_id` | `str` | 事件 ID |
| `event.message_id` | `str` | 消息 ID |
| `event.message_type` | `int 或 None` | 平台消息内容类型，如引用消息为 `103`，戳一戳为 `104` |
| `event.ark_data` | `dict` | 平台 Ark 消息数据，包含 `ark_type`、`ark_name`、`fields` 等，缺省为 `{}` |
| `event.ark_type` | `str` | `ark_data.ark_type`，如图片为 `picture`，缺省为空字符串 |
| `event.nudge` | `dict` | 戳一戳的原始 `d.nudge`，缺失或无效时为 `{}` |
| `event.nudge_from` / `event.nudge_to` | `dict` | 发起者和接收者，缺失时为 `{}`。单聊取 `user_openid`，群聊取 `member_openid`、`member_nickname` |
| `event.nudge_action` | `str` | 动作文字，缺失时为 `''`。完整文案在 `event.content` |
| `event.user_id` | `str` | 按身份配置转换。存用户数据时用 `appid` 和 `user_id` 区分，群内数据再加 `group_id` |
| `event.raw_user_id` | `str` | 原始标识。群消息通常为群成员 OpenID，退群时优先取 `member_openid` |
| `event.user_openid` | `str` | 单聊取 `author.user_openid`，缺失时用 `author.id`。退群时取可选的 `user_openid` |
| `event.union_openid` | `str 或 None` | 跨机器人统一用户 ID，可能为空 |
| `event.username` | `str` | 用户昵称，未提供时为空字符串 |
| `event.avatar` | `str` | 发送者头像 URL，来自 `d.author.avatar`，缺失或类型无效时为空字符串 |
| `event.member_nickname` | `str` | 群内的用户昵称，未提供时为空字符串 |
| `event.group_id` | `str 或 None` | 当前机器人的群 OpenID，用于回复、撤回、上传和群管理 |
| `event.union_group_openid` | `str` | 跨机器人关联同一群，缺失时为空字符串 |
| `event.guild_id` | `str 或 None` | 频道服务器 ID |
| `event.channel_id` | `str 或 None` | 频道 ID |
| `event.content` | `str` | 供处理器匹配的文本 |
| `event.raw_content` | `str` | 原始消息文本 |
| `event.attachments` | `list` | 消息顶层附件列表 |
| `event.image_url` | `str 或 None` | 顶层 `attachments` 中的首个图片地址 |
| `event.msg_elements` | `list` | 平台原始消息元素 |
| `event.parallel_message` | `dict` | 复合消息数据，子消息位于 `msg_nodes`，无数据时为空字典 |
| `event.member_role` | `str` | 发送者群身份，如 `admin`、`owner` |
| `event.bot_member_role` | `str` | 从 mentions 或群角色变更事件中解析出的机器人群身份 |
| `event.message_reference_id` | `str` | 当前消息可引用的 REFIDX |
| `event.interaction_data` | `dict 或 None` | 交互回调数据 |
| `event.subscribe_results` | `list` | 订阅状态变化结果 |
| `event.raw` | `dict 或 None` | 原始事件载荷，处理链结束后可能被释放 |
| `event.error` | `dict 或 None` | 最近一次媒体上传最终失败时的首个错误响应。上传成功或没有错误响应时为 `None` |

开启 `dedup.enabled` 后，单聊还按发送者和 `message_scene.ext` 里的 `msg_idx` 去重。

群 @、群全量和单聊可直接识别 Ark 图片。复合消息需逐项读取 `event.msg_elements`。

```python
if event.ark_type == 'picture':
    picture_fields = event.ark_data.get('fields')
    print(picture_fields)
```

### 入群申请字段

| 字段 | 说明 |
| --- | --- |
| `event.join_request_id` | 入群申请 ID |
| `event.apply_at` | 申请时间 |
| `event.apply_source` | 申请来源 |
| `event.invited_by` | 邀请人 OpenID，可能为空 |
| `event.verify_info` | 平台验证信息原始对象 |
| `event.verify_method` | 验证方式，例如 `admin_review_qa` |
| `event.review_qa_list` | 管理员审核问答列表，每项包含 `question` 和 `answer` |
| `event.auto_approved` | 自动审批通过信息，通过策略自动入群时包含 `strategy_id` |

### 场景与提及

| 字段 | 说明 |
| --- | --- |
| `event.is_group` / `is_direct` / `is_channel` | 当前会话场景 |
| `event.is_interaction` | 是否为交互回调 |
| `event.is_lifecycle` | 是否为生命周期事件 |
| `event.is_bot` | 发送者是否为机器人 |
| `event.is_nudge` | 是否为戳一戳事件 |
| `event.is_nudge_self` | 是否戳当前机器人。`nudge.to.is_you` 缺省时单聊为真，群聊为假。无接收者时均为假 |
| `event.is_at_self` | 是否实际 @ 当前机器人 |
| `event.is_at_other_bot` | 是否 @ 其他机器人 |
| `event.is_at_other_user` | 是否 @ 其他用户 |
| `event.is_at_all` | 是否 @ 全体成员 |
| `event.mentions` | 原始 mentions 列表，群场景可读取平台提供的 `member_openid` 和 `member_nickname` |

`event.get()` 按路径读取原始事件，字段不存在时返回 `None`。

```python
chat_type = event.chat_type  # group / direct / channel / unknown
chat_id = event.chat_id
author_id = event.get('d/author/id')
sender = event.sender
```

后台任务只保存需要的 ID 和业务字段，处理结束后 `event.raw` 可能被释放。

## 匹配顺序

以 `r'^你好$'` 收到 `/你好` 为例，每步未命中才进入下一步。

1. 检查黑名单和维护设置，运行消息拦截器。
2. 用原文 `/你好` 匹配普通处理器。
3. 去掉开头的 `/` 重试。此时 `match.group(0)` 为 `你好`，`event.content` 仍为 `/你好`。原文没有 `/` 时则加上它重试。
4. 用原文匹配兜底处理器。仍未命中时，按场景和 `message.send_default_response` 决定是否回复。

同轮命中多个处理器时按优先级从高到低执行。`return` 只结束当前函数，`block=True` 才会阻止收集后续处理器。

[事件分发器](../../core/plugin/_dispatch.py)对按钮、通知和戳一戳跳过消息拦截器与斜杠重试。

- 按钮和通知只匹配一次。
- 戳一戳按优先级执行 `@on_nudge`，支持 `block`，单独匹配 `fallback`，不计入指令次数。

## 拦截与兜底

拦截器作用于所有适用插件。返回 `True` 即停止本次消息分发。

```python
from core.plugin.decorators import interceptor


@interceptor(priority=100)
async def filter_keywords(event):
    if '违禁词' in (event.content or ''):
        await event.reply('消息包含不可用内容', msg_type=0)
        return True
    return False
```

### 让高优先级指令先处理

下例只回复「系统正常」。移除第一个处理器的 `block=True` 后，两个处理器都会运行。

```python
from core.message.event import MESSAGE_TYPES
from core.plugin.decorators import handler


@handler(r'^测试状态$', priority=10, block=True, event_types=MESSAGE_TYPES)
async def system_status(event, match):
    await event.reply('系统正常', msg_type=0)


@handler(r'^测试状态$', priority=0, event_types=MESSAGE_TYPES)
async def business_status(event, match):
    await event.reply('业务正常', msg_type=0)
```

### 给未识别的单聊消息提供提示

```python
from core.plugin.decorators import handler


@handler(r'^.+$', event_types=['C2C_MESSAGE_CREATE'], fallback=True)
async def show_help(event, match):
    await event.reply('可以试试「你好」或「问候 小明」。', msg_type=0)
```

`fallback` 也可传同步函数，如 `lambda event: event.is_direct`。返回 `True` 参与兜底，`False` 参与常规匹配。
