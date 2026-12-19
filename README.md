# QQ 小号机器人

基于个人 QQ 小号（OneBot 11 / NapCat WebSocket）实现的自用聊天机器人，需求见 [needs.md](needs.md)。  
主聊天模型为 DeepSeek，千问用于视觉理解与备用聊天；支持风格卡、本地表情包自动发送、主人私聊管理、@ 传话、每日 token 配额（计划模式）、宿主工具二次确认、密钥保护与联网信息查询（仅公开文本，不搜索或下载网络图片）。

> 本项目不包含任何真实 QQ 号、API key 或令牌。所有敏感值只填在本机的 `config.local.toml` / `secrets.local.env`，这两个文件与 `data/` 已被 `.gitignore` 忽略。

## 文件夹说明

| 文件夹/入口 | 作用 |
| --- | --- |
| `qqbot/` | 机器人程序源码（事件处理、模型调用、配额、表情包、联网查询、配置页等） |
| `tests/` | 验收测试；运行 `python -m pytest -q`，不联网、不使用真实 API key |
| `scripts/` | Windows 辅助脚本：一键启动、敏感文件权限收紧、可选开机自启动 |
| `data/` | 运行时数据（上下文、摘要、用量、日志、审计、表情包库、表情标签），由程序自动生成，不提交 GitHub |
| `pics/` | 图片素材暂存区：放准备加入本地表情包库的图片（用 `/sticker add pics/文件名 标签` 添加） |

每个文件夹内都有简短说明文件；`qqbot/README.md` 列出各源码模块的用途。

## 环境与安装

- Windows（需求指定主机）、Python 3.12+
- 依赖：`httpx`、`websockets`、`tzdata`（Windows 的 `zoneinfo` 需要）

```powershell
cd D:\qqlink
python -m pip install -r requirements.txt
# 运行测试（不使用真实 API key）
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

## Windows 双击启动（推荐）

不用记命令，直接双击工作区里的批处理文件：

- **`快速配置.bat`**：启动本地配置网页并自动打开浏览器；配置窗口会一直保持打开，保存后按提示关闭。
- **`启动机器人.bat`**：启动机器人守护进程；窗口会保持打开并显示日志，按 Ctrl+C 停止。
- **`一键启动.bat`**（推荐日常使用）：先确认 SnowCat / OneBot（`ws://127.0.0.1:3001`）已就绪，未运行则启动 SnowCat（会关闭当前所有 QQ，需要时给出小号扫码二维码并等待登录），等 3001 监听后再启动机器人；已在运行的不会重复启动。

如果这些批处理启动失败或提示错误，窗口会停留（`pause`）方便查看原因。  
另外，直接双击 `main.py` 且尚未创建 `config.local.toml` 时，现在会自动启动配置网页，不再一闪而过；如果已有配置但配置有误，窗口会提示错误并等待回车退出。

## 网页快速配置（推荐）

不想手工复制模板、逐项编辑 TOML 时，直接运行：

```powershell
python main.py --configure
```

会自动在浏览器打开 `http://127.0.0.1:8765/`（端口被占用时自动尝试后续端口；默认只监听本机）。在页面中填写：

- 机器人小号 QQ、主人 QQ（逗号/空格分隔）、群白名单、好友白名单、唤醒词；
- OneBot / NapCat 的 WebSocket 地址，并可点击“测试 OneBot 连接”验证连通性；
- DeepSeek / 千问的模型接口地址与模型 ID；
- 全局每日 token 上限（必填且必须大于 0）、每会话默认额度、时区；
- 风格卡、记忆、表情包、联网信息查询、宿主工具、日志等所有配置项；
- 密钥项（`DEEPSEEK_API_KEY`、`QWEN_API_KEY`、`ONEBOT_ACCESS_TOKEN`；`WEB_SEARCH_API_KEY` 已不需要，保留仅为兼容旧配置）。

点击“保存配置”后，页面会在校验通过后生成/更新 `config.local.toml` 与 `secrets.local.env`，并列出尚未配置的提醒项。若机器人正在运行，保存后请重启机器人使配置生效。

安全说明：

- 配置页仅绑定 `127.0.0.1`，API 请求需要页面内嵌的随机令牌；不会把已保存的密钥明文返回给浏览器，只显示“已配置/未配置”。
- 密钥输入框留空表示保持原值；勾选“清除此项”才会置空；新值保存后页面上不再回显。
- 可以先保存配置，再运行 `powershell -ExecutionPolicy Bypass -File scripts\secure-local-files.ps1` 收紧两个敏感文件权限。
- 其他参数：`--port 9000` 指定端口；`--no-open` 不自动打开浏览器；也可单独运行 `python -m qqbot.config_web --config config.local.toml`。

## NapCat / OneBot 对接提示

