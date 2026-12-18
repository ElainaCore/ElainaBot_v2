# 消息 API

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

`event` 把常用发送方法交给当前机器人的 `MessageSender`。收到指令时，`event.reply()` 会自动选择会话并关联消息。需要指定其他接收者时，用 `send_to_*()`。

| 需求 | 方法 |
| --- | --- |
| 给当前会话回一句话或发文件 | [文本与媒体](#回复文本与媒体) · [消息类型](#消息类型) · [Ark 与卡片](#ark-与卡片消息) |
| 在消息里加入图片或操作选项 | [Markdown 图片素材](#markdown-图片素材) · [按钮与菜单](interactions.md) |
| 单聊中引导下一步，或边生成边发送 | [自动建议](#单聊自动建议) · [流式消息](#私聊流式消息) |
| 引用上一条消息或撤回自己的回复 | [引用与撤回](#引用与撤回) · [返回值](#返回值) |
| 定时推送、生成分享链接或查询用户资料 | [主动消息](#主动消息) · [Sender 工具方法](#sender-工具方法) |

除标明「完整示例」和文件级函数的代码外，本页都是**异步处理器内的片段**。同一段中列出多种发法时，选需要的那一行即可。`image_bytes` 和 `file_bytes` 分别指你读取的图片和文件字节。

## 回复文本与媒体

**完整示例 · `plugins/photo_demo/main.py`**。把一张图片放在 `plugins/photo_demo/assets/demo.png`，私聊发送 `示例配图`。机器人会尝试回复图片和说明。找不到图片时会告诉你要放在哪里。

```python
import asyncio
from pathlib import Path

from core.plugin.context import ctx
from core.plugin.decorators import handler


@handler(r'^示例配图$', event_types=['C2C_MESSAGE_CREATE'])
async def send_photo(event, match):
    path = Path(ctx.get_resource_path('assets/demo.png'))
    try:
        image_bytes = await asyncio.to_thread(path.read_bytes)
    except OSError:
        await event.reply('请在插件的 assets 目录中放入 demo.png。', msg_type=0)
        return
    await event.reply_image(image_bytes, '示例配图')
```

**常用片段**。`asyncio.to_thread` 会把上面的同步文件读取放到工作线程。已有可访问的图片 URL 时可以直接传给 `reply_image`。

```python
await event.reply('Hello!')

await event.reply_image('https://example.com/image.png', '图片说明')
await event.reply_image(image_bytes, '本地图片')
await event.reply_voice('https://example.com/audio.wav')
await event.reply_video('https://example.com/video.mp4')
await event.reply_file('/path/to/report.pdf', '报告', file_name='report.pdf')

# 自动撤回，单位为秒
await event.reply('这条消息将在 5 秒后撤回', auto_delete_time=5)
```

### `reply()` 参数

传入正文、模板或媒体。如果模板渲染后仍没有正文和媒体，`reply()` 会返回 `None`。除 `content` 和 `buttons` 外，其余参数都按名称传入。

| 参数 | 何时使用 |
| --- | --- |
| `content`、`msg_type` | 设置正文和[消息类型](#消息类型)，例如 `await event.reply('你好', msg_type=0)` |
| `template_name`、`template_vars` | 选择框架消息模板并填入变量。框架会自动提供 `user_id` 和 `group_id` |
| `buttons`、`button_font_size`、`button_style` | 添加[内联按钮](interactions.md#按钮字段)并设置字号和样式 |
| `suggest_prompt` | 在单聊的文本或 Markdown 下附加建议 |
| `media` | 传入已经构造好的媒体对象。初次使用建议选 `reply_image()` 等专用方法 |
| `auto_delete_time` | 发送成功后延迟指定秒数尝试撤回 |
| `skip_suffix` | 设为 `True` 跳过机器人配置的 Markdown 后缀 |
| `message_reference_id`、`message_reference` | 传入引用标识或完整引用对象 |

其余关键字会合并到平台请求中。拼写错误也可能传给平台。

### 发送到其他会话

媒体方法支持 URL 或 `bytes`，`reply_file()` 还支持本地路径。要把媒体主动发给其他会话，指定 `target_group_id` 或 `target_user_id`。

```python
await event.reply_image(
    image_bytes,
    '日报',
    target_group_id='目标群 OpenID',
)
```

媒体上传失败时可能返回 `None`。检查 `event.error` 是否有平台的上传错误，读取本地文件失败时可能没有平台响应。

在 Markdown 正文中使用平台素材图片时，先调用
[`event.sender.upload_media_image()`](#markdown-图片素材) 获取引用，
再通过 `event.reply(..., msg_type=2)` 发送。

## 单聊自动建议

在 [QQ 单聊](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_messages.post.html) 中，用户点击建议后会直接发出对应文本。可以给文本和 Markdown 消息附加 1 至 3 条建议，每条最多 20 个字符，不能为纯空白。传入单个字符串、字符串列表或平台格式的 `{'text': '…'}` 列表均可。

```python
await event.reply('想了解哪一项？', msg_type=0, suggest_prompt=['使用帮助', '查看示例'])
await event.send_to_user(user_openid, '**任务完成**', msg_type=2, suggest_prompt=[{'text': '查看结果'}])
```

不需要建议时省略参数或传 `None`。群聊、频道和富媒体消息不支持自动建议。建议内容或发送场景不符合要求时，框架会在发送前抛出 `ValueError`。需要自定义样式时，可使用 `buttons` 添加[内联按钮](interactions.md#按钮字段)。

## 消息类型

默认格式由 `message.use_markdown` 决定。只想修改一条消息时，给这次调用传 `msg_type`。

```python
await event.reply('**原样文本**', msg_type=0)
await event.reply('**加粗文本**', msg_type=2)
await event.reply('不附加全局 Markdown 后缀', msg_type=2, skip_suffix=True)
await event.reply(
    '![示例 #208px #320px](https://example.com/image.png)',
    msg_type=2,
    force_verify_image_resource=True,
)
```

设为 `force_verify_image_resource=True` 后，平台会在发送前确认 Markdown 图片资源转存成功。任一图片转存失败时，整条消息发送失败。默认关闭。该参数也适用于 `send_to_group()` 和 `send_to_user()`。

| `msg_type` | 说明 |
| --- | --- |
| `0` | 纯文本 |
| `2` | 原生 Markdown |
| `3` | Ark，由 `reply_ark()` 构建 |
| `7` | 富媒体，由媒体方法构建 |
| `8` | 卡片，由 `reply_card()` 构建 |

## 引用与撤回

引用用 REFIDX，撤回用消息 ID。框架提供两个[提取函数](../../core/message/response.py)，字段缺失时都返回空字符串。

```python
from core.message.response import extract_reference_id

# 引用用户当前消息
await event.reply(
    '引用回复',
    message_reference_id=event.message_reference_id,
)

# 引用机器人刚发送的消息
data = await event.reply('第一条')
ref_id = extract_reference_id(data)
if ref_id:
    await event.reply('第二条', message_reference_id=ref_id)
```

需要完全控制引用对象时，可传 `message_reference={...}`，其优先级高于 `message_reference_id`。

撤回机器人刚发出的消息时，先检查发送结果。直接写 `await event.recall()` 会尝试撤回触发本次事件的消息，撤回他人消息还需要相应权限。

```python
from core.message.response import extract_message_id

data = await event.reply('这是一条撤回测试')
message_id = extract_message_id(data)
if message_id:
    ok = await event.recall(message_id=message_id)
```

## 返回值

| 方法 | 返回值 |
| --- | --- |
| `reply()`、`reply_image()`、`reply_ark()` 等 | 成功时返回平台响应字典，失败时可能返回错误字典或 `None` |
| `reply_stream()` / `send_stream_to_user()` | 最终分片的平台响应字典，无正文时为 `None` |
| `send_to_group()` / `send_to_user()` | `(ok, data, payload)` |
| `send_to_channel()`、`send_image()` | `(ok, data)` |
| `recall()` | 是否撤回成功，类型为 `bool` |
| `send_wakeup()` | `(ok, 消息 ID 或失败原因)` |

平台响应中的常用字段为 `data['id']` 和 `data['ext_info']['ref_idx']`。返回元组时先看 `ok`，`payload` 是发送的请求体。直接返回字典时，非空也可能包含 `err_code`。详见[发送失败与重试](troubleshooting.md#发送失败与重试)。

## 主动消息

把 `group_id` 换成目标群 OpenID，`user_id` 换成目标用户的单聊 OpenID，`channel_id` 换成目标频道 ID。群成员 OpenID 和单聊 OpenID 用途不同。[如何选 ID](events.md#event-字段)

```python
ok, data, payload = await event.send_to_group(group_id, '群通知')
ok, data, payload = await event.send_to_user(user_id, '私聊通知')
ok, data = await event.send_to_channel(channel_id, '频道通知')

ok, data = await event.send_image('group', group_id, image_bytes, '图片通知')
```

`send_to_group()` 和 `send_to_user()` 支持 `buttons`、`media`、`msg_type`、`skip_suffix`、`message_reference_id` 等消息载荷参数。被动回复时，`msg_id` 和 `event_id` 只能选一个。事件回复使用事件最外层的 `id`。

| 目标 | 框架使用 `event_id` 回复的事件 |
| --- | --- |
| [群聊](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_messages.post.html) | `INTERACTION_CREATE`、`GROUP_ADD_ROBOT`、`GROUP_MEMBER_ADD`、`GROUP_BOT_RECV_SCOPE_CHANGE` |
| 单聊 | `INTERACTION_CREATE`、`FRIEND_ADD`、`C2C_MSG_RECEIVE` |

收到 `GROUP_MEMBER_ADD` 时，可用 `await event.reply('欢迎新成员！')` 向原群发送欢迎消息。框架沿用入群事件的顶层 `id` 作为 `event_id`。缺少群标识或事件 ID 时会跳过发送，不会自动改为主动推送。

没有 `event` 的定时任务可以通过公开应用对象获取 Sender。下面的函数放在文件顶层，调用时传入机器人 AppID 和群 OpenID。

```python
from core.application import get_app


async def notify_group(appid, group_id):
    app = get_app()
    bot = app.get_bot(appid) if app else None
    if not bot:
        return False
    ok, data, payload = await bot.sender.send_to_group(group_id, '定时通知')
    return ok
```

不要依赖 `_bot_manager_ref`、`_bots` 等私有属性。

## 私聊流式消息

**完整示例 · `plugins/stream_demo/main.py`**。私聊发送 `分段演示`，观察正文分段出现，最后附上两条建议。`reply_stream()` 仅支持 `C2C_MESSAGE_CREATE`。`content_type='text'` 发送普通文本，`content_type='markdown'` 发送 Markdown。两者都接受文本增量。

```python
import asyncio

from core.plugin.decorators import handler


async def generate_chunks():
    for text in ('正在', '生成', '**Markdown**', ' 回复'):
        await asyncio.sleep(0.3)
        yield text


@handler(
    r'^分段演示$',
    direct_only=True,
    event_types=['C2C_MESSAGE_CREATE'],
)
async def stream_reply(event, match):
    await event.reply_stream(
        generate_chunks(),
        content_type='markdown',  # 普通文本改为 text
        suggest_prompt=['继续解释', '举个例子'],
    )
```

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `chunks` | 必填 | 字符串、同步或异步迭代器。每项可为字符串或 `{'type': 'delta', 'text': '...'}`，也可用 `replace` 替换累计文本 |
| `content_type` | 机器人配置 | `text` 发送普通文本，`markdown` 发送 Markdown |
| `input_mode` | `replace` | `replace` 每次提交累计正文，`append` 每次只提交新增正文 |
| `min_interval` | `0.25` | 中间分片最小发送间隔，单位秒 |
| `msg_id` / `event_id` | 自动取当前事件 | 显式关联平台消息或事件 |
| `msg_seq` | 自动生成 | 无建议时各片共用。带建议时从此序号逐片递增，重试同一片时复用 |
| `suggest_prompt` | `None` | 同单聊自动建议，也可传入接收完整正文并返回建议列表的异步函数 |
| `is_wakeup` | `False` | 仅主动发送支持，标记召回消息 |

单条字符串代表一段新增文字。生成器每次返回完整累计文本时，改用 `{'type': 'replace', 'text': '累计正文'}`，避免重复拼接。`input_mode` 控制框架向平台提交的形式。

主动发送片段复用上例的 `generate_chunks()`，第一个参数为用户 OpenID。

```python
await event.send_stream_to_user(
    user_openid,
    generate_chunks(),
    content_type='text',
)
```

两个方法都返回结束分片的平台响应。没有正文时返回 `None`。参数错误抛出
`ValueError`，平台发送失败抛出 `RuntimeError`。已发送的正文前缀不能被后续
`replace` 片段修改。

[流式单聊](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_stream_messages.post.html) 默认以 `input_state=10` 结束。传入建议后，框架先用状态 `1` 发完正文，仅在状态 `20` 的最后一片附上建议。若传入异步函数，框架会在等待建议时先发状态 `11`。

## Ark 与卡片消息

### Ark 模板

以下片段用模板 `23` 生成列表。

```python
await event.reply_ark(23, (
    '列表标题',
    '提示文本',
    [['项目 1'], ['项目 2', 'https://example.com']],
))
```

`reply_ark()` 支持模板 `23`、`24` 和 `37`，元组字段顺序由对应模板定义。

### 图文卡片

`reply_card()` 会自动设置 `msg_type=8`。使用 `tuwen` 时，元组依次填写标题、描述、图片地址和跳转地址。

```python
await event.reply_card('tuwen', (
    '标题',
    '描述',
    'https://example.com/image.png',
    'https://example.com',
))
```

传入字典时，数据会写入 `card.content`。

## Sender 工具方法

分享链接、图片尺寸和群成员查询等工具可从 `event.sender` 调用。下面每种调用都可以单独使用。

```python
url = await event.sender.get_share_link(callback_data='source_plugin')

size = await event.sender.get_image_size(image_bytes)
# {'width': 1920, 'height': 1080, 'px': '#1920px #1080px'}

file_info = await event.sender.upload_media(
    event,
    file_bytes,
    file_type=1,  # 1 图片、2 视频、3 语音、4 文件
    file_name='image.png',
)

member = await event.sender.get_group_member(group_id, member_openid)
bot_member = await event.sender.get_bot_member(group_id)

ok, result = await event.send_wakeup(user_id, '召回提示')
# 跳过框架的本地召回条件检查，平台仍会校验请求
ok, result = await event.sender.force_wakeup(user_id, '强制召回')
```

`get_share_link()` 需要 1–32 个字符的 `callback_data`。成功返回分享链接，参数无效或请求失败时返回 `None`。

### 用户资料

`get_user_info()` 按用户 OpenID 查询资料。在 QQ 单聊处理器中可以用 `user_openid = event.user_openid` 查询当前用户。示例插件中的主人指令为 `用户资料 <openid>`。

```python
profile, error = await event.sender.get_user_info(user_openid, return_error=True)
if profile is not None:
    print(profile.get('username'), profile.get('avatar'), profile.get('allow_proactive_msg'))
else:
    print(error)
```

成功返回昵称、头像原图地址和主动消息接收状态。用户绑定第三方应用时，平台也会返回 `union_openid`。查询失败默认返回 `None`，传 `return_error=True` 可获取错误详情。

未建立好友关系时返回 `40184001`，接口限频为 10 QPS。[QQ 用户基本信息接口](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_info.get.html)

## Markdown 图片素材

`event.sender.upload_media_image()` 将图片上传为 QQ 素材，返回 Markdown 正文可用的 `qqbot-media://` 引用，无需配置图床。

### 上传并回复

> 每个机器人最多保存 100 张有效素材。满额时，框架会先删除最早上传的一张，再上传新图。即便新图上传失败，已删除的素材也无法恢复。

```python
image = await event.sender.upload_media_image('data/chart.png')
if image:
    await event.reply(f"![统计图]({image['url']})", msg_type=2)
```

| 参数 | 说明 |
| --- | --- |
| `image` | 本地文件路径（`str` 或 `pathlib.Path`）或图片字节（`bytes`、`bytearray`、`memoryview`） |
| `file_name=None` | 路径上传默认用原文件名，字节上传按图片格式生成名称，如 `image.png` |
| `content_type=None` | 默认按图片格式识别。显式指定时必须与图片格式和扩展名一致 |
| `return_error=False` | 默认成功返回素材字典，失败返回 `None`。设为 `True` 时返回 `(image, None)` 或 `(None, error)` |

支持 1 字节至 10 MB 的 PNG、JPEG、GIF、WebP 图片。相对路径以框架的工作目录为准。
要读取插件自带的图片，可传入 `Path(__file__).resolve().parent / 'assets' / 'chart.png'`（先 `from pathlib import Path`）。

### 处理上传结果

以下片段直接传入图片字节，并在上传失败时读取错误详情。

```python
image, error = await event.sender.upload_media_image(
    image_bytes,
    file_name='chart.png',
    return_error=True,
)
if image is None:
    print(error)  # 平台错误响应，或包含 code、message 的框架错误
else:
    await event.reply(f"![统计图]({image['url']})", msg_type=2)
```

| 素材字典字段 | 说明 |
| --- | --- |
| `image_id` | 素材 ID，用于删除素材 |
| `url` | `qqbot-media://image/v1/...` 引用，用于 Markdown 图片语法 |
| `ttl` | 平台返回的有效期秒数 |
| `preview_url` | 临时预览地址 |

此方法的错误详情通过 `return_error=True` 读取，`event.error` 不记录素材上传错误。

同一 `MessageSender` 实例串行处理一键上传，先校验图片，再清理旧素材。查询或删除失败会中止上传。

### 分页查询与手动删除

`get_media_images(*, cursor='', return_error=False)` 返回当前页字典，包含 `images`、
`next_cursor` 和 `total`。`images` 内的每项包含 `image_id`、`url`、`file_name`、
`preview_url`、`created_at`、`expires_at`。时间字段为 Unix 秒级时间戳。
`next_cursor` 为空字符串时已到末页，`total` 为平台返回的有效素材总数。

下面的循环会读取所有分页，查询失败时保留已读取的结果。

```python
images = []
cursor = ''
while True:
    page, error = await event.sender.get_media_images(cursor=cursor, return_error=True)
    if page is None:
        print(error)
        break
    images.extend(page['images'])
    cursor = page['next_cursor']
    if not cursor:
        break
```

查询失败默认返回 `None`。设为 `return_error=True` 后，成功返回 `(page, None)`，失败返回 `(None, error)`。

删除前确认目标的 `image_id`。删除方法返回 `(ok, response)`。

```python
ok, response = await event.sender.delete_media_image(image_id)
if not ok:
    print(response)
```

预览地址过期后需重新查询。复用素材时保存 `image_id` 和 `url`，仅所属机器人可用。每次成功发送该素材后，有效期续为 90 天。删除只影响后续发送。

### 底层上传接口

要自己控制上传过程时，可以通过 Sender 申请任务、直传图片并确认完成。

1. 调用 `prepare_media_image(file_name, file_size, content_type, md5, sha1)` 申请上传任务。
   `file_size` 为字节数，`md5` 为 32 位十六进制字符串，`sha1` 为 40 位十六进制字符串。
   成功响应包含 `upload_id`、`presigned_url`、`expires_in`。
2. 向 `presigned_url` 发送二进制 `PUT`，使用与申请一致的 `Content-Type`。
3. 调用 `complete_media_image(upload_id, md5)` 确认直传完成，成功响应为素材字典。

两个底层方法均返回 `(ok, response)`。接口字段以[官方素材管理文档](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/material-management.html)为准。
