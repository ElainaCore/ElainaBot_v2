# ElainaBot v2 · AI 开发指南

适用环境为 ElainaBot v2、Python 3.11+ 和 QQ 官方机器人。路径相对于项目根目录。本文件可独立使用。

## 1. 根据需求决定产物

| 用户需求 | 建议产物 | 注册方式 |
| --- | --- | --- |
| 指令、消息回复、按钮、群管理、Web 面板 | `plugins/<name>/main.py` | 导入时执行 `@handler` 等装饰器 |
| 单个简单指令，明确要求独立文件 | `plugins/alone/<name>.py` | 与其他独立文件共用 `alone/data/` |
| 事件前后处理、观察消息发送 | 插件或模块 | `@ctx.hook(...)`，插件可限定可用机器人 |
| 多插件共享服务、长期连接、订阅群或连接状态 | `modules/<name>/main.py` | `setup(ctx)` 注册回调并返回服务实例 |
| 后台服务加聊天入口 | 模块和插件各一个目录 | 插件按模块目录名动态取实例，处理服务未启用的情形 |

- 先确定触发条件、会话、权限、输入输出、数据范围和失败行为。沿用现有命令和配置，保留旧数据。
- 交付路径、完整代码、依赖、配置和启用步骤，至少验证一个成功和一个失败用例。无法运行时注明未验证项。
- 按需修改示例名和指令，只安装实际需要的文件。

## 2. 插件模板

发送「问好 小明」得到「你好，小明！」。只发「问好」时提示用法。

**完整文件 · `plugins/hello_demo/main.py`**

```python
from core.message.event import MESSAGE_TYPES
from core.plugin.context import ctx
from core.plugin.decorators import handler

__plugin_meta__ = {
    'name': '问好示例',
    'description': '按名字问好',
    'version': '1.0.0',
}

settings = ctx.ensure_config({'greeting': '你好'})


@handler(r'^问好(?:\s+(.+))?$', name='问好', desc='问好 小明', event_types=MESSAGE_TYPES)
async def greet(event, match):
    name = match.group(1)
    if not name or len(name) > 12 or '\n' in name:
        await event.reply('请发送「问好 小明」，名字限一行 12 个字以内。', msg_type=0)
        return
    await event.reply(f"{settings['greeting']}，{name}！", msg_type=0)
```

### 文件与注册

- 框架扫描 `plugins/` 一级子目录，按 `index.py`、`app.py`、`main.py` 顺序取首个入口。无入口时加载本层非 `_` 开头的 `.py`。不要给 `alone/` 加入口。
- 拆分文件时在 `main.py` 写 `from . import commands` 注册指令。业务逻辑放 `service.py`，资源放 `assets/`。
- `__plugin_meta__` 用顶层字典字面量，还支持 `author`、`github`、`homepage`、`license`。依赖写在插件或模块目录的 `requirements.txt`。
- 文件顶部导入 `ctx`，处理器内临时导入可能为 `None`。从 `core.plugin.decorators` 导入 `on_load` 和 `on_unload`，分别装饰无参数的初始化与清理函数。

### 处理器与事件

`@handler(pattern, ...)` 装饰 `async def fn(event, match)`，其余参数按名称传入。

| 参数 | 规则 |
| --- | --- |
| `pattern`、`name`、`desc` | `re.DOTALL` 和 `search()`。完整匹配用 `r'^指令$'`，首个捕获组用 `match.group(1)`。`name` 默认函数名 |
| `event_types` | 传非空列表、集合或 `MESSAGE_TYPES`。不传或传空列表时可匹配普通消息、回调和通知。单个事件也要放入列表。普通 `@handler` 不接收戳一戳 |
| `group_only`、`direct_only`、`channel_only` | 场景限制，默认均为 `False`。频道私信同时属于私聊与频道。只限 QQ 单聊用 `event_types=['C2C_MESSAGE_CREATE']` |
| `nudge_self_only=False` | 兼容旧插件。设为 `True` 时进入戳一戳分发，保留 `(event, match)`。新插件使用 `@on_nudge()` |
| `owner_only=True` | 校验当前机器人的 `owner_ids`。群管理员权限需另行检查。敏感按钮的接收处理器也要校验 |
| `priority=0`、`block=False` | 数字大者先执行。命中 `block=True` 时停止收集后续处理器。函数内 `return` 只结束当前函数 |
| `fallback=False` | 普通消息先匹配原文，再尝试加或去掉开头的 `/`，都未命中才用原文尝试兜底。可传同步函数，返回 `False` 时参加普通匹配 |
| `ignore_at_check=False` | 设为 `True` 可匹配平台已下发的未 @ 群消息，不能改变平台接收范围 |
| `cooldown=0` | 仅为兼容保留，限频需自行实现 |

