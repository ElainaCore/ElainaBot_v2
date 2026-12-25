# 图床模块接入文档

[开发文档](../README.md) · [模块入门](README.md) · [插件调用图床](../plugins/extensions.md#图床模块)

[统一上传](#统一上传推荐) · [指定图床](#动态-api) · [分片上传 Host](#选择分片上传-host) · [检查状态](#状态与底层对象) · [扩展](#扩展新图床)

## 获取模块

在插件的异步处理器内按目录名获取图床服务。模块未启用或加载失败时返回 `None`。

~~~python
from core.application import get_app

app = get_app()
hosting = app.module_manager.get('image_hosting') if app and app.module_manager else None
if hosting is None:
    await event.reply('图床模块未加载', msg_type=0)
    return
~~~

配置文件为 `modules/image_hosting/data/config.yaml`。模块自动补齐缺失的图床配置段。Token、Secret 和 Cookie 只保存在本地，勿提交或写入日志。

## 统一上传（推荐）

`upload_any()` 按 `priority` 从小到大尝试可用图床，返回首个 HTTP 链接，全部失败返回 `None`。

~~~python
url = await hosting.upload_any(image_bytes, 'report.png', sender=event.sender)
if url:
    await event.reply_image(url)
~~~

| 参数 | 用法 |
| --- | --- |
| `image_bytes` | 图片字节，推荐 `bytes` |
| `filename='image.png'` | 文件名 |
| `sender=None` | QQ 分片上传可指定当前机器人的 Sender |
| `token_manager=None` | 使用 QQ 频道图床时传 `bot.token_manager` |

模块优先调用 `upload_url()`，未实现时调用 `upload()`。抛出异常或未返回以 `http` 开头的字符串时，继续尝试下一项。

## 动态 API

指定图床时用下表的 `name` 替换方法名中的 `<name>`。**失败可能返回 `(False, reason)`**，判断 URL 时用 `isinstance(result, str)`。

| 方法 | 返回 |
| --- | --- |
| `await hosting.upload_<name>(data, ...)` | URL、结果字典或失败元组 |
| `await hosting.upload_<name>_url(data, ...)` | URL 或失败元组，仅部分图床支持 |
| `hosting.is_<name>_available()` | `bool` |
| `await hosting.list_<name>_assets(...)` | 资源列表，适用于 CNB |
| `await hosting.delete_<name>(resource)` | 删除结果，适用于 CNB、COS |

只有 `qq_file` 默认启用。每个图床可单独设置 `enabled` 和 `priority`。

| 默认优先级 | `name` | 使用条件 | 大小限制 |
| ---: | --- | --- | --- |
| 40 | `qq_file` | 群或单聊上传目标、机器人 Sender | 见 QQ 分片接口 |
| 45 | `cnb` | 公开仓库、Token | 默认 100 MB |
| 50 | `cos` | 存储桶、地域和密钥 | 默认 100 MB |
| 60 | `bilibili` | B 站 Cookie | 20 MB |
| 70 | `qq_channel` | 子频道 ID、TokenManager | 见频道接口 |
| 80 | `self_hosted` | 可公开访问的本机服务 | 默认 100 MB |

## 各图床用法与配置

### QQ 分片文件（qq_file）

~~~python
result = await hosting.upload_qq_file(
    file_bytes,
    file_type=1,                # 1 图片 / 2 视频 / 3 语音 / 4 其他文件
    file_name="photo.png",
    sender=event.sender,
    target_id="群或用户 openid",  # 不传则使用配置或自动从数据库获取
    target_type="group",         # group 或 user
)
if isinstance(result, dict) and result.get("url"):
    url = result["url"]
~~~

- 成功返回 `success`、`url`、`ttl`、`file_info`、`file_uuid` 和 `file_size`。只取直链用 `upload_qq_file_url()`，类型 4 通常无直链。
- 未传 `sender` 时尝试第一个在线机器人。`target_id` 优先取参数，其次取配置，最后查该机器人最近的群或用户。

~~~yaml
qq_file:
  enabled: true
  upload_host: 默认
  target_type: group   # group 或 user
  target_id: ""        # 留空自动获取
~~~

#### 选择分片上传 Host

在「插件模块 → 图床服务 → qq_file」选择「分片上传 Host」。选择「COS同地区」时，同时设置 `cos.region`。直接编辑 YAML 后需重载模块。

| 取值 | 上传行为 |
| --- | --- |
| `默认`（初始值） | 直接使用 QQ 返回的预签名地址。留空或填 `default` 效果相同。 |
| `COS同地区` | 按图床配置中的 `cos.region` 选择地域，无需启用独立的 COS 图床或配置密钥。 |
| `cos.accelerate.myqcloud.com` | 使用 COS 全球加速域名。 |
| `ap-guangzhou` 或 `cos.ap-guangzhou.myqcloud.com` | 直接指定地域，保留 QQ 原存储桶。也可填写包含原桶名的完整 COS Host。 |

地域按上传桶选择。金融云自有桶可在源码模式填写 [`cos.region`](https://cloud.tencent.com/document/product/436/6224)，QQ 分片保留「默认」。[面板预设](../../modules/image_hosting/config.options.yaml)

- 仅影响 QQ 图床和普通媒体、文件分片的 PUT 地址，保留原桶、路径、签名和下载链接。
- 模块或图床停用、配置无效、桶名不符或原地址已指定其他地域时，使用 QQ 原地址。
- 首选地址失败时，当前分片和后续分片均回退到 QQ 原地址。

### CNB（cnb）

上传到公开仓库的资源附件，`repo` 填 `组织名/仓库名`。固定使用 `api.cnb.cool` 和 `cnb.cool`。

| 操作 | Token 权限 |
| --- | --- |
| 上传 | `repo-code:rw` |
| 列出资源 | `repo-manage:r` |
| 删除 | `repo-manage:rw` |

~~~yaml
cnb:
  enabled: true
  repo: "org/public-images"
  token: ""
  max_file_size: 104857600
  verify_public_url: false
  timeout: 30
~~~

~~~python
result = await hosting.upload_cnb(image_bytes, "report.png")
if isinstance(result, dict):
    url = result["asset_url"]

assets = await hosting.list_cnb_assets(limit=10, page=1)
bed = hosting.get_bed("cnb")
all_assets = await bed.list_all_assets(page_size=100) if bed else None
~~~

- 只取链接用 `upload_cnb_url()`。开启 `verify_public_url` 后匿名验证公开链接，结果见 `verification`。
- `list_cnb_assets()` 失败返回 `[]`，`list_all_assets()` 失败返回 `None`。
- 删除前确认目标。`await hosting.delete_cnb(resource)` 接受 ID、路径或公开 URL。

### 腾讯云 COS（cos）

依赖 `qcloud-cos-v5`。必填 `region`、`secret_id`、`secret_key` 和 `bucket_name`。

~~~yaml
cos:
  enabled: true
  region: ap-guangzhou
  secret_id: ""
  secret_key: ""
  bucket_name: "mybucket-1250000000"
  domain: ""  # 默认 https://<bucket>.cos.<region>.myqcloud.com
  upload_path_prefix: "elaina/"
  max_file_size: 104857600
~~~

~~~python
result = await hosting.upload_cos(
    image_bytes, "report.png",
    user_id=str(event.user_id), custom_path="reports",
)
if isinstance(result, dict):
    url = result["file_url"]
    key = result["cos_key"]
~~~

- 只取链接用 `upload_cos_url()`。删除时用对象键 `await hosting.delete_cos(key)`。
- 省略 `custom_path` 时按 `upload_path_prefix[/user_id]/时间/文件名` 生成键，文件名缺少尺寸时补 `_宽x高`。

### B站与 QQ 频道

~~~yaml
bilibili:
  enabled: true
  csrf_token: "Cookie 中的 bili_jct"
  sessdata: "Cookie 中的 SESSDATA"
  bucket: openplatform

qq_channel:
  enabled: true
  channel_id: "子频道 ID"
~~~

~~~python
bili_url = await hosting.upload_bilibili(image_bytes)
qq_url = await hosting.upload_qq_channel(
    image_bytes, token_manager=bot.token_manager,
)
~~~

### 自身图床（self_hosted）

按文件内容的 SHA-256 和实际格式命名，相同图片共用文件。

> **图片公开可读。** `GET /api/ext/image-hosting` 免鉴权，客户端必须能访问机器人主服务。

~~~yaml
self_hosted:
  enabled: true
  public_base_url: "127.0.0.1:5200" # 留空自动探测公网 IP
  storage_dir: ""                    # 留空为 modules/image_hosting/data/self_hosted
  max_file_size: 104857600
  permanent_cache: true
~~~

`public_base_url` 填 `IP:端口`、`域名:端口` 或域名，省略协议和路径。域名未写端口时使用主服务端口，默认 `5200`。

~~~text
http://<public_base_url>/api/ext/image-hosting?filename=<sha256>.<ext>
~~~

- 支持 PNG、JPG、GIF、WebP、BMP、TIFF、AVIF。
- `permanent_cache: true` 使用一年期 `immutable` 缓存，关闭时返回 `Cache-Control: no-store`。
- 服务不可用、文件名非法或文件缺失时返回 404。

## 状态与底层对象

~~~python
status = hosting.status()
# {'qq_file': True, 'cnb': False, 'cos': False, ...}

if status.get("cos"):
    result = await hosting.upload_cos_url(image_bytes, "photo.png")

bed = hosting.get_bed("cnb")
if bed and bed.is_available():
    records = await bed.list_assets(limit=10)
~~~

`status()` 反映实际可用性，受配置、凭据、依赖和初始化结果影响。`bed_order()` 查看尝试顺序，`get_bed(name)` 获取底层对象。

## 兼容别名

旧版 `upload_qq`、`is_qq_available` 分别对应 `upload_qq_channel`、`is_qq_channel_available`。

## 扩展新图床

1. 在 `modules/image_hosting/beds/` 新建 Python 文件，定义继承 `BaseBed` 的 `Bed` 类。
2. 声明 `name`、`display_name`、`priority`、`defaults` 和 `comments`，实现异步 `upload()`。
3. 按需实现 `upload_url()`、`list_assets()`、`delete()`、`close()`，重载模块后自动发现。

## 注意事项

- 各图床通用输入为 `bytes`。COS 和自身图床还接受 `BytesIO`。
- 排查失败时查看模块日志或单独调用目标图床。客户端和线程池由模块统一清理。
