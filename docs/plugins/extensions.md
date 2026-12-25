# Web 面板扩展与模块接入

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[页面与路由](#web-面板扩展) · [图床](#图床模块) · [插件事件钩子](#插件事件钩子) · [模块事件](#模块事件与状态)

## Web 面板扩展

**完整示例 · `plugins/my_plugin/main.py`**。加载后在 Web 面板打开「我的插件」，应看到「插件已加载」。示例同时注册一个需要面板登录认证的 GET 接口。

```python
from aiohttp import web

from core.plugin.decorators import on_unload
from core.plugin.web_pages import register_page, register_route, unregister_page

register_page(
    key='my-plugin',
    label='我的插件',
    source='plugin',
    source_name='my_plugin',
    html='<p>插件已加载</p>',
    icon='settings',
)


@register_route('GET', '/api/ext/my-plugin/status')
async def status(request):
    return web.json_response({'ok': True})


@on_unload
def cleanup_page():
    unregister_page('my-plugin')
```

### 页面

`key` 必须全局唯一。`source_name` 填插件目录名。在 `on_unload` 中调用 `unregister_page()` 注销页面。需要把 HTML 拆成文件时，按以下顺序修改。

1. 在 `plugins/my_plugin/assets/panel.html` 写入页面内容。
2. 在 `main.py` 顶部加上 `from core.plugin.context import ctx`。
3. 将 `html=...` 这一行替换为 `html_file=ctx.get_resource_path('assets/panel.html'),`，保留行尾逗号。

### HTTP 路由

`register_route` 可以像示例那样装饰一个函数，也可以传入 `handler` 参数。示例接口成功时返回 `{"ok": true}`。

| 参数 | 说明 |
| --- | --- |
| `method` | HTTP 方法，如 `GET`、`POST` |
| `path` | 以 `/api/ext/` 开头。优先精确匹配，也可用末尾的 `*` 匹配路径前缀，不支持 `{id}` 这样的参数 |
| `handler` | 接收 `aiohttp.web.Request` 的异步处理函数 |
| `auth` | 默认 `True`，复用 Web 面板登录认证 |

路由应在插件导入期间注册，以便框架记录插件所有者并在卸载时自动清理。仅对确实需要公开访问的回调使用 `auth=False`，并自行实现签名校验、防重放和限流。

## 图床模块

如果只想在 QQ Markdown 中展示图片，可使用[平台素材](messages.md#markdown-图片素材)。需要 HTTP 链接时，插件可通过 `Application.module_manager` 获取 Image Hosting 模块。

**片段 · 异步处理器内**。先准备好 `image_bytes`，可以参考[读取本地图片](messages.md#回复文本与媒体)。图床不可用或上传失败时，`url` 为 `None`。

```python
from core.application import get_app

app = get_app()
hosting = app.module_manager.get('image_hosting') if app else None

if hosting is not None:
    url = await hosting.upload_any(image_bytes, 'report.png')
else:
    url = None  # 模块未启用或加载失败
```

如果优先用 COS，可把上例的 `if hosting is not None:` 及后面的分支替换为下面这段。模块加载后，`status()` 可以检查各图床是否可用。

```python
if hosting is None:
    await event.reply('图床模块未加载', msg_type=0)
    return
status = hosting.status()
if status.get('cos'):
    result = await hosting.upload_cos_url(
        image_bytes,
        'report.png',
        user_id=event.user_id,
    )
else:
    result = await hosting.upload_any(image_bytes, 'report.png')
```

`upload_any()` 按优先级尝试可用图床，有 `upload_url()` 时优先使用，否则用 `upload()`。返回首个以 `http` 开头的字符串，全部失败时返回 `None`。指定图床上传时，按对应 API 处理 URL、结果字典或 `(False, reason)`。

配置、图床列表、动态方法和扩展规范见 [Image Hosting 模块接入文档](../modules/image-hosting.md)。模块实例由框架管理生命周期。

## 插件事件钩子

用 [`@handler`](events.md#事件类型) 匹配某条指令。要在所有插件匹配前改写输入，或在事件处理结束后记录日志，可在插件文件顶部导入 `ctx`，直接用 `@ctx.hook()`。只注册钩子的插件无需声明 `@handler` 或 `@on_load`。

**完整示例 · `plugins/notice_alias/main.py`**

```python
from core.plugin.context import ctx


@ctx.hook('before_event', priority=20)
async def alias(event):
    if event.event_kind == 'message' and event.content == '看公告':
        event.content = '今日公告'
    return event


@ctx.hook('after_event')
async def log_event(event):
    ctx.log.info('事件处理结束 appid=%s type=%s', event.appid, event.event_type)
```

- `before_event` 返回事件放行，返回 `None` 会跳过内置处理和插件分发。`after_event` 在拦截时也会触发，忽略返回值。
- 钩子遵循插件的[可用机器人设置](structure.md#机器人配置)。热重载和卸载时框架自动清理旧回调。无需再手动注册同一个函数。
- 插件与模块共用[事件和发送钩子](../modules/event-hooks.md)，也可用 `ctx.register_hook()` 直接注册，用 `ctx.emit()` 广播或 `ctx.pipeline()` 传递数据。

## 模块事件与状态

需要为多个插件提供共享服务，或使用下列独立订阅时，可以创建[模块](../modules/README.md)。模块通过 `setup(ctx)` 获取上下文，先于插件启动。

| 目标 | 模块 API |
| --- | --- |
| 按接收顺序处理成员和机器人进退群 | [`ctx.subscribe_group_lifecycle()`](../modules/group-lifecycle.md) |
| 获取 WebSocket 或 Webhook 状态，区分重连与补发 | [`ctx.subscribe_connection_status()`](../modules/connection-status.md) |