`@interceptor(priority=100)` 装饰 `async def check(event)`，仅拦截普通消息，返回 `True` 终止分发。按钮和通知只匹配一次。

维护和黑名单限制消息与回调。观察通知时显式订阅所需事件。

### 事件速查

| 事件 | 取值或处理 |
| --- | --- |
| `GROUP_AT_MESSAGE_CREATE`、`GROUP_MESSAGE_CREATE` | 群 @ 消息、群全量消息。`event.group_id` 是当前应用的群 OpenID |
| `C2C_MESSAGE_CREATE` | QQ 单聊，`event.user_openid` 是发送者的单聊 OpenID |
| `AT_MESSAGE_CREATE`、`MESSAGE_CREATE`、`DIRECT_MESSAGE_CREATE` | 频道 @、公开消息、私信。以上六种统称 `core.message.event.MESSAGE_TYPES` |
| 戳一戳（顶层 `message_type=104`） | 单聊、群 @ 和群全量走 `@on_nudge()`。`event.event_kind` 为 `nudge`，`event.event_type` 保留原始来源 |
| `INTERACTION_CREATE` | 点击按钮，`event.content` 为回调数据。显式订阅以兼容 `message.interaction_explicit_only` |
| `GROUP_MEMBER_ADD`、`GROUP_MEMBER_REMOVE`、`GROUP_ADD_ROBOT`、`GROUP_DEL_ROBOT` | 成员或机器人进退群。只监听时用 `r'.*'` 并限定 `event_types` |
| `GROUP_JOIN_REQUEST` | 审核使用 `event.raw_user_id`、`event.join_request_id`，问答在 `event.review_qa_list` |
| `GROUP_BOT_RECV_SCOPE_CHANGE`、`GROUP_BOT_PROACTIVE_MSG_CHANGE` | `event.recv_msg_setting`、`event.allow_proactive_msg`。旧事件 `GROUP_MSG_RECEIVE` 和 `GROUP_MSG_REJECT` 已下线 |
| `GROUP_MEMBER_ROLE_CHANGE`、`GROUP_BOT_PERMISSION_CHANGE` | `event.member_role`、`event.admin_permissions` 或 `event.changes` |
| `FRIEND_ADD`、`FRIEND_DEL`、`C2C_MSG_RECEIVE`、`C2C_MSG_REJECT` | 好友变化、单聊主动消息开关 |
| `SUBSCRIBE_MESSAGE_STATUS` | `event.subscribe_results` 保存订阅结果 |

| 用途 | 字段 |
| --- | --- |
| 分隔数据 | `event.appid`、`event.user_id`、`event.group_id`。`user_id` 可能已按配置转换 |
| 平台操作 | `event.raw_user_id` 是当前场景的原始 ID。群成员与单聊 OpenID 不可混用，QQ 号不能代替 OpenID |
| 跨机器人关联 | `event.union_openid`、`event.union_group_openid`，可能缺失 |
| 消息 | `event.content` 为清洗后文本，`event.raw_content` 为原文。另有 `image_url`、`attachments`、`mentions` |
| 场景与权限 | `event.is_group`、`event.is_direct`、`event.is_channel`、`event.member_role` |
| 戳一戳 | `event.is_nudge` 判断事件，`event.is_nudge_self` 判断目标。双方和动作取 `event.nudge_from`、`event.nudge_to`、`event.nudge_action`，原始对象为 `event.nudge` |
| 原始字段 | `event.get('d/author/id')`。分发后 `event.raw` 可能释放，延迟任务只保存必要字段 |

