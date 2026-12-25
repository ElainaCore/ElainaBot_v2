# 群管理 API

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[权限与接口](#权限与接口概览) · [群资料](#群资料与本地记录) · [入群申请](#入群申请事件) · [审批](#查询与审批入群申请) · [群成员](#群成员管理) · [禁言](#群禁言) · [返回值](#返回值与错误处理) · [公告与状态](#群公告与机器人状态事件)

## 先试一个只读指令

群里 @ 机器人发 `本群名称`。缺少本地记录时，在面板刷新群资料后重试。

**完整示例 · `plugins/group_demo/main.py`**

```python
from core.message.event import MESSAGE_TYPES
from core.plugin.decorators import handler


@handler(r'^本群名称$', group_only=True, event_types=MESSAGE_TYPES)
async def show_group_name(event, match):
    group = await event.get_group_record(event.group_id)
    name = group.get('group_name') if group else None
    await event.reply(name or '还没有群名，请先刷新群资料。', msg_type=0)
```

## 权限与接口概览

以下片段用于异步群聊处理器，接口通过 `await event.sender.方法名(...)` 调用。`*` 后的参数按名称传入。

审批、移除、拉黑和禁言前，先核对三项。

1. **操作者**是否有权。`group_only=True` 只限群聊。仅限主人用 `owner_only=True`，开放给群管理员需另验身份。
2. **目标成员**从[成员列表](#群成员管理)选取 `member_openid`。普通指令的 `event.raw_user_id` 通常是发指令的人。
3. **机器人**是否有[所需权限](#监听群状态变化)。先在测试群验证，写入后检查 `ok` 和响应。

| 方法 | 用途 |
| --- | --- |
| `get_group_record(group_id)` | 读取本地群记录，也可直接通过 `event` 调用 |
| `get_group_info(group_id, *, return_error=False)` | 获取并保存群资料 |
| `get_group_bot_state(group_id, *, return_error=False)` | 获取并保存机器人角色、消息设置和权限 |
| `refresh_group_info(group_id, *, allow_left=False)` | 并发刷新资料和状态，返回汇总字典 |
| `get_group_announces(group_id, *, cursor='', limit=10, return_error=False)` | [公告与入群须知](#群公告与机器人状态事件)，每页最多 50 条 |
| `get_group_join_requests(group_id, *, cursor='', limit=20, return_error=False)` | [入群申请](#查询与审批入群申请)，每页 1–50 条 |
| `review_group_join_request(group_id, member_openid, op, ...)` | 通过或拒绝申请 |
| `get_group_members(group_id, *, cursor='', return_error=False)` | [成员列表](#分页查询成员)，每页最多 30 人 |
| `get_group_member(group_id, member_id)` | 单个成员，也可用关键字 `member_openid` |
| `batch_remove_group_members(group_id, member_openids, *, add_to_member_blacklist=False)` | [移除成员](#移除成员)，可同时拉黑 |
| `get_group_member_blacklist(group_id, *, cursor='', limit=20, return_error=False)` | [群黑名单](#查询和修改群黑名单)，每页 1–100 人 |
| `operate_group_member_blacklist(group_id, op, member_openids)` | 添加或移出黑名单 |
| `get_group_restrict_chat_setting(group_id, *, return_error=False)` | 查询全员和成员禁言状态 |
| `set_group_member_mute(group_id, members)` | [设置或解除禁言](#群禁言) |

- 分页查询从空 `cursor` 开始，下一页传回 `next_cursor`，空串表示结束。
- 批量移除、修改黑名单和禁言每次最多 20 人。写操作返回 [`(ok, response)`](#返回值与错误处理)。
- [机器人群内状态](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_bot_state.get.html)限 30 QPS，`11253` 表示需检查白名单。

## 群资料与本地记录

`get_group_record()` 只读当前机器人的 `data.db`，无记录时返回 `None`。

### 本地群记录字段

| 字段 | 说明 |
| --- | --- |
| `group_id` / `group_name` | 群 OpenID 和群名称 |
| `users` / `group_member_num` | 已保存的成员列表和群人数 |
| `group_finger_memo` / `group_class_text` | 已保存的群简介和群分类，缺失时为空字符串 |
| `group_tags` | 已保存的群标签列表，缺失时为空列表 |
| `owner_openid` / `owner_union_openid` | 群主 OpenID 和可选的群主统一标识，缺失时为空字符串 |
| `bot_member_role` | 机器人角色，取值为 `member`、`admin` 或 `owner`，未同步时为空字符串 |
| `recv_msg_setting` | 接收范围，取值为 `all`、`only_mention` 或 `mention_and_context`，未同步时为空字符串 |
| `admin_permissions` | 已知权限列表，每项包含 `permission` 和布尔值 `group_authorized` |
| `is_admin` | 机器人是否为群主或管理员 |
| `is_full_access` | 是否接收群全量消息 |
| `allow_proactive_msg` | 是否允许主动推送 |
| `in_group` | 机器人是否仍在群内 |

旧插件读取 `groups_users.users` 的代码改用下方接口。`users` 条目已移除 `value`。

### 读取本地群成员

通过 `bot.log_service` 查询。标有 `(_sync)` 的方法分两版，如异步用 `await logs.group_member_ids(...)`，工作线程用 `logs.group_member_ids_sync(...)`。

| 接口 | 返回 | 用途 |
| --- | --- | --- |
| `group_member_entries(_sync)(group_id, limit=None)` | 成员条目列表 | 需要完整成员资料时使用 |
| `group_member_ids(_sync)(group_id, exclude_bots=True, roles=None, limit=None)` | 成员 ID 列表 | 抽人、统计和筛选 |
| `group_admin_ids_sync(group_id)` | 管理员与群主 ID 列表 | 群管判断 |
| `group_member_roles(_sync)(group_id)` | `{user_id: {role?, is_bot?}}` | 角色或机器人标记 |
| `group_member_count(_sync)(group_id)` | 成员数量 | 人数统计 |
| `group_last_active_map_sync(limit, offset=0)` | 群活跃日期列表 | 跨群筛选不活跃群 |

```python
from core.application import get_app

app = get_app()
bot = app.get_bot(event.appid) if app else None
if not bot or not bot.log_service:
    return
logs = bot.log_service
ids = await logs.group_member_ids(event.group_id, limit=3)
admins = await logs.group_member_ids(event.group_id, roles=('admin', 'owner'))
roles = await logs.group_member_roles(event.group_id)
```

直接读库时查 `group_members`（每人一行，`extra` 存扩展字段）和 `bots`（机器人账号）。

### 刷新群资料与机器人状态

```python
result = await event.sender.refresh_group_info(event.group_id)
print(result['group_info'], result['bot_state'], result['errors'])
```

- 已退群时默认跳过，返回 `left_group=True`。单群复查传 `allow_left=True`。
- 仅当机器人状态查询成功且两项查询均未报告退群或群不存在时，恢复在群状态。
- 跨应用群 ID 取 `event.union_group_openid` 或群资料响应。本地表只存当前机器人的群 OpenID。

## 入群申请事件

延迟审批时保存 `event.group_id`、`event.raw_user_id`（优先取 `member_openid`）和 `event.join_request_id`。[申请字段](events.md#入群申请字段)

```python
from core.message.event import GROUP_JOIN_REQUEST
from core.plugin.context import ctx
from core.plugin.decorators import handler


@handler(r'.*', event_types=[GROUP_JOIN_REQUEST], group_only=True)
async def on_join_request(event, match):
    ctx.log.info('收到入群申请，含 %d 条问答', len(event.review_qa_list))
```

## 查询与审批入群申请

```python
page, error = await event.sender.get_group_join_requests(
    event.group_id,
    limit=20,
    return_error=True,
)
if page:
    print(page['list'], page['next_cursor'])
```

审批前确认申请仍待处理。`member_openid` 和 `join_request_id` 必须来自**同一条申请**。

**通过申请**

```python
ok, response = await event.sender.review_group_join_request(
    event.group_id,
    member_openid,
    'approve',
    join_request_id=join_request_id,
)
```

**拒绝申请**

```python
ok, response = await event.sender.review_group_join_request(
    event.group_id,
    member_openid,
    'decline',
    join_request_id=join_request_id,
    reject_reason='不符合入群要求',
)
```

拒绝理由 `reject_reason` 可省略。同时拉黑可加 `add_to_member_blacklist=True`。两项仅对 `decline` 生效。

## 群成员管理

### 分页查询成员

```python
page, error = await event.sender.get_group_members(
    event.group_id,
    cursor='',
    return_error=True,
)
if page:
    for member in page['members']:
        print(member.get('username', ''), member.get('member_role', ''))
    next_cursor = page['next_cursor']
```

查询成功后按 `member_openid` 将本页合并到本地 `group_members`。

### 查询单个成员

使用目标成员的 `member_openid`，避免误用循环结束时的最后一条记录。

```python
member = await event.sender.get_group_member(event.group_id, member_openid)
```

### 移除成员

下例先移除成员，再拉黑。只移除时省略 `add_to_member_blacklist`。

```python
ok, response = await event.sender.batch_remove_group_members(
    event.group_id,
    [member_openid],
    add_to_member_blacklist=True,
)
```

拉黑失败时 `ok` 为 `False`，`response['remove_members_result']` 仍记录移除结果。若平台返回失败名单，可从 `response['fail_openids']` 读取。

`40103012` 需要群主开启群内移除权限。`40103011` 需要在 QQ 机器人管理端开启权限。[QQ 批量移除群成员接口](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_batch_remove_members.post.html)

### 查询和修改群黑名单

```python
blacklist, error = await event.sender.get_group_member_blacklist(
    event.group_id,
    limit=20,
    return_error=True,
)
if blacklist:
    print(blacklist['users'], blacklist['next_cursor'])
```

`op` 传 `add` 添加，传 `del` 移出。

```python
ok, response = await event.sender.operate_group_member_blacklist(
    event.group_id,
    'add',
    [member_openid],
)
```

## 群禁言

先用 `get_group_restrict_chat_setting()` 查询全员禁言规则和成员禁言列表。

```python
setting, error = await event.sender.get_group_restrict_chat_setting(
    event.group_id,
    return_error=True,
)
if setting:
    print(setting.get('global_rule'), setting.get('members'))
```

`members` 列表中每项包含以下字段。

| 字段 | 说明 |
| --- | --- |
| `op` | `add` 添加、`update` 更新、`del` 解除 |
| `member_openid` | 目标成员 OpenID |
| `mute_expire_at` | 带时区的 ISO 8601 到期时间，解除禁言时不需要 |

### 禁言 30 分钟

```python
from datetime import datetime, timedelta

minutes = 30
expire_at = (
    datetime.now().astimezone() + timedelta(minutes=minutes)
).isoformat(timespec='seconds')

members = [{
    'op': 'add',
    'member_openid': member_openid,
    'mute_expire_at': expire_at,
}]
ok, response = await event.sender.set_group_member_mute(event.group_id, members)
```

### 解除禁言

```python
members = [{'op': 'del', 'member_openid': member_openid}]
ok, response = await event.sender.set_group_member_mute(event.group_id, members)
```

## 返回值与错误处理

| 调用方式 | 成功 | 失败 |
| --- | --- | --- |
| 普通查询 | 数据字典 | `None` |
| 查询时传 `return_error=True` | `(data, None)` | `(None, error)` |
| 写操作 | `(True, response)` | `(False, response)` |

本地校验失败查 `message`，QQ 业务错误查 [`err_code`](troubleshooting.md#错误码与本地数据)。下例需在文件顶部导入 `from core.plugin.context import ctx`。

```python
data, error = await event.sender.get_group_info(
    event.group_id,
    return_error=True,
)
if data is None:
    ctx.log.warning('获取群资料失败，err_code=%s', (error or {}).get('err_code'))
```

## 群公告与机器人状态事件

`get_group_announces()` 的别名为 `get_group_announcements()`。首页首项可能是入群须知。刷新群资料不会拉取公告。

```python
page, error = await event.sender.get_group_announces(event.group_id, return_error=True)
if page is not None:
    for item in page['announces']:
        kind = '入群须知' if item['type'] == 'instruction' else '公告'
        print(kind, item['content'], item.get('images', []))
    if cursor := page['next_cursor']:
        next_page = await event.sender.get_group_announces(event.group_id, cursor=cursor)
```

### 监听群状态变化

以下事件属于 `GROUP_AND_C2C_EVENT`（`1 << 25`）。WebSocket 和 Webhook 字段相同。

| 事件 | 关键字段 |
| --- | --- |
| [`GROUP_BOT_PROACTIVE_MSG_CHANGE`](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_bot_proactive_msg_change.html) | `previous_allow_proactive_msg`、`allow_proactive_msg`。缺失为 `None`，关闭为 `False` |
| [`GROUP_BOT_RECV_SCOPE_CHANGE`](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_bot_recv_scope_change.html) | `previous_recv_msg_setting`、`recv_msg_setting`。可用 `event.reply()` 回复 |
| [`GROUP_MEMBER_ROLE_CHANGE`](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_member_role_change.html) | `member_openid`、`previous_member_role`、`member_role`、`admin_permissions` |
| [`GROUP_BOT_PERMISSION_CHANGE`](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_bot_permission_change.html) | `changes` 每项含 `permission` 和布尔值 `enabled` |

- 通用字段为 `event.group_id`、`event.op_member_openid`（操作人）和 `event.timestamp`（Unix 秒）。
- 角色变更时 `event.user_id` 指向变更成员。其余三种事件中它指向操作人，`event.bot_openid` 标识机器人。
- 旧事件 `GROUP_MSG_RECEIVE` 和 `GROUP_MSG_REJECT` 改用 `GROUP_BOT_RECV_SCOPE_CHANGE`。

```python
from core.message.event import GROUP_BOT_PERMISSION_CHANGE
from core.plugin.decorators import handler


@handler(r'.*', event_types=[GROUP_BOT_PERMISSION_CHANGE], group_only=True)
async def on_permission_change(event, match):
    for item in event.changes:
        print(event.group_id, item['permission'], item['enabled'])
```

框架在分发前更新权限。角色变化会替换快照，降为普通成员时清空权限。权限变化只合并变动项，快照可能不完整。

检查 `admin_permissions` 中对应的 `group_authorized`。`is_admin` 只表示角色。

| 权限 | 操作 |
| --- | --- |
| `remove_member` | 移除成员 |
| `recall_others_message` | 撤回他人消息 |
| `at_all_members` | @ 全体成员 |
