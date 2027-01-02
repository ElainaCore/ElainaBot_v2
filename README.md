<p>
<img src="https://i0.hdslb.com/bfs/openplatform/4fe813977dfcc5c17497e720bb51c8bbcf5230db.png" width="200" align="left" style="margin-right:16px" />

<h1>ElainaBot v2</h1>

ElainaBot v2 是一个基于 Python 的 QQ 官方机器人框架，采用纯异步架构，支持 Webhook / WebSocket 多机器人连接、插件热重载、模块化扩展和 Web 面板管理。

[![Python](https://img.shields.io/badge/Python-3.11+-blue?logo=python&logoColor=white)](https://python.org) [![License](https://img.shields.io/badge/License-MIT-green)](LICENSE) [![QQ群](https://img.shields.io/badge/QQ交流群-164178653-blue)](https://qm.qq.com/q/BDE32XRCbQ)

- **纯异步架构** — 基于 aiohttp / websockets，高并发低延迟
- **插件市场** — 基于 GitHub 插件库，一键浏览、安装、更新插件
- **Web 管理面板** — 实时日志、系统监控、插件管理、配置编辑、数据库浏览

</p>
<br clear="left" />

> 项目仅供学习交流使用，严禁用于非法行为。交流群：[164178653](https://qm.qq.com/q/BDE32XRCbQ)。

## 🚀 快速开始

要求：Python 3.11+、Git。

```bash
git clone https://github.com/ElainaCore/ElainaBot_v2.git
cd ElainaBot_v2
python -m pip install -r requirements.txt -c requirements.lock
python main.py
```

也可以在 Windows 运行 `start.bat`，或在 Linux 运行 `./start.sh`。

### 框架更新

机器人主人可以发送以下指令。发现新版本并更新成功后，框架会自动重启。

| 指令 | 行为 |
| --- | --- |
| `框架更新` | 直接更新，不创建备份。 |
| `框架备份更新` | 先在 `data/backup/` 创建备份，再安装更新。备份失败时停止更新，不重启。 |

面板和定时更新沿用各自的备份设置。

## 📁 框架结构

```
ElainaBot_v2/
├── main.py          # 主程序入口
├── config/          # 配置文件
├── core/            # 核心框架 (网络、消息、插件、存储)
├── plugins/         # 插件目录 (热加载)
├── modules/         # 模块目录
├── web/             # Web 面板后端
└── docs/            # 开发文档
```

## 🔌 开发与扩展

- [开发文档总览](docs/README.md) · [给 AI 的单文件开发指南](docs/AI.md)
- **插件开发** — [第一条指令](docs/plugins/README.md) · [插件结构](docs/plugins/structure.md) · [消息 API](docs/plugins/messages.md) · [排查问题](docs/plugins/troubleshooting.md)
- **模块开发** — [创建与启用](docs/modules/README.md) · [事件 Hook](docs/modules/event-hooks.md) · [群生命周期](docs/modules/group-lifecycle.md) · [连接状态](docs/modules/connection-status.md) · [图床](docs/modules/image-hosting.md)

## 🛒 插件市场

框架从 [Elaina-plugins](https://github.com/ElainaCore/Elaina-plugins) 分别读取插件清单 `plugins.json` 和模块清单 `modules.json`，支持在 Web 面板中浏览、搜索、一键安装和镜像加速下载；开发者可向该仓库提交 PR，将插件或模块加入对应清单。

## 🤝 反馈与贡献

遇到问题或有功能建议，请前往 [Issues](https://github.com/ElainaCore/ElainaBot_v2/issues) 提交 Issue；欢迎通过 [Pull Requests](https://github.com/ElainaCore/ElainaBot_v2/pulls) 提交 PR，参与项目改进。

## 🐳 Docker 一键部署

要求：[Docker](https://docs.docker.com/get-docker/) 20.10+、[Docker Compose](https://docs.docker.com/compose/install/) v2+。推荐直接拉取预构建镜像，无需克隆代码。

**docker compose（推荐）**

```bash
mkdir -p elainabot/docker && cd elainabot
curl -o docker/compose.yml https://raw.githubusercontent.com/ElainaCore/ElainaBot_v2/ci-assets/docker/compose.yml
docker compose -f docker/compose.yml up -d
```

**docker run**

```bash
docker run -d \
  --name elainabot \
  -p 5200:5200 \
  -v ./config:/app/config \
  -v ./plugins:/app/plugins \
  -v ./modules:/app/modules \
  -v ./data:/app/data \
  --restart unless-stopped \
  elainabot/elainabot:latest
```

启动后访问 [Web 面板](http://localhost:5200/web/)，使用管理员密码登录（默认 `admin`），填写机器人的 `APPID` 和 `Secret`。

### 数据持久化

以下目录已通过 Volume 挂载到宿主机，容器删除后数据不会丢失：

| 目录 | 说明 |
|------|------|
| `./config/` | 机器人配置文件 |
| `./plugins/` | 已安装的插件 |
| `./modules/` | 模块文件 |
| `./data/` | 数据库、日志、媒体等运行数据 |

### 自行构建（可选）

```bash
git clone https://github.com/ElainaCore/ElainaBot_v2.git
cd ElainaBot_v2
mkdir -p .ci
curl -o .ci/Dockerfile https://raw.githubusercontent.com/ElainaCore/ElainaBot_v2/ci-assets/docker/Dockerfile
curl -o .ci/Dockerfile.dockerignore https://raw.githubusercontent.com/ElainaCore/ElainaBot_v2/ci-assets/docker/Dockerfile.dockerignore
curl -o .ci/entrypoint.sh https://raw.githubusercontent.com/ElainaCore/ElainaBot_v2/ci-assets/docker/entrypoint.sh
curl -o .ci/compose.build.yml https://raw.githubusercontent.com/ElainaCore/ElainaBot_v2/ci-assets/docker/compose.build.yml
docker compose -f .ci/compose.build.yml up -d --build
```

也可以直接构建镜像：

```bash
docker build -f .ci/Dockerfile -t elainabot/elainabot:local .
```

普通克隆会在构建时自动记录当前提交。使用链接工作树时，在构建前运行 `git log -1 --abbrev=8 --format='{"version":"%h","update_time":"%ci"}' > .elaina-version.json`。从源码归档构建时，可随归档提供对应提交的这个版本文件。