例如，响应戳当前机器人的事件时，处理器只接收 `event`，无需开启面板开关。

```python
from core.plugin.decorators import on_nudge


@on_nudge()
async def reply_to_nudge(event):
    await event.reply('我在呢！', msg_type=0)
```

- `direct_only=True` 限单聊，`group_only=True` 限群。`self_only=False` 也接收戳其他成员的事件，仍受未 @ 设置限制。
- `priority`、`block` 和 `fallback` 独立生效。无匹配时发送默认模板需同时开启 `message.send_default_response` 和 `message.default_response_on_nudge`。

## 3. 回复、交互和主动发送

回复用 `event`，平台查询用 `event.sender`。

| 目标 | 写法与返回 |
| --- | --- |
| 回复纯文本或 Markdown | `data = await event.reply(text, msg_type=0)`。`2` 为 Markdown，可加 `skip_suffix=True`。省略类型按 `message.use_markdown`。`auto_delete_time=5` 表示 5 秒后尝试撤回 |
| 图片、语音、视频、文件 | `await event.reply_image(url_or_bytes, '说明')`，同类有 `reply_voice`、`reply_video`、`reply_file`。文件可传本地路径和 `file_name=`。媒体上传失败检查 `event.error` |
| Markdown 图片 | `image, error = await event.sender.upload_media_image(image_bytes, return_error=True)`。成功后把 `image['url']` 用在 `![说明](URL)`。满 100 张时自动删除最早素材 |
| 单聊建议 | `await event.reply('请选择', msg_type=0, suggest_prompt=['帮助', '问好 小明'])`。1 至 3 条，每条非空且最多 20 字。仅单聊文本和 Markdown 支持 |
| 单聊流式回复 | `await event.reply_stream(chunks, content_type='text')`。`chunks` 可为同步或异步字符串增量序列。仅 QQ 单聊，支持 `markdown` 和 `suggest_prompt`。平台失败抛 `RuntimeError` |
| 引用当前消息 | `event.reply()` 传 `message_reference_id=event.message_reference_id` |
| 撤回自己的回复 | 用 `core.message.response.extract_message_id(data)` 取非空消息 ID，再 `await event.recall(message_id=mid)`。省略 ID 会尝试撤回触发消息 |
| 主动推送 | `ok, data, payload = await event.send_to_group(group_id, text)`，`send_to_user(user_openid, text)` 同形 |
| 频道推送 | `ok, data = await event.send_to_channel(channel_id, text)` |

### 查询与群管理

`return_error=True` 使支持该参数的查询返回 `(data, None)` 或 `(None, error)`。先判空，区分失败与空列表。

| 目标 | 调用或字段 |
| --- | --- |
| 用户资料 | `await event.sender.get_user_info(user_openid, return_error=True)` |
| 群资料、机器人状态 | `await event.sender.get_group_info(group_id)`、`get_group_bot_state(group_id)`。本地用 `await event.get_group_record(group_id)` |
| 群公告 | `get_group_announces(group_id)` 取 `page['announces']`，含 `content` 和可选 `images`。`type='instruction'` 为入群须知 |
| 成员 | `get_group_members(group_id)` 取 `page['members']`。分页传 `cursor=page['next_cursor']`，空串结束 |

审批、禁言、移除前核验操作者和机器人权限。目标从成员记录或提及中选取。写操作返回 `(ok, response)`。

| 调用 | 参数 |
| --- | --- |
| `await event.sender.review_group_join_request(group_id, member_openid, op, join_request_id=request_id)` | `op` 用 `'approve'` 通过或 `'decline'` 拒绝 |
| `await event.sender.set_group_member_mute(group_id, members)` | 每项含 `op`（`add/update/del`）、`member_openid`。设置时还需带时区的 ISO 8601 `mute_expire_at` |

