# 群管理 API

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[权限与接口](#权限与接口概览) · [群资料](#群资料与本地记录) · [入群申请](#入群申请事件) · [审批](#查询与审批入群申请) · [群成员](#群成员管理) · [禁言](#群禁言) · [返回值](#返回值与错误处理) · [公告与状态](#群公告与机器人状态事件)

## 先试一个只读指令

**完整示例 · `plugins/group_demo/main.py`**。在群内 @ 机器人发送 `本群名称`，读取当前机器人的本地记录。没有群名时会提示刷新群资料。可以在面板刷新该群后重试。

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

下表的方法都可以通过 `await event.sender.方法名(...)` 调用。`get_group_record()` 还可以直接从 `event` 调用。`*` 后面的参数按名称传入。除带装饰器的示例外，本页代码都是**异步群聊处理器内的片段**。

执行审批、移除、拉黑或禁言前，分别确认三件事。

1. **谁在操作**。`group_only=True` 只限制场景。如果只允许机器人主人操作，给处理器加 `owner_only=True`。需要对群管理员开放时，另外核验发起人的群身份。
2. **操作谁**。`event.group_id` 是当前群的 OpenID。`member_openid` 要来自目标成员，例如[群成员列表](#群成员管理)。普通指令中的 `event.raw_user_id` 通常指发指令的人。
3. **机器人能否操作**。平台会检查机器人本身的群角色和具体权限。先在测试群验证查询结果，再接入写操作。写入后检查 `ok` 和响应内容。

| 方法 | 用途 | 返回值 |
| --- | --- | --- |
| `get_group_record(group_id)` | 读取本地完整群记录，不调用平台接口 | 字典或 `None` |
| `get_group_info(group_id, *, return_error=False)` | 保存群名称、人数、简介、分类、标签和群主标识 | 数据或 `None`，可返回错误详情 |
| `get_group_announces(group_id, *, cursor='', limit=10, return_error=False)` | 分页查询群公告和入群须知 | 分页数据或 `None`，可返回错误详情 |
| `get_group_bot_state(group_id, *, return_error=False)` | 保存机器人群身份、消息设置和管理员权限快照 | 数据或 `None`，可返回错误详情 |
| `refresh_group_info(group_id, *, allow_left=False)` | 并发刷新群资料和机器人状态 | 汇总字典 |
| `get_group_members(group_id, *, cursor='', return_error=False)` | 分页获取群成员列表（每页最多 30 条） | 分页数据或 `None`，可返回错误详情 |
| `get_group_member(group_id, member_id)` | 获取指定群成员信息（也可用关键字 `member_openid`） | 字典或 `None` |
| `batch_remove_group_members(group_id, member_openids, *, add_to_member_blacklist=False)` | 批量移除群成员（最多 20 人） | `(ok, response)` |
| `get_group_member_blacklist(group_id, *, cursor='', limit=20, return_error=False)` | 分页查询群黑名单 | 分页数据或 `None`，可返回错误详情 |
| `operate_group_member_blacklist(group_id, op, member_openids)` | 添加或移出群黑名单（最多 20 人） | `(ok, response)` |
| `get_group_join_requests(group_id, *, cursor='', limit=20, return_error=False)` | 分页查询入群申请 | 分页数据或 `None`，可返回错误详情 |
| `review_group_join_request(...)` | 通过或拒绝入群申请 | `(ok, response)` |
| `get_group_restrict_chat_setting(group_id, *, return_error=False)` | 查询全员和成员禁言状态 | 数据或 `None`，可返回错误详情 |
| `set_group_member_mute(group_id, members)` | 批量设置或解除成员禁言 | `(ok, response)` |

平台接口有调用频率限制，部分接口可能需要白名单。[获取机器人群内状态](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_bot_state.get.html) 限制为 30 QPS，返回 `11253` 时请检查白名单权限。

## 群资料与本地记录

`get_group_record()` 读取当前机器人 `data.db` 中已有的群记录，不会请求平台。

```python
group = await event.get_group_record(event.group_id)
if group:
    print(group['group_name'], group['group_member_num'], group['is_admin'])
```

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

旧插件若直接读取 `groups_users.users`，请改用下方群成员接口。`get_group_record()` 仍返回 `users` 列表，成员条目已移除旧的 `value` 字段。

### 读取本地群成员

每个机器人有独立的 `bot.log_service`。下表中带 `(_sync)` 的方法有两个版本，例如 `group_member_ids()` 供异步处理器调用，`group_member_ids_sync()` 供工作线程使用。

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

在工作线程使用 `_sync` 方法，在异步处理器里 `await` 对应的无后缀方法。
直接读库时，成员查 `group_members`（每人一行，`extra` 存额外字段），机器人账号查 `bots`。

### 刷新群资料与机器人状态

```python
result = await event.sender.refresh_group_info(event.group_id)
print(result['group_info'], result['bot_state'], result['errors'])
```

默认跳过本地已标记退群的群聊，返回 `left_group=True`。手动复查单个群时可传入 `allow_left=True`。只有机器人群状态查询成功，且两个接口都没有报告退群或群不存在时，才会恢复在群状态。面板的单群刷新会主动复查，本页批量刷新和全量刷新仍跳过已退群的群聊。

面板的「更新全部群信息」每次执行一轮，每秒最多处理 25 个群。任务进行中，框架将每个群的结果追加到 `data/web/group_info_refresh.progress.jsonl`，每 25 条强制同步一次。暂停、正常停机或完成时，框架会把增量记录合并到 `group_info_refresh.json`。进程中断后会自动恢复未完成的任务，突然断电时可能重复查询最近尚未同步的群。

跨应用群 OpenID 可从 `result['group_info']`、`get_group_info()` 的响应或 `event.union_group_openid` 读取。群资料表只保存当前应用的群 OpenID 和其他群资料字段。

## 入群申请事件

下面的文件级片段只记录是否收到申请和问答条数，不会自动审批。入群申请中，`event.raw_user_id` 优先取申请人的 `member_openid`。验证方式、审批状态等字段见[入群申请字段](events.md#入群申请字段)。

```python
from core.message.event import GROUP_JOIN_REQUEST
from core.plugin.context import ctx
from core.plugin.decorators import handler


@handler(r'.*', event_types=[GROUP_JOIN_REQUEST], group_only=True)
async def on_join_request(event, match):
    ctx.log.info('收到入群申请，含 %d 条问答', len(event.review_qa_list))
```

## 查询与审批入群申请

使用 `get_group_join_requests()` 读取第一页申请，继续查询时将 `next_cursor` 的值传给下一次调用的 `cursor` 参数。

```python
page, error = await event.sender.get_group_join_requests(
    event.group_id,
    limit=20,
    return_error=True,
)
if page:
    print(page['list'], page['next_cursor'])
```

入群申请的 `limit` 会被限制在 1 到 50 之间，`next_cursor` 为空表示已到最后一页。

审批前，先确认申请仍待处理，并从同一条申请取出 `member_openid` 和 `join_request_id`。如果信息来自上面的事件，保存 `event.group_id`、`event.raw_user_id`、`event.join_request_id` 供审核时使用。下面两个操作按审核结果选一个。

**通过申请**

```python
ok, response = await event.sender.review_group_join_request(
    event.group_id,
    member_openid,
    'approve',
    join_request_id=join_request_id,
)
```

**拒绝申请**。可选填写理由。示例还会将申请人加入群成员黑名单，只想拒绝时去掉 `add_to_member_blacklist=True`。

```python
ok, response = await event.sender.review_group_join_request(
    event.group_id,
    member_openid,
    'decline',
    join_request_id=join_request_id,
    reject_reason='不符合入群要求',
    add_to_member_blacklist=True,
)
```

`op` 仅支持 `approve` 和 `decline`。`reject_reason` 与 `add_to_member_blacklist` 只在拒绝时写入请求。

## 群成员管理

### 分页查询成员

每页最多返回 30 条。继续翻页时，使用上一次响应的 `next_cursor`。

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

成功调用会按 `member_openid` 将本页成员合并到 `group_members`，保留已有成员并更新平台返回字段。

### 查询单个成员

从查询结果中选定目标成员，将该条记录的 `member['member_openid']` 作为 `member_openid` 传入。循环结束时的 `member` 只代表最后一条记录，不能据此确定管理指令的目标。

```python
member = await event.sender.get_group_member(event.group_id, member_openid)
```

### 移除成员

批量移除接口的请求体只包含 `member_openids`。传入 `add_to_member_blacklist=True` 后，框架会在移除成功后另行拉黑。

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

添加或移出黑名单时，`op` 传 `add` 或 `del`，单次最多 20 个成员。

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

成员禁言通过 `members` 列表批量提交，单次最多 20 人。

| 字段 | 说明 |
| --- | --- |
| `op` | `add` 添加、`update` 更新、`del` 解除 |
| `member_openid` | 目标成员 OpenID |
| `mute_expire_at` | 带时区的 ISO 8601 到期时间，解除禁言时不需要 |

### 禁言 30 分钟

先从[群成员列表](#群成员管理)确认目标的 `member_openid`，再计算到期时间。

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

支持 `return_error` 的查询方法默认失败返回 `None`。设为 `True` 后，成功返回 `(data, None)`，失败返回 `(None, error)`。下面用到的 `ctx` 需在文件顶层写 `from core.plugin.context import ctx`。

```python
data, error = await event.sender.get_group_info(
    event.group_id,
    return_error=True,
)
if data is None:
    ctx.log.warning('获取群资料失败，err_code=%s', (error or {}).get('err_code'))
```

写操作返回 `(ok, response)`。例如，设置禁言后可以按 `ok` 判断请求是否成功。

```python
ok, response = await event.sender.set_group_member_mute(event.group_id, members)
if not ok:
    ctx.log.warning('设置禁言失败，err_code=%s', (response or {}).get('err_code'))
```

本地校验失败时可以从 `message` 查看原因。QQ 返回的业务错误按 [`err_code`](troubleshooting.md#错误码与本地数据) 排查。

## 群公告与机器人状态事件

`event.sender.get_group_announces()` 也可写成 `get_group_announcements()`。首页省略 `cursor`，每页默认 10 条，最多 50 条。按原顺序读取 `announces`，首页开头可能有一条入群须知。翻页时原样传回 `next_cursor`，空字符串表示已到末页。

```python
page, error = await event.sender.get_group_announces(event.group_id, return_error=True)
if page is not None:
    for item in page['announces']:
        kind = '入群须知' if item['type'] == 'instruction' else '公告'
        print(kind, item['content'], item.get('images', []))
    if cursor := page['next_cursor']:
        next_page = await event.sender.get_group_announces(event.group_id, cursor=cursor)
```

公告保留发布人、发布时间、置顶状态、已读人数和图片 URL。面板可从「消息记录 → 会话详情 → 查看群公告」按需加载，刷新群资料不会拉取公告。

创建和删除频道公告的接口已下线，群公告列表查询仍可使用。

### 监听群状态变化

`GROUP_MSG_RECEIVE` 和 `GROUP_MSG_REJECT` 已下线。原来监听这两个事件的插件请改为监听 `GROUP_BOT_RECV_SCOPE_CHANGE`，读取 `event.recv_msg_setting`。可以在该事件中调用 `await event.reply('已更新接收范围')`。若只关心机器人能否主动发言，请监听 `GROUP_BOT_PROACTIVE_MSG_CHANGE`。

以下事件使用 `GROUP_AND_C2C_EVENT`（`1 << 25`）。WebSocket 和 Webhook 共用同一套字段。插件可通过 `event.group_id`、`event.op_member_openid` 和 `event.timestamp` 读取群、操作人和 Unix 秒时间戳。

| 事件 | 关键字段 |
| --- | --- |
| [主动消息开关](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_bot_proactive_msg_change.html) | `previous_allow_proactive_msg`、`allow_proactive_msg`，未提供时为 `None`，关闭时为 `False` |
| [消息接收范围](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_bot_recv_scope_change.html) | `previous_recv_msg_setting`、`recv_msg_setting` |
| [机器人角色](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_member_role_change.html) | `member_openid`、`previous_member_role`、`member_role`、`admin_permissions` |
| [管理员权限](https://bot.q.qq.com/wiki/develop/api-v2/autogen/event/group_bot_permission_change.html) | `changes` 列表，每项包含 `permission` 和布尔值 `enabled` |

角色事件的 `event.user_id` 指向角色变更的成员。其余三个事件使用 `event.bot_openid` 标识机器人，`event.user_id` 指向操作人。框架在分发前更新本地群记录，角色变更会替换权限快照，普通成员的管理员权限会清空。权限变更仅合并本次变动项。未收到快照或查询失败时，列表可能为空或只含已知项。

```python
from core.message.event import GROUP_BOT_PERMISSION_CHANGE
from core.plugin.decorators import handler


@handler(r'.*', event_types=[GROUP_BOT_PERMISSION_CHANGE], group_only=True)
async def on_permission_change(event, match):
    for item in event.changes:
        print(event.group_id, item['permission'], item['enabled'])
```

权限项包括 `remove_member`（移除成员）、`recall_others_message`（撤回他人消息）和 `at_all_members`（@全体成员）。`is_admin` 只表示角色，判断具体权限时请读取对应的 `group_authorized`。
