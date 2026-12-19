# qqbot：机器人程序源码

这里是 QQ 小号机器人的全部代码。日常使用不需要改代码；配置请用
`python main.py --configure` 打开网页配置，或编辑根目录的 `config.local.toml`。

## 模块用途

| 文件 | 作用 |
| --- | --- |
| `bot.py` | 机器人核心：事件路由、权限校验、聊天、主人指令、二次确认、表情包发送 |
| `onebot.py` | OneBot / NapCat WebSocket 连接、重连与消息收发 |
| `worker.py` / `supervisor.py` | 工作进程与守护进程（异常退出自动重启） |
| `config.py` | 读取并校验 `config.local.toml` |
| `secrets.py` | 读取 `secrets.local.env`，统一密钥脱敏 |
| `config_web.py` | 本地网页快速配置（只监听 127.0.0.1） |
| `models.py` | DeepSeek / 千问 调用、有限重试、备用模型与用量计量 |
| `quota.py` | 每日 token 配额（会话 + 全局，原子预留/结算，按日重置） |
| `permissions.py` / `event.py` | 触发与权限判定、OneBot 消息解析 |
| `conversation.py` / `style.py` | 会话上下文与摘要、风格卡 |
| `stickers.py` / `emoji_tags.py` | 本地表情包库、匹配、QQ 表情入库与标签记录 |
| `web_info.py` | 联网信息查询（天气、历史上的今天、公开文本搜索，不含图片） |
| `relay.py` | 主人 @ 传话 |
| `host_tools.py` | 工作区文件、命令、网络等宿主工具 |
| `logging_utils.py` / `storage.py` / `instance_lock.py` | 脱敏日志与审计、原子 JSON 读写、单实例锁 |

改动代码后请回到项目根目录运行 `python -m pytest -q`。