### 按钮回调

文件顶层注册处理器，回调 `data` 避免与其他插件重名。

```python
from core.message.event import C2C_MESSAGE_CREATE, INTERACTION_CREATE
from core.plugin.decorators import handler


@handler(r'^示例菜单$', event_types=[C2C_MESSAGE_CREATE])
async def menu(event, match):
    buttons = [[{'text': '查询', 'type': 1, 'data': 'hello_demo_status'}]]
    await event.reply('请选择', buttons=buttons, msg_type=2)


@handler(r'^hello_demo_status$', event_types=[INTERACTION_CREATE])
async def status(event, match):
    event.set_callback_code(0)
    await event.reply('运行正常', msg_type=0)
```

按钮按行排列。`type=1` 回调，`type=2` 填入指令，`link` 跳转。`set_callback_code(0)` 同步确认点击，聊天消息另发。敏感操作校验点击人、目标、有效期和重复点击。

### 回复结果

- `reply()` 可能返回成功字典、错误字典或 `None`。检查 `err_code`，主动发送检查 `ok`，避免循环重发。
- 普通回复自动选择 `msg_id` 或 `event_id`，两者互斥。`GROUP_MEMBER_ADD` 有群标识和顶层事件 ID 时，可用 `await event.reply('欢迎新成员！')` 回复原群。

## 4. 模块模板与订阅

按机器人和群统计入群通知。重复投递会重复计数，重载后清零。

**完整文件 · `modules/arrival_counter/main.py`**

```python
from collections import Counter

__module_meta__ = {
    'name': '入群通知计数服务',
    'description': '统计本次启用后收到的入群通知',
    'version': '1.0.0',
}


class ArrivalCounter:
    def __init__(self):
        self.counts = Counter()

    async def on_change(self, change):
        if change.event_type == 'GROUP_MEMBER_ADD' and change.group_openid:
            self.counts[change.appid, change.group_openid] += 1

    def count(self, appid, group_id):
        return self.counts[appid, group_id]


async def setup(ctx):
    if ctx.group_lifecycle_api_version != 1:
        raise RuntimeError('需要群生命周期 API v1')
    service = ArrivalCounter()
    ctx.subscribe_group_lifecycle(service.on_change, timeout=5.0)
    return service
```

**可选配套插件 · `plugins/arrival_query/main.py`**

```python
from core.application import get_app
from core.message.event import MESSAGE_TYPES
from core.plugin.decorators import handler


@handler(r'^入群通知数$', group_only=True, event_types=MESSAGE_TYPES)
async def query_arrivals(event, match):
    app = get_app()
    service = app.module_manager.get('arrival_counter') if app and app.module_manager else None
    if service is None:
        await event.reply('计数服务未启用。', msg_type=0)
        return
    n = service.count(event.appid, event.group_id)
    await event.reply(f'本次启用后收到 {n} 条入群通知。', msg_type=0)
```

### 模块生命周期

| 阶段 | 做法 |
| --- | --- |
| 发现 | `modules/<name>/main.py` 顶层声明 `__module_meta__`，支持 `name`、`description`、`version`、`author`、`github`、`releases`。普通 Hook 使用显示名分组注销，避免重名 |
| 启用 | `setup(ctx)` 注册回调并返回服务对象，无返回值时管理器用 `True` 表示已启用 |
| 查询 | 每次用目录名调用 `app.module_manager.get(name)`，停用时返回 `None` |
| 停用 | 框架先关闭订阅，再调用无参数 `teardown()`，最后注销 Hook。在 `teardown()` 中释放资源。`setup` 失败需自行清理 |

模块先于机器人启动。定时任务等待 `get_app().get_bot(appid)` 可用后，再通过 `bot.sender` 发送。

### 事件 Hook

插件和模块支持相同的 `ctx.hook()`、`ctx.register_hook()`、`ctx.emit()` 和 `ctx.pipeline()`。插件在文件顶部写 `from core.plugin.context import ctx`，直接在顶层声明回调。插件钩子受可用机器人设置限制，卸载和热重载时自动清理。模块在 `setup(ctx)` 中注册。同一个回调只注册一次。

