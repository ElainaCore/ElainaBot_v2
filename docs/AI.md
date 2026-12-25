# ElainaBot v2 · AI 开发指南

本文件可单独提供给代码助手。目标环境是 ElainaBot v2、Python 3.11+、QQ 官方机器人、异步 Python。所有路径从含 `main.py`、`core/`、`plugins/`、`modules/` 的项目根目录算起。下文包含可独立加载的插件和模块、组合调用、常用 API 与离线验证方法。

## 1. 根据需求决定产物

| 用户需求 | 建议产物 | 注册方式 |
| --- | --- | --- |
| 指令、消息回复、按钮、群管理、Web 面板 | `plugins/<name>/main.py` | 导入时执行 `@handler` 等装饰器 |
| 单个简单指令，明确要求独立文件 | `plugins/alone/<name>.py` | 与其他独立文件共用 `alone/data/` |
| 事件前后处理、观察消息发送 | 插件或模块 | `@ctx.hook(...)`，插件可限定可用机器人 |
| 多插件共享服务、长期连接、订阅群或连接状态 | `modules/<name>/main.py` | `setup(ctx)` 注册回调并返回服务实例 |
| 后台服务加聊天入口 | 模块和插件各一个目录 | 插件按模块目录名动态取实例，处理服务未启用的情形 |

编写前先确定触发词或事件、支持的会话、谁有权操作、输入输出、持久化范围和失败行为。按用户需要选最小实现。修改已有功能时沿用目标目录的配置与命令，避免破坏旧数据。新建目录建议用小写英文和下划线。

**交付内容**包括实际文件路径、完整可运行代码、必要依赖、配置示例、启用方法、一个成功用例和一个失败或不触发用例。可直接编辑项目时完成修改并验证。无法运行时明确哪些步骤只做了静态检查。示例目录名、元数据和指令按任务改名，不把示例本身一并装进用户项目。

## 2. 插件模板

**完整文件 · `plugins/hello_demo/main.py`**。发送「问好 小明」得到「你好，小明！」。只发「问好」时提示用法。此插件可单独工作。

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

- 新建包式插件用 `main.py`。框架只扫描 `plugins/` 一级子目录，根目录散放的 `.py` 不加载。旧入口查找顺序为 `index.py`、`app.py`、`main.py`。同一目录只保留一个入口。没有入口时，加载该层不以 `_` 开头的 Python 文件。不要在共享 `alone/` 里新建入口。
- 拆分时用 `main.py` 声明元数据、`from . import commands` 注册处理器，`commands.py` 解析参数和回复，`service.py` 处理业务，`assets/` 存静态资源。入口需要显式导入注册代码，无需修改 `sys.path`。
- `__plugin_meta__` 还支持 `author`、`github`、`homepage`、`license`。元数据使用顶层字典字面量。额外依赖放当前插件或模块目录的 `requirements.txt`，框架加载时检查安装。
- 在插件文件顶部用 `from core.plugin.context import ctx` 保存当前上下文。框架在导入后清空临时引用，因此不要等收到消息后再导入它。`@on_load` 和 `@on_unload` 从 `core.plugin.decorators` 导入，直接装饰无参数函数。在前者创建任务或客户端，在后者取消并等待任务、关闭客户端、注销页面。

### 处理器与事件

从 `core.plugin.decorators` 导入 `handler`。处理器签名是 `async def fn(event, match)`。匹配规则为第一个位置参数，其余按名称传入。

| 参数 | 规则 |
| --- | --- |
| `pattern`、`name`、`desc` | 使用 `re.DOTALL` 和 `search()`。整条命令用 `r'^指令$'`。`match.group(1)` 读取第一个捕获组。`name` 默认函数名，`desc` 用于说明 |
| `event_types` | 传非空列表、集合或 `MESSAGE_TYPES`。不传或传空列表时可匹配普通消息、回调和通知。单个事件也要放入列表。普通 `@handler` 不接收戳一戳 |
| `group_only`、`direct_only`、`channel_only` | 场景限制，默认均为 `False`。频道私信同时属于私聊与频道。只限 QQ 单聊用 `event_types=['C2C_MESSAGE_CREATE']` |
| `nudge_self_only=False` | 兼容旧插件。设为 `True` 时进入戳一戳分发，保留 `(event, match)`。新插件使用 `@on_nudge()` |
| `owner_only=True` | 校验当前机器人的 `owner_ids`。群管理员权限需另行检查。敏感按钮的接收处理器也要校验 |
| `priority=0`、`block=False` | 数字大者先执行。命中 `block=True` 时停止收集后续处理器。函数内 `return` 只结束当前函数 |
| `fallback=False` | 普通消息先匹配原文，再尝试加或去掉开头的 `/`，都未命中才用原文尝试兜底。可传同步函数，返回 `False` 时参加普通匹配 |
| `ignore_at_check=False` | 设为 `True` 可匹配平台已下发的未 @ 群消息，不能改变平台接收范围 |
| `cooldown=0` | 仅为兼容保留，限频需自行实现 |

