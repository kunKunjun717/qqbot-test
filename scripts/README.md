# scripts：Windows 辅助脚本

日常一般不需要手动运行；双击根目录的批处理文件即可。

| 脚本 | 作用 |
| --- | --- |
| `start-all.ps1` | 一键启动：按端口检查 SnowCat（6099）/ OneBot（3001），必要时启动 SnowCat 并打开 WebUI 等待扫码登录，OneBot 就绪后启动机器人（由 `一键启动.bat` 调用） |
| `secure-local-files.ps1` | 收紧 `config.local.toml` 与 `secrets.local.env` 的 Windows 文件权限，只允许当前用户读取 |
| `install-autostart.ps1` | 安装/移除登录开机自启动计划任务（默认关闭，可选） |

用法示例：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\secure-local-files.ps1
powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1 -Remove
```