**独立模块入口 · `modules/hello_alias/main.py`**

```python
async def setup(ctx):
    @ctx.hook('before_event', priority=10)
    async def alias(event):
        if event.event_kind != 'message' or event.event_type != 'C2C_MESSAGE_CREATE':
            return event
        if event.content == '打招呼':
            event.content = '问好 小明'
        return event
```

也可用 `ctx.register_hook(name, callback, priority=100)` 注册。数字小的先执行。管道返回数据继续，返回 `None` 终止。异常通常记录后继续。

| Hook | 回调行为 |
| --- | --- |
| `before_event` | 去重、身份转换后，内置处理前执行。保留 `appid`，此时 `event.sender` 可能未绑定 |
| `after_event` | 在事件处理结束后广播一次，回调接收 `event`，忽略返回值。前置拦截、未匹配和异常退出也会触发，`event.raw` 可能已释放 |
| `before_send` | 普通回复发送前修改 `payload`，返回整个字典继续，返回 `None` 取消 |
| `after_send` | 普通回复成功后广播，忽略返回值 |
| `send_failed` | 读取 `data`、`code`、`message`、`endpoint`、`event` 和 `appid`。主动推送时 `event` 可空，补救成功才返回 `None` |

插件通过 `event_types=['自定义事件名']` 订阅。模块手动分发后返回 `None`，避免重复处理。

```python
await app.plugin_manager.dispatch(event, bot.sender, explicit_only=True, wait_handlers=True)
return None
```

### 独立订阅

`ctx` 的两种订阅只接受异步回调，`appid=None` 表示所有机器人。`timeout` 默认 5 秒，必须为有限正数，超时仅请求取消。

| API | 用法 |
| --- | --- |
| `ctx.subscribe_group_lifecycle(callback, appid=None, timeout=5.0)` | 先于插件去重，收到成员或机器人进退群快照。按 `appid`、`group_openid`、`member_openid` 定位，身份可能缺失。同群后续事件会等回调结果 |
| `event.group_lifecycle_delivery` | 进退群事件的回执。判空后 `await delivery.wait()`，无匹配结果返回空元组。`delivery_id` 只关联本地投递 |
| `ctx.subscribe_connection_status(callback, appid=None, transport=None, timeout=5.0, replay_current=True)` | 检查 `ctx.connection_status_api_version == 1`。快照含 `appid`、`transport`、`phase`、`continuity`、`is_snapshot`。同一订阅、机器人和传输串行处理 |
| `ctx.get_connection_status(appid, transport='websocket')` | 同步查询，未知来源返回 `None`。`ctx.connection_statuses` 列出快照，`get_connection_capabilities` 查传输能力 |

- `replay_complete` 只确认本轮官方 WebSocket 补发结束。Webhook 无此标识。
- `subscription.results` 保留最近 100 项，群结果查 `status`，连接结果查 `outcome`。`cancel()` 可重复调用，停用时自动注销。

## 5. 配置、资源和扩展

插件在文件顶部保存 `ctx`，模块从 `setup(ctx)` 获取。配置和数据位于当前目录的 `data/`。

| 任务 | 接口 |
| --- | --- |
| 补齐顶层默认值 | `ctx.ensure_config(defaults, filename='config.yaml')` |
| 读写配置 | `await ctx.read_config_async()`、`await ctx.save_config_async(config)`。缓存配置后需主动刷新 |
| 读写文本 | `await ctx.read_data_async('state.txt')` 缺文件返回 `None`，`await ctx.save_data_async('state.txt', text)` 覆盖写 |
| 定位文件 | `ctx.get_data_path(filename)`、`ctx.get_resource_path('assets/demo.png')`。避免拼接用户输入 |
| 机器人设置 | `from core.base.config import cfg`，用 `cfg.get_bot_setting(event.appid, 'message.use_markdown', True)`。插件受「可用机器人」限制 |
| 图床 | `hosting = app.module_manager.get('image_hosting')` 判空后调用 `await hosting.upload_any(image_bytes, 'report.png', sender=event.sender)`，失败返回 `None` |

