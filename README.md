# Elaina Android 客户端

用手机收发机器人消息、查看统计、管理联系人和插件。需要 Android 8.0 及以上版本和较新的系统 WebView。

[客户端源码](mobile/) · [服务端框架](https://github.com/ElainaCore/ElainaBot_v2/tree/main) · [Web 面板源码](https://github.com/ElainaCore/ElainaBot_v2/tree/web)

## 登录与使用

1. 填写手机能访问的站点地址，例如 `192.168.1.8:5200`。只填 IP 时默认使用 5200 端口。公网请使用 HTTPS，例如 `https://bot.example.com/web/`。
2. 在「站点密钥」中填写 **Web 面板管理员密码**。不要填写机器人 AppSecret。
3. 轻点左上角头像管理站点，长按可切换当前站点的机器人。

在消息列表左滑会话可置顶或取消置顶。聊天时长按头像可提及对方，长按消息可复制、引用或查看详情。

在群聊或私聊的消息区域向右滑动，聊天页会跟随手指移动。滑过约三分之一屏或快速右甩即可回到主界面，短距离慢拖后松手会回弹。

机器人担任群管理员时，长按普通成员的消息选择「管理」，或点开成员资料，可禁言、解除禁言或移出本群。移出本群不会将对方加入黑名单。解禁和移出需要同步更新并重启服务端，移出还需要 QQ 的移除成员权限。

## 构建 APK

在 Windows 上安装 JDK 17、Android SDK Platform 34 和 Build Tools 34.0.0，设置 `JAVA_HOME` 和 `ANDROID_HOME`。切到 `mobile` 分支，在仓库根目录用 PowerShell 构建。

```powershell
.\mobile\build.ps1
```

APK 输出到 `mobile/build/`。覆盖安装需沿用原签名，请妥善备份 `%LOCALAPPDATA%\ElainaClient\signing`，不要上传签名文件。

完整克隆可从本地 Git 历史提取共用资源。使用浅克隆或源码压缩包时，给构建和测试命令追加 `-FrameworkRoot ..\ElainaBot_v2`，指向单独检出的 `main` 目录。

## 集成测试

启动带 WebView 的 Android 模拟器，准备好 ADB 和已安装 `aiohttp` 的 Python 3.11+ 环境。按实际情况替换设备序列号和 Python 路径。

```powershell
.\mobile\tests\test.ps1 -Adb "$env:ANDROID_HOME\platform-tools\adb.exe" -Serial emulator-5554 -Python ".\.venv\Scripts\python.exe"
```

测试使用本机模拟站点。追加 `-Screenshots` 可将截图保存到 `mobile/tests/build/`。
