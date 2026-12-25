# 消息 API

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

回复当前会话用 `event.reply()`，指定其他会话用 `event.send_to_*()`，上传和查询用 [`event.sender`](#sender-工具方法)（`MessageSender`）。

| 需求 | 方法 |
| --- | --- |
| 给当前会话回一句话或发文件 | [文本与媒体](#回复文本与媒体) · [消息类型](#消息类型) · [Ark 与卡片](#ark-与卡片消息) |
| 在消息里加入图片或操作选项 | [Markdown 图片素材](#markdown-图片素材) · [按钮与菜单](interactions.md) |
| 单聊中引导下一步，或边生成边发送 | [自动建议](#单聊自动建议) · [流式消息](#私聊流式消息) |
| 引用上一条消息或撤回自己的回复 | [引用与撤回](#引用与撤回) · [返回值](#返回值) |
| 定时推送、生成分享链接或查询用户资料 | [主动消息](#主动消息) · [Sender 工具方法](#sender-工具方法) |

无函数定义的片段放在异步处理器内。`image_bytes` 和 `file_bytes` 分别是图片和文件字节。

## 回复文本与媒体

将图片放在 `plugins/photo_demo/assets/demo.png`，私聊发送 `示例配图`。

**完整示例 · `plugins/photo_demo/main.py`**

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

媒体支持 URL 或 `bytes`，`reply_file()` 还支持本地路径。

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

除 `content` 和 `buttons` 外，参数均按名称传入。模板渲染后无正文和媒体时返回 `None`。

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

媒体方法用 `target_group_id` 或 `target_user_id` 指定接收者。

```python
await event.reply_image(
    image_bytes,
    '日报',
    target_group_id='目标群 OpenID',
)
```

上传失败可能返回 `None`。平台错误查 `event.error`，本地读取失败时该字段可能为空。Markdown 内嵌图片见[图片素材](#markdown-图片素材)。

## 单聊自动建议

[QQ 单聊](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_messages.post.html)中，点击建议会发送对应文本。仅支持文本和 Markdown，每条消息可附 1–3 条建议，每条最多 20 字，不能全为空白。

```python
await event.reply('想了解哪一项？', msg_type=0, suggest_prompt=['使用帮助', '查看示例'])
await event.send_to_user(user_openid, '**任务完成**', msg_type=2, suggest_prompt=[{'text': '查看结果'}])
```

`suggest_prompt` 接受字符串、字符串列表或 `{'text': '…'}` 列表。参数或场景无效时抛出 `ValueError`。自定义样式用[按钮](interactions.md#按钮字段)。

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

`force_verify_image_resource=True` 要求所有 Markdown 图片转存成功才发送，默认关闭。`send_to_group()` 和 `send_to_user()` 也支持。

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

完整引用对象 `message_reference={...}` 优先于 `message_reference_id`。

撤回自己的回复要传消息 ID。`await event.recall()` 省略 ID 会尝试撤回触发消息，撤回他人消息需要权限。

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

- 元组先看 `ok`，`payload` 是请求体。
- 字典查 `id` 和 `ext_info.ref_idx`。非空字典也可能是[错误响应](troubleshooting.md#发送失败与重试)。

## 主动消息

群聊用群 OpenID，单聊用用户 OpenID，频道用频道 ID。[群成员 OpenID](events.md#消息与身份) 不能用于单聊推送。

```python
ok, data, payload = await event.send_to_group(group_id, '群通知')
ok, data, payload = await event.send_to_user(user_id, '私聊通知')
ok, data = await event.send_to_channel(channel_id, '频道通知')

ok, data = await event.send_image('group', group_id, image_bytes, '图片通知')
```

`send_to_group()` 和 `send_to_user()` 支持 `buttons`、`media`、`msg_type`、`skip_suffix` 和 `message_reference_id`。

### 单聊推送资格

批量推送筛选 `members.allow_proactive_msg=1`。单个用户可按单聊 OpenID 或已映射的 Union ID 查询。

```python
allowed = await bot.log_service.can_push_to_friend(user_id)
```

好友默认允许推送。`C2C_MSG_REJECT` 关闭，`C2C_MSG_RECEIVE` 恢复，两者都保留单聊映射。[错误码 `40054013` 会移除好友记录](troubleshooting.md#错误码与本地数据)。

### 回复平台事件

被动回复时 `msg_id` 和 `event_id` 只能选一个。以下事件使用顶层 `id` 作为 `event_id`。

| 目标 | 框架使用 `event_id` 回复的事件 |
| --- | --- |
| [群聊](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_messages.post.html) | `INTERACTION_CREATE`、`GROUP_ADD_ROBOT`、`GROUP_MEMBER_ADD`、`GROUP_BOT_RECV_SCOPE_CHANGE` |
| 单聊 | `INTERACTION_CREATE`、`FRIEND_ADD`、`C2C_MSG_RECEIVE` |

例如收到 `GROUP_MEMBER_ADD` 时，`await event.reply('欢迎新成员！')` 会发到原群。缺少群或事件 ID 时跳过发送。

### 定时推送

没有 `event` 时，通过 `get_app()` 按 AppID 获取机器人。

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

## 私聊流式消息

`reply_stream()` 仅支持 `C2C_MESSAGE_CREATE`。私聊发送 `分段演示`，正文分段出现，最后附上两条建议。

**完整示例 · `plugins/stream_demo/main.py`**

```python
import asyncio

from core.plugin.decorators import handler


async def generate_chunks():
    for text in ('正在', '生成', '**Markdown**', ' 回复'):
        await asyncio.sleep(0.3)
        yield text


@handler(r'^分段演示$', event_types=['C2C_MESSAGE_CREATE'])
async def stream_reply(event, match):
    await event.reply_stream(
        generate_chunks(),
        content_type='markdown',
        suggest_prompt=['继续解释', '举个例子'],
    )
```

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `chunks` | 必填 | 字符串、同步或异步迭代器 |
| `content_type` | 机器人配置 | `text` 发送普通文本，`markdown` 发送 Markdown |
| `input_mode` | `replace` | `replace` 每次提交累计正文，`append` 每次只提交新增正文 |
| `min_interval` | `0.25` | 中间分片最小发送间隔，单位秒 |
| `msg_id` / `event_id` | 自动取当前事件 | 显式关联平台消息或事件 |
| `msg_seq` | 自动生成 | 无建议时各片共用。带建议时从此序号逐片递增，重试同一片时复用 |
| `suggest_prompt` | `None` | 同单聊自动建议，也可传入接收完整正文并返回建议列表的异步函数 |
| `is_wakeup` | `False` | 仅主动发送支持，标记召回消息 |

生成器每次产出的内容有两种格式，`input_mode` 只控制发往平台的格式。

- 增量文本用字符串或 `{'type': 'delta', 'text': '...'}`。
- 累计全文用 `{'type': 'replace', 'text': '...'}`，已发送的前缀不能修改。

主动发送时传入单聊 OpenID。

```python
await event.send_stream_to_user(user_openid, generate_chunks(), content_type='text')
```

参数错误抛出 `ValueError`，平台发送失败抛出 `RuntimeError`。

[流式状态](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_stream_messages.post.html)默认以 `input_state=10` 结束。有建议时先用 `1` 发正文，再用 `20` 发建议。等待异步建议时先发 `11`。

## Ark 与卡片消息

### Ark 模板

支持模板 `23`、`24` 和 `37`，元组顺序由模板决定。下例用 `23` 生成列表。

```python
await event.reply_ark(23, (
    '列表标题',
    '提示文本',
    [['项目 1'], ['项目 2', 'https://example.com']],
))
```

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

查询当前单聊用户时，传 `user_openid = event.user_openid`。

```python
profile, error = await event.sender.get_user_info(user_openid, return_error=True)
if profile is not None:
    print(profile.get('username'), profile.get('avatar'), profile.get('allow_proactive_msg'))
else:
    print(error)
```

成功返回昵称、原始头像和推送状态。已绑定第三方应用时还返回 `union_openid`。失败默认返回 `None`。

未建立好友关系时返回 `40184001`，接口限频为 10 QPS。[QQ 用户基本信息接口](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_info.get.html)

## Markdown 图片素材

上传为 QQ 素材后，可在 Markdown 中直接引用，无需图床。

### 上传并回复

> **每个机器人最多 100 张有效素材。** 满额时先删除最早的一张，再上传新图。即使上传失败，旧图也无法恢复。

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

支持 1 字节至 10 MB 的 PNG、JPEG、GIF、WebP。相对路径以工作目录为准。插件内资源用 [`ctx.get_resource_path()`](structure.md#插件上下文) 定位。

### 处理上传结果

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

素材上传错误用 `return_error=True` 获取，`event.error` 不记录。同一 Sender 串行上传，先校验再清理，查询或删除失败即中止。

### 分页查询与手动删除

`get_media_images(*, cursor='', return_error=False)` 失败默认返回 `None`。传 `return_error=True` 可同时取得错误详情。

| 分页字段 | 含义 |
| --- | --- |
| `images` | 每项含 `image_id`、`url`、`file_name`、`preview_url`、`created_at`、`expires_at`，时间单位为 Unix 秒 |
| `next_cursor` | 下页游标，空串表示末页 |
| `total` | 有效素材总数 |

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

确认目标的 `image_id` 后删除，已发消息不受影响。

```python
ok, response = await event.sender.delete_media_image(image_id)
if not ok:
    print(response)
```

保存 `image_id` 和 `url` 可供同一机器人复用。每次成功发送后续期 90 天，预览链接过期则重新查询。

### 底层上传接口

1. 调用 `prepare_media_image(file_name, file_size, content_type, md5, sha1)`。文件大小用字节，MD5 和 SHA1 分别为 32、40 位十六进制字符串。
2. 从响应取 `presigned_url`，在 `expires_in` 内用相同的 `Content-Type` 发送二进制 `PUT`。
3. 用返回的 `upload_id` 调用 `complete_media_image(upload_id, md5)`，成功后取得素材字典。

两个底层方法均返回 `(ok, response)`。接口字段以[官方素材管理文档](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/material-management.html)为准。