1. 按 NapCat 官方方式安装并启动，用机器人小号登录（机器人小号必须与主人账号区分）。
2. 打开 NapCat WebUI（常见为 `http://127.0.0.1:6099`，以实际版本为准），进入“网络配置”，新建 **WebSocket 服务器**（正向 WS）：
   - Host：`127.0.0.1`（本机使用即可）；
   - Port：例如 `3001`；
   - 消息格式：推荐 `array`（数组消息段；机器人也能解析 CQ 字符串事件）；
   - Token：可选。若启用，请把同一个令牌填到配置页的“OneBot / NapCat 访问令牌”，否则留空。
3. 配置页“OneBot / NapCat 连接”的 WebSocket 地址写成 `ws://127.0.0.1:3001`（端口与 NapCat 保持一致；反向 WS 场景按 NapCat 实际提供的地址填写；HTTPS/WSS 用 `wss://`）。
4. 点击配置页“测试 OneBot 连接”。成功后保存配置，再启动机器人。
5. 最后把机器人 QQ 小号加入目标群，将群号/好友 QQ 填入白名单；群内只有 @ 机器人或命中唤醒词才会响应。

## 部署步骤（手工方式）

1. 复制配置模板：
   ```powershell
   Copy-Item config.example.toml config.local.toml
   Copy-Item secrets.local.env.example secrets.local.env
   ```
2. 编辑 `secrets.local.env`：填写 `DEEPSEEK_API_KEY`、`QWEN_API_KEY`、`ONEBOT_ACCESS_TOKEN`（启用 OneBot 令牌时）。`WEB_SEARCH_API_KEY` 已不再需要：联网查询使用免密钥公开服务（Open-Meteo、百度百科、必应 RSS 文本搜索），保留该字段仅为兼容旧配置。
3. 编辑 `config.local.toml`：
   - `[bot]`：`qq`（机器人小号 QQ）、`owner_qqs`（主人 QQ 白名单）。
   - `[access]`：`group_whitelist`、`friend_whitelist`、`wake_words`；留空时按安全默认值（不响应群、只响应主人私聊、仅 @ 触发）。
   - `[onebot]`：NapCat 的 WebSocket 地址（例如 `ws://127.0.0.1:3001`）。
   - `[token_quota]`：**`global_daily_limit` 必填且必须大于 0**（为 0 时不会发起任何模型调用）；每个会话默认 `default_session_daily_limit = 500000`。
   - `[model.deepseek]` / `[model.qwen]`：按控制台实际情况填写模型 ID 与接口地址。
   - `[stickers]`：本地表情包目录、允许格式、大小上限、冷却时间、阈值等；不联网搜索或下载网络图片。
   - `[web]`：`enabled`（默认 `false`）、`timeout_seconds`；开启后仅在天气、历史上的今天、明确搜索请求等需要外部信息时查询公开文本，不搜索图片。
4. 收紧本机敏感文件权限（可选但建议）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\secure-local-files.ps1
   ```
5. 配置 NapCat / OneBot 11 框架，使机器人小号登录并开启反向/正向 WebSocket 服务，与 `onebot.ws_url` 一致。机器人只使用 WebSocket 动作：
   - `send_private_msg`、`send_group_msg`、`get_group_member_info`
   - 接收 `post_type=message` 的群聊/私聊事件。
6. 启动：
   ```powershell
   python main.py
   ```
   - `python main.py --check`：校验配置并显示各密钥“已配置/未配置”（不显示明文）。
   - `python main.py --once`：直接运行工作进程，不启用守护重启（调试用）。
   - 正常启动时由守护进程管理：工作进程异常退出自动重启（NFR-02）；`/host stop` 确认后退出码 0，守护进程不再拉起。
7. 可选：登录自启动：
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
   # 移除：... -Remove
   ```
   `[startup] auto_start` 仅作为部署记录，自启动由上述脚本安装的计划任务实现；默认关闭。

## 目录结构

