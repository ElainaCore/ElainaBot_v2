# Web 面板扩展与模块接入

[开发文档](../README.md) · [插件入门](README.md) · [按功能查阅](README.md#按功能查阅)

[页面与路由](#web-面板扩展) · [图床](#图床模块) · [插件事件钩子](#插件事件钩子) · [模块事件](#模块事件与状态)

## Web 面板扩展

**完整示例 · `plugins/my_plugin/main.py`**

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

`key` 全局唯一，`source_name` 用插件目录名。卸载时调用 `unregister_page()`。

要把 HTML 放进单独文件，先[导入 `ctx`](structure.md#插件上下文)，再把 `html=...` 换成 `html_file=ctx.get_resource_path('assets/panel.html')`。

### HTTP 路由

`register_route` 可作装饰器或直接传 `handler`。上例 `GET /api/ext/my-plugin/status` 返回 `{"ok": true}`。

| 参数 | 说明 |
| --- | --- |
| `method` | HTTP 方法，如 `GET`、`POST` |
| `path` | 以 `/api/ext/` 开头。优先精确匹配，也可用末尾的 `*` 匹配路径前缀，不支持 `{id}` 这样的参数 |
| `handler` | 接收 `aiohttp.web.Request` 的异步处理函数 |
| `auth` | 默认 `True`，复用 Web 面板登录认证 |

导入时注册的路由随插件卸载自动清理。仅公开回调用 `auth=False`，并自行校验签名、防重放和限流。

## 图床模块

QQ Markdown 内嵌图片可用[平台素材](messages.md#markdown-图片素材)。需要 HTTP 地址时，在异步处理器内上传[图片字节](messages.md#回复文本与媒体)。

```python
from core.application import get_app

app = get_app()
hosting = app.module_manager.get('image_hosting') if app and app.module_manager else None
url = await hosting.upload_any(image_bytes, 'report.png', sender=event.sender) if hosting else None
if not url:
    await event.reply('图床不可用或上传失败', msg_type=0)
    return
```

`upload_any()` 按优先级返回第一个可用链接。指定图床或查询可用性见[图床模块](../modules/image-hosting.md#动态-api)。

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
