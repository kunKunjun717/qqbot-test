# tests：验收测试

这里按 `needs.md` 第 6 节的验收标准（AC-01 ~ AC-20）编写自动化测试。

- 运行：在项目根目录执行 `python -m pytest -q`。
- 测试不联网、不使用真实 API key；模型与 OneBot 都用 `conftest.py` 中的替身。
- 新增功能时，请同时在对应测试文件补充验收场景，并更新 `README.md` 的测试对照表。

| 文件 | 覆盖内容 |
| --- | --- |
| `test_permissions_commands.py` | 权限、白名单、风格卡、二次确认、传话、密钥脱敏、提示词注入、长期记忆 |
| `test_quota_models.py` | token 配额、并发扣减、模型重试与备用、用量计量 |
| `test_stickers.py` | 本地表情包匹配/冷却/拒绝、QQ 图片保存、停用联网图片搜索 |
| `test_emoji_tags.py` | QQ 表情标签记录与自动入库 |
| `test_web_info.py` | 联网信息查询（开关、天气、历史上的今天、失败说明、仅文本搜索） |
| `test_config_web.py` | 本地网页配置的读取、保存、密钥不回显 |