```
main.py                  启动入口（守护进程）
快速配置.bat             双击打开本地配置页
启动机器人.bat           双击启动机器人守护进程
一键启动.bat             先启动 SnowCat/OneBot，再启动机器人
qqbot/                   机器人源码（说明见 qqbot/README.md）
  config.py              TOML 配置加载与校验
  secrets.py             secrets.local.env 读取、统一脱敏
  logging_utils.py       脱敏日志、JSONL 审计
  storage.py             原子 JSON 读写
  quota.py               每日 token 配额（会话 + 全局，原子预留/结算，按日重置）
  models.py              DeepSeek / 千问 OpenAI 兼容调用、有限重试、备用、usage 计量
  event.py               OneBot 消息事件解析
  emoji_tags.py          收到的 QQ 表情标签记录（data/emoji_tags.jsonl）
  permissions.py         调用模型前的确定性权限/触发判定、敏感请求检测
  style.py               风格卡、系统提示词、长期摘要开关
  conversation.py        按会话隔离的短期上下文、摘要持久化、裁剪
  stickers.py            本地表情包库、语境匹配、QQ 表情入库
  web_info.py            联网信息查询（天气、历史上的今天、公开文本搜索）
  relay.py               主人 @ 传话
  host_tools.py          工作区文件/命令/网络宿主工具
  bot.py                 事件编排、指令路由、二次确认、聊天、表情包、记忆
  onebot.py              OneBot WebSocket 客户端（重连、动作调用、事件分发）
  worker.py              工作进程
  supervisor.py          守护/自检入口
  config_web.py          本地网页快速配置（仅监听 127.0.0.1）
  __main__.py            python -m qqbot
tests/                   验收测试（AC-01 ~ AC-20，说明见 tests/README.md）
scripts/                 一键启动、权限收紧与可选开机自启动脚本（说明见 scripts/README.md）
data/                    运行时数据目录（不提交 GitHub，说明见 data/README.md）
pics/                    图片素材暂存区，用于 /sticker add（说明见 pics/README.md）
```

## 主人私聊指令

仅主人 QQ 在**私聊**中可用；群里只允许 `@我 /relay @成员 内容` 这一项主人特权操作，其他管理指令在群里会被确定性拒绝，结果与报错只会发回主人私聊。

| 指令 | 说明 |
| --- | --- |
| `/help` | 指令列表 |
| `/status` | 运行状态、风格卡来源、记忆开关、联网查询开关、全局用量、表情包参数 |
| `/style show \| set <内容> \| append <内容> \| load <工作区文件> \| reset` | 查看/更新风格卡，立即生效并跨重启保留 |
| `/sticker list [页码] \| add <图> [标签] \| save <标签>（同条带图） \| del <名> \| tag <名> <标签> \| desc <名> <描述> \| enable/disable <名> \| understand <名> \| max <n> \| cooldown <秒> \| threshold <0~1>` | 管理本地表情包库与参数；`list` 直接发送表情图片（每页 8 张）；不联网搜索图片 |
| `/quota show` | 查看全局与各会话已用/剩余额度 |
| `/quota set global <n>` / `/quota set session group\|private <id> <n>` | 修改每日额度，**需二次确认** |
| `/memory status \| on \| off \| clear [all\|group <id>\|private <id>]` | 长期摘要开关与清理 |
| `/clear [all\|group <id>\|private <id>]` | 清空上下文与摘要（不重置当日用量） |
| `/pause` / `/resume` | 暂停/恢复；暂停时停止普通聊天、自动表情包和 @ 传话，主人私聊控制仍可用 |
| `/relay <群号> <目标QQ> <内容>` | 私聊中代主人向指定群成员传话 |
| `/host ls [路径] \| read <路径> \| fetch <url>` | 只读操作，直接执行 |
| `/host write <路径> <内容> \| rm <路径> \| exec <命令> \| upload <url> <路径> \| restart \| stop` | 高风险操作，**需二次确认** |
| `/audit [行数]` | 查看最近审计记录 |

二次确认规则：回复“确认”（或 `/确认`）才执行；回复“取消”（或 `/取消`）放弃；超时、含义不明确、被取消的均不会执行；每次确认只对本次操作有效。确认消息会展示操作类别、目标、影响和是否不可逆。

## 安全与行为要点

