# ElainaBot v2 开发文档

[安装与启动](../README.md) · [插件开发](#插件开发) · [模块开发](#模块开发) · [参考资料](#参考资料)

## 先选开发方式

| 需求 | 入口 |
| --- | --- |
| 回复指令、处理按钮或群通知 | [插件入门](plugins/README.md) · `plugins/<目录名>/main.py` |
| 在指令匹配前改写事件、处理结束后记录日志 | [插件事件钩子](plugins/extensions.md#插件事件钩子) · [模块事件钩子](modules/event-hooks.md) |
| 共享服务、订阅群生命周期和连接状态 | [模块入门](modules/README.md) · `modules/<目录名>/main.py` |
| 模块收集数据，插件响应查询 | [让插件调用模块](modules/README.md#让插件调用模块) |
| 用 AI 生成代码 | 单独提供 [AI.md](AI.md)，说明触发方式、范围和预期结果 |

## 插件开发

| 文档 | 解决的问题 |
| --- | --- |
| [入门练习](plugins/README.md) | 创建、加载、热重载，编写带参数的指令和单聊菜单 |
| [结构与配置](plugins/structure.md) | 拆分文件、声明元数据、保存数据、配置多机器人、清理任务 |
| [事件与处理器](plugins/events.md) | 正则、权限、事件类型与字段、拦截和兜底 |
| [消息 API](plugins/messages.md) | 发媒体、引用、撤回、主动推送、流式消息和 Markdown 素材 |
| [按钮与菜单](plugins/interactions.md) | 交互回调、订阅消息、自定义菜单和指令面板 |
| [群管理](plugins/groups.md) | 读取群资料、审批入群、管理成员、禁言和查询公告 |
| [Web 面板与模块接入](plugins/extensions.md) | 注册页面和 HTTP 路由，在插件中调用图床 |
| [调试与排错](plugins/troubleshooting.md) | 未加载、重复回复、权限、超时、接口错误与重试 |

## 模块开发

| 文档 | 何时使用 |
| --- | --- |
| [模块入门](modules/README.md) | 从 `setup(ctx)` 到 `teardown()`，启用模块并向插件提供服务 |
| [事件 Hook](modules/event-hooks.md) | 事件前置与后置钩子、定向分发自定义事件、观察消息发送 |
| [群生命周期](modules/group-lifecycle.md) | 在后续群消息处理前更新成员状态，读取每次通知的处理结果 |
| [连接与会话状态](modules/connection-status.md) | 查询机器人连接、区分新会话与恢复、判断服务端补发进度 |
| [图床接入与扩展](modules/image-hosting.md) | 配置已有图床、统一上传、添加新的图床实现 |

## 参考资料

- [年度统计](annual-statistics.md) · 用户、群和机器人年报的读取与统计口径
- [QQ 错误码速查表](reference/qq-api-errors.json) · 按完整错误码搜索
- [示例插件](../plugins/alone/示例插件.py) · [系统插件](../plugins/system/main.py) · [图床模块](../modules/image_hosting/main.py)