### Web 面板

插件导入时注册页面和路由，默认使用面板认证。卸载时注销页面，框架自动清理路由。

```python
from aiohttp import web
from core.plugin.decorators import on_unload
from core.plugin.web_pages import register_page, register_route, unregister_page

register_page('demo', '示例', source_name='demo', html='<p>运行中</p>')


@register_route('GET', '/api/ext/demo/status')
async def status(request):
    return web.json_response({'ok': True})


@on_unload
def cleanup():
    unregister_page('demo')
```

### 运行与清理

- 数据按机器人、群和用户隔离。并发读改写用锁或事务。不要写死密钥、打印完整事件或分发运行数据。
- 处理器最长等待 300 秒。外部请求单设超时，磁盘读取用 `await asyncio.to_thread(path.read_bytes)`。
- `ctx.log` 提供 `info`、`warning` 和 `exception`。保留后台任务引用，卸载时取消并等待退出。

## 6. 加载与验收

1. 用 `python -m compileall -q plugins/hello_demo modules/arrival_counter` 检查语法，替换为实际目录。
2. 用 `python main.py` 启动。新插件在面板启用，已加载的常规 Python 文件支持热重载。手动新增模块后重启发现，在面板启用。模块代码改动后停用再启用。
3. 测试正确输入、缺参、错误会话、权限不足和发送失败。涉及模块时验证停用和重启。避免真实审批、移除、禁言或群发。

### 离线测试示例

先创建 `hello_demo`、`arrival_counter` 和 `hello_alias`。在项目根目录保存以下脚本为 `check_examples.py`，用 `python check_examples.py` 运行。

脚本仅在临时目录加载示例，无需账号凭据。通过时输出「示例验证通过」。

```python
import asyncio
import shutil
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

from core.base.config import cfg
from core.message.event import Event
from core.module.hook import HookManager
from core.module.manager import ModuleManager
from core.plugin.manager import PluginManager


async def check(root):
    (root / 'config').mkdir()
    cfg.init(root / 'config')
    for path in ('plugins/hello_demo', 'modules/arrival_counter', 'modules/hello_alias'):
        (root / path).mkdir(parents=True)
        shutil.copyfile(Path(path) / 'main.py', root / path / 'main.py')

    hooks = HookManager()
    modules = ModuleManager(root / 'modules', hooks)
    plugins = PluginManager(root / 'plugins')
    modules.discover()
    try:
        for name in ('arrival_counter', 'hello_alias'):
            if not await modules.enable(name):
                raise RuntimeError(f'模块启用失败 {name}')
        await plugins.load_all()
        sender = AsyncMock()
        for msg_id, text, expected in [
            ('m1', '打招呼', '你好，小明！'),
            ('m2', '问好', '请发送「问好 小明」，名字限一行 12 个字以内。'),
        ]:
            sender.reset_mock()
            event = Event.from_websocket('demo', {
                't': 'C2C_MESSAGE_CREATE',
                'd': {'id': msg_id, 'content': text, 'author': {'id': 'u1'}},
            })
            event = await hooks.pipeline('before_event', event)
            await plugins.dispatch(event, sender, wait_handlers=True)
            sender.reply.assert_awaited_once_with(event, expected, msg_type=0)

        join = Event.from_websocket('demo', {
            't': 'GROUP_MEMBER_ADD',
            'd': {'group_openid': 'g1', 'member_openid': 'u1'},
        })
        hooks.group_lifecycle.prepare(join, transport='websocket')
        results = await join.group_lifecycle_delivery.wait()
        assert len(results) == 1 and results[0].status == 'success'
        assert modules.get('arrival_counter').count('demo', 'g1') == 1
    finally:
        await plugins.unload('hello_demo')
        await modules.shutdown()
    assert not hooks.has('before_event')
    print('示例验证通过')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(check(Path(directory)))
```
