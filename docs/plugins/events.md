# 事件与处理器

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[处理器参数](#处理器参数) · [事件类型](#事件类型) · [Event 字段](#event-字段) · [戳一戳](#戳一戳) · [匹配顺序](#匹配顺序) · [拦截与兜底](#拦截与兜底)

## 把指令限定在特定场景

**完整示例 · `plugins/scene_demo/main.py`**。在群里 @ 机器人发送 `当前场景`，应收到「这是群聊」。私聊时这条指令不会触发。

```python
from core.message.event import MESSAGE_TYPES
from core.plugin.decorators import handler


@handler(r'^当前场景$', name='场景测试', event_types=MESSAGE_TYPES, group_only=True)
async def show_scene(event, match):
    await event.reply('这是群聊', msg_type=0)
```

需要改变触发范围时，替换上面装饰器的参数，并同步修改回复文字。

| 想接收的内容 | 限制方式 |
| --- | --- |
| 所有普通消息 | `event_types=MESSAGE_TYPES`，去掉 `group_only=True` |
| 只收 QQ 单聊 | `event_types=['C2C_MESSAGE_CREATE']`，去掉 `group_only=True`。单独使用 `direct_only=True` 也能匹配频道私信 |
| 只在当前机器人被戳时回复 | 用 [`@on_nudge()`](#戳一戳) 装饰只接收 `event` 的函数，可加 `group_only=True` 限定群聊 |
| 只让机器人主人在群里使用 | 在原例加 `owner_only=True`。框架检查当前机器人的 `owner_ids`，群管理员不会自动成为机器人主人 |
| 按钮点击 | `event_types=['INTERACTION_CREATE']`，正则匹配按钮的 `data`。[完整示例](interactions.md#让按钮触发回复) |
| 入群申请 | `event_types=['GROUP_JOIN_REQUEST']`，用 `r'.*'` 接收通知。[示例与字段](groups.md#入群申请事件) |

## 处理器参数

从 `core.plugin.decorators` 导入 `handler`。第一个参数填匹配规则，其余参数按名称填写。`event_types` 接受列表或集合，只有一个事件也要加方括号，直接传字符串会被拆成单个字符。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `pattern` | 必填 | 正则表达式，使用 `re.DOTALL` 编译并通过 `search()` 匹配 |
| `name` | 函数名 | Web 面板和日志中的处理器名称 |
| `desc` | 空字符串 | 功能描述 |
| `priority` | `0` | 数字越大越先匹配、先执行 |
| `owner_only` | `False` | 仅允许当前机器人配置的主人触发，按钮回调与其他事件也检查发起人 |
| `group_only` | `False` | 仅群聊场景 |
| `direct_only` | `False` | 私聊场景，含频道私信 |
| `channel_only` | `False` | 频道场景，含频道私信 |
| `nudge_self_only` | `False` | 旧插件兼容参数。设为 `True` 时只进入[戳一戳](#戳一戳)分发，保留 `(event, match)` 签名 |
| `event_types` | `None` | 只接收指定事件类型 |
| `cooldown` | `0` | 仅为兼容旧插件保留，设置后不会自动限制触发频率 |
| `ignore_at_check` | `False` | 允许匹配框架已收到的未 @ 群消息，无法让平台额外下发消息 |
| `block` | `False` | 命中后停止收集排在后面的处理器，包括同优先级 |
| `fallback` | `False` | 设为 `True` 时仅在普通消息未命中后匹配。也可传入 `Callable[[Event], bool]` |

消息和按钮回调都遵循黑名单与维护设置。需要在维护期间或屏蔽用户命令期间继续观察入群、退群等平台通知的插件，应在 `event_types` 中显式订阅相应通知。带有 `owner_only=True` 的通知处理器仍要求事件包含已配置的主人身份。

### 常用正则

| 规则 | 示例输入 | 能取到的内容 |
| --- | --- | --- |
| `r'^帮助$'` | `帮助` | `match.group(0)` 是「帮助」 |
| `r'^天气\s+(\S+)$'` | `天气 上海` | `match.group(1)` 是「上海」 |
| `r'^加法\s+(\d+)\s+(\d+)$'` | `加法 12 30` | `match.groups()` 是 `('12', '30')`，计算前用 `int()` 转换 |
| `r'签到'` | `取消签到` | 也会命中，因为默认用 `search()` 查找子串 |

`match.group(0)` 返回这次匹配的整体，括号捕获的参数从 `1` 开始编号。`.*` 可以匹配换行和空字符串，监听通知时要同时指定事件类型。

## 事件类型

常量定义见 [core/message/event.py](../../core/message/event.py)。`MESSAGE_TYPES` 包含下表前六种消息。`event_types` 只筛选框架已收到的事件。使用 WebSocket 接收频道事件时，还需检查 `websocket.subscribe_channel_events`。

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
| 单聊状态 | `C2C_MSG_REJECT` / `C2C_MSG_RECEIVE` | 用户关闭或开启主动消息推送 |
| 群状态 | `GROUP_BOT_PROACTIVE_MSG_CHANGE` | 机器人主动消息开关变更 |
| 群状态 | `GROUP_BOT_RECV_SCOPE_CHANGE` | 机器人接收消息范围变更 |
| 群状态 | `GROUP_MEMBER_ROLE_CHANGE` | 机器人自身群角色变更 |
| 群状态 | `GROUP_BOT_PERMISSION_CHANGE` | 一项或多项管理员权限变更 |
| 好友 | `FRIEND_ADD` / `FRIEND_DEL` | 添加或删除机器人好友 |
| 订阅 | `SUBSCRIBE_MESSAGE_STATUS` | 用户开启或关闭消息订阅 |

单聊推送默认开启，新增和迁移的好友记录默认使用 `members.allow_proactive_msg=1`。开关事件本身能确认好友关系，首次收到也会补齐好友记录。关闭推送时该字段设为 `0`，重新开启时恢复为 `1`，两种操作都保留单聊映射。批量推送请筛选 `allow_proactive_msg=1`。使用 `await bot.log_service.can_push_to_friend(user_id)` 可按单聊 OpenID 或已映射的 Union ID 检查名单资格。平台返回 `40054013` 时按删除好友处理。

省略 `event_types` 或传入空列表时，普通 `@handler` 参与消息、按钮和通知的匹配，要求显式订阅的情况除外。[戳一戳](#戳一戳)独立分发，即使指定 `MESSAGE_TYPES` 或单独指定来源事件也不会交给普通处理器。`MESSAGE_REACTION_ADD`、`MESSAGE_REACTION_REMOVE` 和 `GUILD_UPDATE` 只由框架记录，不会分发给插件处理器。

在面板「机器人配置 → 消息处理」可以开启「回调事件需显式订阅」（`message.interaction_explicit_only`，默认 `false`）。开启后，每个接收回调的处理器都要单独在 `event_types` 中声明 `INTERACTION_CREATE`。保存后只影响该机器人后续的回调事件。[按钮示例](interactions.md#让按钮触发回复)

### 消息内容与交互事件

写 AI 聊天、关键词回复等会匹配大段文字的插件时，建议用 `@handler(r'^.+$', event_types=MESSAGE_TYPES, fallback=True)`。这样按钮数据和入退群通知不会触发聊天。需要进一步区分来源时，可以按下表选择处理器。

| 收到的内容 | 框架如何分发 |
| --- | --- |
| 文本 `0`、ARK 卡片 `3`、并行消息 `101`、聊天记录 `102`、引用消息 `103` | 走普通消息处理器。图片、语音和文件等附件见 `event.attachments` |
| 单聊、群 @ 或群全量消息的顶层 `message_type=104` | 仅走 [`@on_nudge()`](#戳一戳)。引用内容里出现 `104` 不会再次触发戳一戳 |
| 用户点击[单聊自动建议](messages.md#单聊自动建议) | QQ 将建议文字作为用户消息发送，可能匹配普通指令和聊天兜底 |
| [指令按钮](interactions.md#按钮字段)填入或自动发送的文字 | 实际发送后按消息处理。启用 `message.button_enter_to_send` 时，框架会把带 `enter=True` 的 `type=2` 按钮转成回调按钮 |
| 回调按钮、快捷菜单回调、消息反馈 | 属于 `INTERACTION_CREATE`，可用 `event.interaction_data` 查看原始交互数据 |
| 入退群、好友或订阅状态变化 | 各有独立的通知类型，建议在 `event_types` 中逐项声明 |

平台字段详见 [QQ 单聊消息事件](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/c2c_message_create.html)、[发送单聊消息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_messages.post.html)、[消息类型](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/type/overview.html) 和 [互动事件](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/interaction_create.html)。

## Event 字段

处理器收到的 `event` 是一个 `core.message.event.Event` 对象。`@handler` 还会收到正则匹配结果 `match`（`re.Match`）。OpenID 是平台提供的标识，不能直接用 QQ 号代替。按用途选字段，尤其要区分群成员 OpenID 和单聊 OpenID。

| 我要做什么 | 用哪个字段 |
| --- | --- |
| 取指令参数 | `match.group(1)`，前提是正则写了第一个捕获组 |
| 查看清洗后的消息或原文 | `event.content` 或 `event.raw_content` |
| 在当前机器人下为用户保存积分 | `event.appid` 和 `event.user_id`，群内独立积分还要区分 `event.group_id` |
| 查询群里发指令的人 | 群消息中的 `event.group_id` 和 `event.raw_user_id` |
| 查询单聊用户资料 | 单聊消息中的 `event.user_openid` |
| 获取消息里的第一张图片 | `event.image_url`，没有图片时先判空 |

### 消息与身份

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `event.appid` | `str` | 当前机器人 AppID |
| `event.event_kind` | `str` | 框架分发类别，普通消息为 `message`，戳一戳为 `nudge`，按钮回调为 `interaction`，其余为 `notification` |
| `event.event_type` | `str` | 平台原始事件类型，例如 `GROUP_MESSAGE_CREATE` |
| `event.event_id` | `str` | 事件 ID |
| `event.message_id` | `str` | 消息 ID |
| `event.message_type` | `int 或 None` | 平台消息内容类型，如引用消息为 `103`，[戳一戳](#戳一戳)为 `104` |
| `event.ark_data` | `dict` | 平台 Ark 消息数据，包含 `ark_type`、`ark_name`、`fields` 等，缺省为 `{}` |
| `event.ark_type` | `str` | `ark_data.ark_type`，如图片为 `picture`，缺省为空字符串 |
| `event.user_id` | `str` | 按身份配置转换后的用户 ID |
| `event.raw_user_id` | `str` | 当前场景的原始标识。群消息中通常为群成员 OpenID |
| `event.user_openid` | `str` | 单聊发送者的用户 OpenID，或退群事件提供的用户 OpenID |
| `event.union_openid` | `str 或 None` | 跨机器人统一用户 ID，可能为空 |
| `event.username` | `str` | 用户昵称，未提供时为空字符串 |
| `event.avatar` | `str` | 发送者头像 URL，来自 `d.author.avatar`，缺失或类型无效时为空字符串 |
| `event.member_nickname` | `str` | 群内的用户昵称，未提供时为空字符串 |
| `event.group_id` | `str 或 None` | 群 OpenID |
| `event.union_group_openid` | `str` | 跨机器人统一群 ID，来自 `d.union_group_openid`，未提供时为空字符串 |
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
| `event.error` | `dict 或 None` | 上一次媒体上传失败响应 |

单聊中，`event.user_openid` 优先取 `author.user_openid`，缺失时取 `author.id`。启用 `dedup.enabled` 后，单聊还会按发送者和 `message_scene.ext` 中的 `msg_idx` 去重。

`GROUP_MEMBER_REMOVE` 的 `event.raw_user_id` 优先读取 `member_openid`，供群成员管理使用。平台另有提供 `user_openid` 时，可通过 `event.user_openid` 获取，缺失时为空字符串。

群消息、群交互和群生命周期事件可用 `event.union_group_openid` 跨机器人关联同一群。回复、撤回、媒体上传和群管理使用当前机器人的 `event.group_id`。

群 @ 消息、群全量消息和单聊消息支持通过 `event.ark_type` 识别 Ark 图片。

```python
if event.ark_type == 'picture':
    picture_fields = event.ark_data.get('fields')
    print(picture_fields)
```

复合消息的 Ark 数据需从 `event.msg_elements` 逐项读取。

### 戳一戳

**完整示例 · `plugins/nudge/main.py`**。在 QQ 单聊或群里戳机器人，它会回复一条普通文本。`@on_nudge()` 只接收 `event`，即使文案为空也能触发。直接发送「小华戳了戳你」仍按普通文字处理。

```python
from core.plugin.decorators import on_nudge


@on_nudge(name='回应戳一戳')
async def reply_to_nudge(event):
    sender = event.nudge_from
    name = sender.get('member_nickname') or sender.get('username')
    await event.reply(f'{name}，我在呢！' if name else '我在呢！', msg_type=0)
```

QQ 通过原来的 [单聊](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/c2c_message_create.html)、[群 @](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_at_message_create.html) 和 [群全量](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_message_create.html) 消息事件下发戳一戳，无需额外订阅。`104` 是接收时的 `message_type`。回复文本使用 `msg_type=0`。

| 字段 | 说明 |
| --- | --- |
| `event.is_nudge` | 以上三类事件中，`message_type == 104` 时为 `True` |
| `event.is_nudge_self` | 当前机器人是否被戳。单聊收到有效的接收者信息时，缺省的 `is_you` 按 `True` 处理。群聊要求 `nudge.to.is_you` 明确为 `True`。缺少接收者时返回 `False` |
| `event.nudge` | 平台提供的 `d.nudge` 字典，缺失或格式无效时为 `{}` |
| `event.nudge_from` / `event.nudge_to` | 发起者和接收者字典，缺失或格式无效时为 `{}`。单聊取 `user_openid`，群聊取 `member_openid`，群昵称取 `member_nickname` |
| `event.nudge_action` | 动作文案，例如「戳一戳」，缺失时为空字符串。`event.content` 仍是整条消息的文案 |

当 `event.event_kind == 'nudge'` 时，框架只分发一次。普通消息拦截器、指令正则、斜杠重试和普通消息的 `fallback` 都会跳过。机器人绑定、黑名单、维护模式和主人权限仍生效。面板在插件详情中单列「戳一戳」，收到的事件保留在消息记录中，处理器不会计入指令次数。

| 需要的范围 | 装饰器 |
| --- | --- |
| 仅戳当前机器人，包含单聊、群 @ 和群全量 | `@on_nudge()`，默认 `self_only=True` |
| 仅 QQ 单聊 | `@on_nudge(direct_only=True)` |
| 仅群 @ 和群全量 | `@on_nudge(group_only=True)` |
| 仅群全量模式 | `@on_nudge(event_types=['GROUP_MESSAGE_CREATE'])` |
| 包含戳其他群成员的事件 | `@on_nudge(group_only=True, self_only=False)` |

群全量模式下，即使关闭 `non_at_message.enabled` 且群不在白名单里，戳当前机器人也能触发处理器。`event.is_at_self` 仍只表示实际的 @。戳其他成员时仍检查未 @ 消息设置。要接收平台已下发的全部群内戳一戳，可再加 `ignore_at_check=True`。

`@on_nudge` 支持同步或异步函数，`name`、`desc`、`owner_only`、`priority` 和 `block` 与 `@handler` 用法相同。只有非兜底戳一戳处理器均未命中时，才会运行 `fallback=True` 的处理器。`fallback` 也可以是接收 `event` 的同步判断函数。[示例插件](../../plugins/alone/示例插件.py)中的戳一戳回复默认已注释，启用时请一并取消 `on_nudge` 导入和处理器的注释。

**迁移旧插件**。原有 `@handler(r'', nudge_self_only=True)` 会自动进入戳一戳分发，保留 `(event, match)` 签名和对 `event.content` 的一次正则匹配。以前在普通处理器或拦截器中检查 `event.is_nudge` 的插件，需要把这段逻辑移到单独的 `@on_nudge()` 函数。要阻止后续戳一戳处理器执行，可设置 `priority` 和 `block=True`。

框架始终启用戳一戳事件。插件使用 `@on_nudge()` 即可接收，无需在面板开启。

「机器人配置 → 功能开关 → 戳一戳触发无指令回复」（`message.default_response_on_nudge`）默认关闭，不影响插件回复。若希望戳一戳处理器（含兜底）均未命中时发送默认模板，请同时开启此项和「无指令回复」（`message.send_default_response`）。排除正则和群全量模式的静默设置仍然生效。

「消息记录」居中显示发起者、动作和接收者，支持按双方昵称或动作搜索。关闭「记录消息原始响应」时，新记录仍保存这三项显示信息和是否戳到当前机器人的标记。旧记录缺少结构化信息时按原文显示。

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
| `event.is_at_self` | 是否 @ 当前机器人 |
| `event.is_at_other_bot` | 是否 @ 其他机器人 |
| `event.is_at_other_user` | 是否 @ 其他用户 |
| `event.is_at_all` | 是否 @ 全体成员 |
| `event.mentions` | 原始 mentions 列表，群场景可读取平台提供的 `member_openid` 和 `member_nickname` |

以下片段放在处理器内。`event.get()` 按路径读取原始事件，字段不存在时返回 `None`。

```python
chat_type = event.chat_type  # group / direct / channel / unknown
chat_id = event.chat_id
author_id = event.get('d/author/id')
sender = event.sender
```

不要在后台任务中长期保留完整 `event`。需要延迟处理时，复制必要的 ID 和业务字段即可。

## 匹配顺序

下面以发送 `/你好` 为例，假设处理器写的是 `r'^你好$'`。

1. 框架检查黑名单、维护设置，随后运行适用于该机器人的消息拦截器。
2. 按优先级尝试普通处理器，先匹配 `/你好`。如果另一个处理器已经匹配，这一轮就会处理消息。
3. 第一轮无人匹配时，框架去掉开头的 `/` 再试一次。输入没有 `/` 时则尝试加上它。此时 `match.group(0)` 可以是 `你好`，`event.content` 仍为 `/你好`。
4. 两轮都未命中时，才用原匹配文本尝试 `fallback=True` 的处理器。仍未命中时，部分场景可根据 `message.send_default_response` 发送默认回复。

每轮都会检查机器人绑定、事件类型、会话场景、正则和主人权限。多个处理器命中时按优先级从高到低依次执行。函数中的 `return` 只结束当前函数。需要停止收集后续处理器时用 `block=True`。

按钮回调和平台通知直接按事件内容匹配，跳过消息拦截器、斜杠兼容和分阶段兜底。具体实现见[事件分发器](../../core/plugin/_dispatch.py)。

## 拦截与兜底

以下是独立的文件级片段。拦截器会影响其他插件，只在需要全局过滤消息时使用。它返回 `True` 就会结束本次消息分发。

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

`fallback` 也可传同步函数，例如 `fallback=lambda event: event.is_direct`。返回 `False` 会让这个处理器参加普通匹配。想完全禁用它时，应禁用处理器所在插件或文件。