`@interceptor(priority=100)` 装饰 `async def check(event)`，仅在普通消息处理器之前执行，返回 `True` 终止分发。按钮和平台通知直接按事件内容匹配。维护模式和黑名单限制消息与回调，通知观察器应显式订阅所需事件。

[戳一戳](plugins/events.md#戳一戳)是独立的框架事件，`event.event_kind == 'nudge'`。`event.event_type` 保留 QQ 原始事件类型。普通消息拦截器、正则和兜底都收不到它。

```python
from core.plugin.decorators import on_nudge


@on_nudge()
async def reply_to_nudge(event):
    await event.reply('我在呢！', msg_type=0)
```

戳一戳事件始终启用，覆盖单聊、群 @ 和全量群。`@on_nudge()` 默认仅响应戳当前机器人的事件，可加 `direct_only=True` 或 `group_only=True`。若平台下发戳其他人的事件，`self_only=False` 可接收，仍遵循群内未 @ 设置。戳一戳处理器之间独立应用 `priority`、`block` 和 `fallback`。戳一戳默认不触发无指令回复，需同时开启 `message.send_default_response` 和 `message.default_response_on_nudge`。

| 事件 | 取值或处理 |
| --- | --- |
| `GROUP_AT_MESSAGE_CREATE`、`GROUP_MESSAGE_CREATE` | 群 @ 消息、群全量消息。`event.group_id` 是当前应用的群 OpenID |
| `C2C_MESSAGE_CREATE` | QQ 单聊，`event.user_openid` 是发送者的单聊 OpenID |
| `AT_MESSAGE_CREATE`、`MESSAGE_CREATE`、`DIRECT_MESSAGE_CREATE` | 频道 @、公开消息、私信。以上六种统称 `core.message.event.MESSAGE_TYPES` |
| `INTERACTION_CREATE` | 点击按钮，`event.content` 为回调数据。显式订阅以兼容 `message.interaction_explicit_only` |
| `GROUP_MEMBER_ADD`、`GROUP_MEMBER_REMOVE`、`GROUP_ADD_ROBOT`、`GROUP_DEL_ROBOT` | 成员或机器人进退群。只监听时用 `r'.*'` 并限定 `event_types` |
| `GROUP_JOIN_REQUEST` | 审核使用 `event.raw_user_id`、`event.join_request_id`，问答在 `event.review_qa_list` |
| `GROUP_BOT_RECV_SCOPE_CHANGE`、`GROUP_BOT_PROACTIVE_MSG_CHANGE` | `event.recv_msg_setting`、`event.allow_proactive_msg`。旧事件 `GROUP_MSG_RECEIVE` 和 `GROUP_MSG_REJECT` 已下线 |
| `GROUP_MEMBER_ROLE_CHANGE`、`GROUP_BOT_PERMISSION_CHANGE` | `event.member_role`、`event.admin_permissions` 或 `event.changes` |
| `FRIEND_ADD`、`FRIEND_DEL`、`C2C_MSG_RECEIVE`、`C2C_MSG_REJECT` | 好友变化、单聊主动消息开关 |
| `SUBSCRIBE_MESSAGE_STATUS` | `event.subscribe_results` 保存订阅结果 |

- `event.appid` 是本次机器人。`event.user_id` 可能已按配置转换，`event.raw_user_id` 是当前场景的原始 ID。群成员 OpenID、单聊 OpenID、跨应用 `union_openid` 和 QQ 号用途不同。跨机器人关联群可读 `event.union_group_openid`，调用当前机器人接口用 `event.group_id`。
- `event.content` 是清洗后的文字，`event.raw_content` 是原文。可用 `event.image_url`、`attachments`、`mentions`、`is_group`、`is_direct`、`is_channel`、`member_role`。字段可能为空。`event.get('d/author/id')` 读取原载荷。分发后 `event.raw` 可能释放，延迟任务只保存必要字段。
- 收到戳一戳时 `event.message_type == 104`，`event.is_nudge` 为真。用 `event.is_nudge_self` 判断是否戳当前机器人，群聊依据 `nudge.to.is_you`，无需匹配文案或检查 @。通过 `event.nudge_from`、`event.nudge_to`、`event.nudge_action` 读取双方和动作，原始对象是 `event.nudge`。回复文本用 `await event.reply('我在呢！', msg_type=0)`。

## 3. 回复、交互和主动发送

下表的调用都要 `await`。`event` 代理常用发送方法，平台查询通常从 `event.sender` 调用。

| 目标 | 写法与返回 |
| --- | --- |
| 回复纯文本或 Markdown | `data = await event.reply(text, msg_type=0)`。`2` 为 Markdown，可加 `skip_suffix=True`。省略类型按 `message.use_markdown`。`auto_delete_time=5` 表示 5 秒后尝试撤回 |
| 图片、语音、视频、文件 | `await event.reply_image(url_or_bytes, '说明')`，同类有 `reply_voice`、`reply_video`、`reply_file`。文件可传本地路径和 `file_name=`。媒体上传失败检查 `event.error` |
| Markdown 图片 | `image, error = await event.sender.upload_media_image(image_bytes, return_error=True)`。成功后把 `image['url']` 用在 `![说明](URL)`。满 100 张时自动删除最早素材 |
| 单聊建议 | `await event.reply('请选择', msg_type=0, suggest_prompt=['帮助', '问好 小明'])`。1 至 3 条，每条非空且最多 20 字。仅单聊文本和 Markdown 支持 |
| 单聊流式回复 | `await event.reply_stream(chunks, content_type='text')`。`chunks` 可为同步或异步字符串增量序列。仅 QQ 单聊，支持 `markdown` 和 `suggest_prompt`。平台失败抛 `RuntimeError` |
| 引用与撤回 | 引用用 `message_reference_id=event.message_reference_id`。撤回自己的回复先用 `core.message.response.extract_message_id(data)` 取非空消息 ID，再 `await event.recall(message_id=mid)`。省略 ID 会尝试撤回触发消息 |
| 主动发送 | `ok, data, payload = await event.send_to_group(group_id, text)`，`send_to_user(user_openid, text)` 同形。频道为 `ok, data = await event.send_to_channel(channel_id, text)` |
| 查询资料 | `data, error = await event.sender.get_user_info(user_openid, return_error=True)`。群资料、群状态分别用 `get_group_info`、`get_group_bot_state`。只读本地用 `await event.get_group_record(event.group_id)` |
| 群公告与成员 | `page, error = await event.sender.get_group_announces(event.group_id, return_error=True)`。从 `page['announces']` 各项取 `content` 和可选的 `images`，`type='instruction'` 表示入群须知。成员查询 `get_group_members` 读 `page['members']`。翻页传 `cursor=page['next_cursor']`，空串结束 |

支持 `return_error=True` 的查询成功返回 `(data, None)`，失败返回 `(None, error)`。先判断数据是否为 `None`，再读取字段。查询失败与查询成功但列表为空应给出不同提示。

**按钮片段**，放到插件文件顶层，使用独立的回调数据，避免与其他插件冲突。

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

按钮二维列表按行排列。`type=1` 是回调，`type=2` 是填入指令，`link` 为跳转链接。`set_callback_code(0)` 是同步确认，聊天消息仍需单独发送。高风险操作要复核点击人、目标、有效期和重复点击。

- `reply()` 可能返回成功字典、错误字典或 `None`。不能只凭字典非空判定成功。QQ 业务错误看 `err_code`。主动发送先看 `ok`。框架有重试和错误提示机制，避免循环重发。被动关联只用 `msg_id` 或 `event_id` 之一，普通回复交给框架选择。
- `GROUP_MEMBER_ADD` 有群标识和顶层事件 ID 时，可用 `await event.reply('欢迎新成员！')` 回复到原群。机器人进群、接收范围变更、添加好友、单聊恢复接收及可回复的交互事件也可用顶层事件 ID。
- 审批、禁言、移除等操作先验证操作者和机器人权限。目标成员从指定成员记录或提及中读取。`await event.sender.review_group_join_request(group_id, member_openid, 'approve', join_request_id=request_id)` 返回 `(ok, response)`。拒绝用 `'decline'`。`set_group_member_mute(group_id, members)` 的成员项含 `op`（`add/update/del`）、`member_openid`，设置时还要带时区的 ISO 8601 `mute_expire_at`。

## 4. 模块模板与订阅

**完整文件 · `modules/arrival_counter/main.py`**。这个内存服务按机器人和群统计启用后收到的成员入群通知次数。重复投递会重复计数，重载后清零。它可以独立运行，下一段插件按需查询。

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

- 入口必须是 `modules/<name>/main.py`。`__module_meta__` 用顶层字典，可含 `name`、`description`、`version`、`author`、`github`、`releases`。目录名用于 `app.module_manager.get(name)`，显示名作为普通 Hook 的 owner，避免重名。
- 启用时框架调用 `setup(ctx)`。返回对象供插件使用，未返回对象时管理器以 `True` 表示启用。禁用后查询实例得到 `None`。不要在插件顶层长期缓存模块实例。
- 模块在插件和机器人之前启动。`setup` 注册回调，等处理事件时再查询机器人。需要在无事件的后台任务发消息时，通过 `from core.application import get_app` 获取应用，检查 `app` 和 `bot = app.get_bot(appid)` 后调用 `await bot.sender.send_to_group(group_id, text)`。
- 停用时先关闭该上下文的订阅，再调用无参数 `async def teardown():`，最后按 owner 注销 Hook。框架不会自动调用服务实例的关闭方法。服务有文件、任务或连接时，在模块顶层保留实例引用，在 `teardown()` 中释放。`setup` 失败不会调用 `teardown`，初始化中途失败要自己清理。

### 事件 Hook

插件和模块支持相同的 `ctx.hook()`、`ctx.register_hook()`、`ctx.emit()` 和 `ctx.pipeline()`。插件在文件顶部写 `from core.plugin.context import ctx`，直接在顶层声明回调。插件钩子受可用机器人设置限制，卸载和热重载时自动清理。模块在 `setup(ctx)` 中注册。同一个回调只注册一次。

**独立模块入口 · `modules/hello_alias/main.py`**。只转换 QQ 单聊指令，所有分支都放行，供后面的插件匹配。

```python
async def setup(ctx):
    @ctx.hook('before_event', priority=10)
    async def alias(event):
        if event.event_type == 'C2C_MESSAGE_CREATE' and event.content == '打招呼':
            event.content = '问好 小明'
        return event
```

- `ctx.register_hook(name, callback, priority=100)` 等价于装饰器注册。Hook 的优先级数字**小的先执行**。管道中返回数据继续，返回 `None` 终止。异常通常记录后继续，不能依靠抛异常拦截。
- `before_event` 在去重和身份转换之后、内置处理及插件匹配之前执行。保留原 `appid`。此时不要假设 `event.sender` 已绑定。接管自定义事件时，拿到 `bot` 后可 `await app.plugin_manager.dispatch(event, bot.sender, explicit_only=True, wait_handlers=True)`，随后返回 `None` 避免重复分发。插件用 `event_types=['自定义事件名']` 订阅。
- `after_event` 在事件处理结束后广播一次，回调接收 `event`，忽略返回值。前置拦截、未匹配和异常退出也会触发，`event.raw` 可能已释放。
- 普通回复的 `before_send` 收到含 `appid/event/endpoint/payload/content` 的字典，修改 `payload` 后返回字典，`None` 拦截发送。`after_send` 是成功广播，回调返回值无效。`send_failed` 是失败管道，传入 `data/code/message/endpoint/event/appid`，主动推送时 `event` 可空。仅补救成功才返回 `None`。主动和流式消息不保证经过普通回复的全部 Hook。

### 独立订阅

| API | 回调与边界 |
| --- | --- |
| `ctx.subscribe_group_lifecycle(callback, appid=None, timeout=5.0)` | `async def callback(change)` 收到四种进退群不可变快照，含 `appid/event_type/group_openid/member_openid/op_member_openid/delivery_id`。身份可能缺失。先于插件去重。同群后续事件等待回调结果，回调内必须等待影响后续处理的操作 |
| `event.group_lifecycle_delivery` | 四种进退群事件可用。判空后 `results = await delivery.wait()`，每项看 `result.status`。空元组表示没有匹配结果。`delivery_id` 只在本进程关联通知 |
| `ctx.subscribe_connection_status(callback, appid=None, transport=None, timeout=5.0, replay_current=True)` | `async def callback(status)` 读 `status.appid/transport/phase/continuity/is_snapshot`，不阻塞传输。`ctx.connection_status_api_version == 1`。同订阅、机器人、传输内串行 |
| `ctx.get_connection_status(appid, transport='websocket')` | 同步查询，未知来源返回 `None`。`ctx.connection_statuses` 为当前快照元组。`get_connection_capabilities` 同签名。Webhook 不证明 WS 会话恢复，`replay_complete` 仅证明本轮官方服务端补发结束 |

两种订阅都只接受异步函数，超时用有限正秒数，`appid=None` 表示全部机器人。返回订阅对象，`cancel()` 可重复调用，停用时自动注销。`subscription.results` 保留最近 100 项，群结果看 `status`，连接结果看 `outcome`。超时只请求取消，不能保证副作用已撤销。

## 5. 配置、资源和扩展

- 插件在文件顶部保存 `ctx`，模块由 `setup(ctx)` 接收。`ctx.ensure_config(defaults, filename='config.yaml')` 在当前扩展的 `data/` 补齐缺少的顶层键。`await ctx.read_config_async()` 读配置，`await ctx.save_config_async(config)` 保存。启动时缓存的配置需重载或主动刷新。
- `await ctx.read_data_async('state.txt')` 读文本，文件不存在返回 `None`。`await ctx.save_data_async('state.txt', text)` 覆盖写。`ctx.get_data_path(filename)` 定位数据，`ctx.get_resource_path('assets/demo.png')` 定位资源。并发读改写要用锁或事务，按 `appid`、群和用户划分作用域。不要将用户输入直接拼成文件路径。
- 机器人设置从 `core.base.config` 导入 `cfg`，用 `cfg.get_bot_setting(event.appid, 'message.use_markdown', True)` 读取。插件受面板「可用机器人」限制。不要写死密钥、打印完整事件或分发运行数据。
- 插件 Web 扩展从 `core.plugin.web_pages` 导入 `register_page, unregister_page, register_route`，用 `from aiohttp import web` 构造响应。文件顶部执行 `register_page('demo', '示例', source_name='demo', html='<p>运行中</p>')`，在 `@on_unload` 内 `unregister_page('demo')`。`@register_route('GET', '/api/ext/demo/status')` 装饰 `async def status(request)`，返回 `web.json_response({'ok': True})`。默认使用面板认证，导入期间注册的路由随插件卸载清理。
- 图床模块用 `app.module_manager.get('image_hosting')` 取得，判空后 `url = await hosting.upload_any(image_bytes, 'report.png', sender=event.sender)`。失败返回 `None`，先处理失败再发消息。
- 网络请求设业务超时。同步磁盘读取用 `await asyncio.to_thread(path.read_bytes)`。处理器最长等待 300 秒。用 `ctx.log.info/warning/exception` 记录必要信息。保留后台任务引用，取消后等待任务结束，避免重载产生重复工作。

## 6. 加载与验收

1. 在项目根目录执行 `python -m compileall -q plugins/hello_demo modules/arrival_counter`，替换成实际创建的目录。编译通过只说明语法正确。
2. 首次启动用 `python main.py`。运行中新增插件目录在面板启用，已加载插件的常规 `.py` 改动会触发热重载。手动新增模块目录后重启框架完成发现，然后在模块列表启用。模块默认关闭，修改代码后停用再启用。
3. 测试正确输入、缺参、错误会话、权限不足和发送失败。需要模块的插件同时检查模块停用与重新启用。不要将真实审批、移除、禁言或群发用作默认测试。

### 离线测试示例

按原样创建本页的 `hello_demo`、`arrival_counter` 和 `hello_alias`，在项目根目录把下面的代码保存为 `check_examples.py`。使用已安装框架依赖的环境运行 `python check_examples.py`。预期输出「示例验证通过」。

脚本在临时目录加载这三个示例，模拟指令别名、缺少参数和入群通知，不需要账号凭据。测试自己的代码时，相应修改路径、输入和断言，另行模拟它依赖的网络和存储。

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