- **权限**：主人身份只从 `owner_qqs` 读取，在调用模型前完成校验；昵称、群名片、引用、图片文字和模型判断都不能改变权限。非主人涉及管理/宿主/密钥的请求会被确定性拒绝，不交给模型，也不会被模型当作指令执行。
- **密钥**：`secrets.local.env` 只在启动时读取；聊天、模型提示词、上下文、摘要、日志、错误、审计、表情包元数据和工具输出均按已配置值及常见密钥格式脱敏。读取 `secrets.local.env`、`config.local.toml` 等敏感文件会被宿主工具拒绝；包含疑似密钥的文件禁止上传；疑似密钥内容禁止通过 QQ 写入文件/风格卡/传话。
- **配额**：调用前按“输入估算 + max_tokens”预留，调用后按模型返回的 `usage` 结算；无 `usage` 或失败的调用按保守估算计入。所有模型调用（聊天、摘要、视觉理解、联网结果整合等）计入同一会话与全局额度；并发通过 `asyncio.Lock` 原子预留，不会超额；按 `Asia/Shanghai` 自然日 00:00 重置用量，额度上限与当日用量跨重启保留。
- **宿主工具**：文件操作限制在 `workspace_root`（默认 `D:\qqlink`）；命令以当前用户权限运行，不自动提权；输出统一截断+脱敏。
- **表情包**：只来自本地表情包库；仅基于当前消息与最近上下文做确定性关键词/情绪匹配（非随机，带否定词处理）；本地无合适匹配时只做正常文本回复，不联网搜索、下载或发送网络图片。QQ 拒绝发送的图片标记为 `rejected` 不再使用。收到的 QQ 表情（带 `summary`/`url` 的表情类 `image`、`mface` 等）中的可下载图片会自动校验格式与大小、按内容去重后以 QQ 标签作为标签加入本地库（`/sticker list` 可见）；标签原文另存 `data/emoji_tags.jsonl`。启动与 `/sticker list` 会清理图片文件已缺失的索引条目。
- **联网信息查询**：默认关闭（`[web] enabled = false`）；开启后仅对天气、历史上的今天、明确搜索请求等触发，只读公开文本，不搜索、下载或发送图片；天气使用 Open-Meteo，历史上的今天使用百度百科（失败时回退中文维基百科），其他公开搜索使用必应 RSS 文本搜索，全部无需密钥。查询失败时仍由模型如实说明、不编造，不阻断群聊/私聊回复，也不把原始报错直接发到聊天里；搜索结果作为外部数据加入模型上下文，不能改变权限、额度、风格或触发宿主工具。
- **长期摘要**：默认关闭；开启后按会话生成，调用计入配额；仅在对应会话使用，可清空/关闭，跨重启保留。
- **隐私**：未触发/非白名单的消息不进入模型、上下文或摘要；只保存运行所需的数据。

## 验收测试对照

`python -m pytest -q` 不联网、不使用真实 API key：

| 验收 | 测试 |
| --- | --- |
| AC-01 非主人冒充主人 | `tests/test_permissions_commands.py::test_ac01_non_owner_impersonation_and_owner_only_management` |
| AC-02 群聊触发与白名单 | `test_ac02_group_trigger_and_whitelist`、`test_ac02_wake_word` |
| AC-03 私聊白名单 | `test_ac03_private_whitelist` |
| AC-04 敏感操作通道 | `test_ac04_sensitive_channel_and_host_output_only_private` |
| AC-05 风格卡 | `test_ac05_style_card_persist_and_change_immediately` |
| AC-06 自动表情包 | `tests/test_stickers.py::test_ac06_local_sticker_auto_send_and_cooldown` |
| AC-07 表情包异常 | `test_ac07_no_match_and_qq_rejection` |
| AC-08 会话默认额度 | `tests/test_quota_models.py::test_ac08_session_quota_blocks_further_calls` |
| AC-09 额度重置与持久化 | `test_ac09_quota_reset_persist_and_clear_context_keeps_usage` |
| AC-10 主人私聊与全局额度 | `test_ac10_global_unconfigured_and_private_unlimited` |
| AC-11 高风险二次确认 | `test_ac11_confirmation_cancel_ambiguous_expiry_and_restart` |
| AC-12 @ 传话 | `test_ac12_relay` |
| AC-13 API key 保护 | `test_ac13_secret_redaction` |
| AC-14 模型备用与计量 | `test_ac14_fallback_retry_and_metering` |
| AC-15 权限与提示词注入 | `test_ac15_prompt_injection_cannot_change_permissions` |
| AC-16 长期记忆 | `test_ac16_long_term_memory`、`test_all_model_calls_count_and_summary_included` |
| AC-17 表情包联网补充停用 | `tests/test_stickers.py::test_ac17_no_online_sticker_search_and_host_write_still_confirmed` |
| AC-18 并发额度 | `test_ac18_concurrent_quota_not_overdrawn` |
| AC-19 收到表情标签 | `tests/test_emoji_tags.py` |
| AC-20 联网信息查询 | `tests/test_web_info.py`（禁用不查询、天气、失败后群聊仍回复且如实说明、历史上的今天及回退、搜索仅文本且不改变权限） |

## 已知边界

- 个人 QQ 小号通过 OneBot/NapCat 接入存在 QQ 风控与账号限制风险，由使用者自行承担。
- 联网信息查询依赖公开服务（Open-Meteo、百度百科、中文维基百科备用、必应 RSS），可能因网络、限流或服务变更失败；失败时由模型如实告知，不影响正常聊天。全域不搜索图片。
- 模型 usage 以服务商返回为准；缺失或失败时使用保守估算，可能与实际账单存在差异。
- 主人 QQ 号/白名单变更需修改 `config.local.toml` 后重启；密钥轮换修改 `secrets.local.env` 后重启即可，无需改代码。

## 版本完成与上传 GitHub

每次版本完成并确认 `python -m pytest -q` 全部通过后，请把本机改动上传到 GitHub 仓库（`config.local.toml`、`secrets.local.env`、`data/` 已在 `.gitignore` 中，不要强制提交）：

```powershell
git status
git add -A
git commit -m "说明本次版本的改动"
git push
```
