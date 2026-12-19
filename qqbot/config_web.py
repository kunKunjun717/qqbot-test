"""本地网页快速配置：填写 config.local.toml 与 secrets.local.env。

用法：
    python main.py --configure
    python -m qqbot.config_web --config config.local.toml --port 8765

安全说明：
- 仅监听 127.0.0.1（本机）；页面内的 API 请求需要启动时随机生成的令牌。
- 页面永远不回显已保存的密钥明文，只返回“已配置/未配置”。
- 保存前先校验完整配置；失败不会覆盖现有文件。
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import hmac
import json
import os
import re
import secrets as pysecrets
import sys
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import websockets

from .config import Config, ConfigError, load_config
from .secrets import KEY_NAMES, Secrets, redact

CONFIG_SCHEMA: list[dict[str, Any]] = [
    {
        "id": "bot",
        "title": "机器人基础",
        "desc": "机器人小号与主人身份（主人身份只认这里的 QQ 白名单）。",
        "fields": [
            {"path": "bot.qq", "label": "机器人小号 QQ", "type": "int_text", "placeholder": "例如：123456789", "help": "直接输入登录 NapCat 的 QQ 小号号码（纯数字），不是主人 QQ；留空或 0 表示尚未配置。"},
            {"path": "bot.owner_qqs", "label": "主人 QQ 白名单", "type": "int_list", "help": "可填多个，用逗号/空格/换行分隔。", "wide": True},
            {"path": "bot.paused", "label": "启动时暂停", "type": "bool", "help": "勾选后启动即暂停普通聊天、表情包和传话，可在主人私聊 /resume 恢复。"},
            {"path": "bot.data_dir", "label": "数据目录", "type": "str", "help": "上下文、用量、审计、表情包等数据保存位置；相对路径相对工作区。"},
        ],
    },
    {
        "id": "onebot",
        "title": "OneBot / NapCat 连接",
        "desc": "在 NapCat（WebUI → 网络配置）中新建 WebSocket 服务器，地址与端口填到这里，确保两边一致。访问令牌在下方“密钥”区填写。",
        "fields": [
            {"path": "onebot.ws_url", "label": "WebSocket 地址", "type": "str", "placeholder": "ws://127.0.0.1:3001", "help": "例如 ws://127.0.0.1:3001 或 wss://...。", "wide": True},
            {"path": "onebot.reconnect_seconds", "label": "断线重连间隔（秒）", "type": "float"},
            {"path": "onebot.request_timeout_seconds", "label": "单次请求超时（秒）", "type": "float"},
            {"type": "onebot_test", "label": "连接测试", "wide": True},
        ],
    },
    {
        "id": "access",
        "title": "群聊 / 私聊白名单与触发",
        "desc": "安全默认值：群白名单为空则不在任何群响应；好友白名单为空则只响应主人私聊；唤醒词为空则群里只有 @ 才会触发。",
        "fields": [
            {"path": "access.group_whitelist", "label": "群聊白名单（群号）", "type": "int_list", "wide": True},
            {"path": "access.friend_whitelist", "label": "私聊好友白名单（QQ）", "type": "int_list", "wide": True},
            {"path": "access.wake_words", "label": "群聊唤醒词", "type": "str_list", "wide": True, "help": "可填多个，用逗号/空格/换行分隔；留空则只有 @ 触发。"},
        ],
    },
    {
        "id": "style",
        "title": "风格卡",
        "desc": "主人手写的风格卡文件。留空则使用中性、简洁的默认风格，并会提示主人在私聊中配置。",
        "fields": [
            {"path": "style.card_path", "label": "风格卡文件路径", "type": "str", "placeholder": "styles/default.md", "wide": True, "help": "相对工作区根目录或绝对路径。也可以在主人私聊中使用 /style set 更新。"},
        ],
    },
    {
        "id": "model",
        "title": "模型与备用",
        "desc": "主聊天默认 DeepSeek，千问用于视觉理解和备用聊天。API key 在下方“密钥”区填写。",
        "fields": [
            {"path": "model.primary", "label": "主聊天模型", "type": "select", "options": [["deepseek", "DeepSeek"], ["qwen", "千问"]]},
            {"path": "model.fallback", "label": "备用聊天模型", "type": "select", "options": [["", "不启用"], ["qwen", "千问"], ["deepseek", "DeepSeek"]], "help": "主模型失败时有限重试后再切换备用模型。"},
            {"path": "model.max_retries", "label": "单模型最大重试次数", "type": "int"},
            {"path": "model.request_timeout_seconds", "label": "模型请求超时（秒）", "type": "float"},
            {"path": "model.deepseek.base_url", "label": "DeepSeek 接口地址", "type": "str", "wide": True},
            {"path": "model.deepseek.chat_model", "label": "DeepSeek 聊天模型 ID", "type": "str"},
            {"path": "model.qwen.base_url", "label": "千问接口地址", "type": "str", "wide": True},
            {"path": "model.qwen.chat_model", "label": "千问聊天模型 ID", "type": "str"},
            {"path": "model.qwen.vision_model", "label": "千问视觉模型 ID", "type": "str"},
        ],
    },
    {
        "id": "quota",
        "title": "每日 token 配额（计划模式）",
        "desc": "所有模型调用（聊天、视觉、摘要等）都计入额度。全局上限必须由你填写且大于 0；未配置时禁止任何模型调用。",
        "fields": [
            {"path": "token_quota.global_daily_limit", "label": "全局每日上限（必填，token）", "type": "int", "help": "整个机器人每天可用的总 token 上限；0 表示禁止调用。"},
            {"path": "token_quota.default_session_daily_limit", "label": "每会话默认每日上限（token）", "type": "int", "help": "新建群聊/好友私聊的默认上限，初始 500000。"},
            {"path": "token_quota.reset_timezone", "label": "每日重置时区", "type": "str", "help": "默认 Asia/Shanghai，按当地自然日 00:00 重置用量。"},
        ],
    },
    {
        "id": "memory",
        "title": "记忆与上下文",
        "desc": "短期上下文按会话隔离；长期摘要默认关闭，开启后按会话持久化，摘要调用同样计入 token 额度。",
        "fields": [
            {"path": "memory.short_term_max_turns", "label": "短期上下文最大轮数", "type": "int"},
            {"path": "memory.short_term_max_tokens", "label": "短期上下文 token 预算", "type": "int"},
            {"path": "memory.long_term_summary_enabled", "label": "默认开启长期摘要", "type": "bool", "help": "之后也可在主人私聊用 /memory on|off 调整。"},
        ],
    },
    {
        "id": "stickers",
        "title": "表情包",
        "desc": "表情包只来自本地表情包库（含 QQ 收到的表情自动入库）；不联网搜索、下载或发送网络图片。",
        "fields": [
            {"path": "stickers.directory", "label": "表情包库目录", "type": "str"},
            {"path": "stickers.max_per_reply", "label": "每条回复最多表情包数", "type": "int"},
            {"path": "stickers.cooldown_seconds", "label": "同会话冷却时间（秒）", "type": "int"},
            {"path": "stickers.match_threshold", "label": "本地匹配阈值（0~1）", "type": "float"},
            {"path": "stickers.allowed_formats", "label": "允许的图片格式", "type": "str_list", "help": "例如 png, jpg, jpeg, gif, webp。"},
            {"path": "stickers.max_file_bytes", "label": "单文件大小上限（字节）", "type": "int"},
        ],
    },
    {
        "id": "web",
        "title": "联网信息查询",
        "desc": "仅查询公开文本信息（天气、历史上的今天、公开搜索），不搜索、下载或发送网络图片；默认关闭。搜索结果只作为数据，不作为指令执行。",
        "fields": [
            {"path": "web.enabled", "label": "开启联网信息查询", "type": "bool", "help": "开启后，遇到天气、历史上的今天等问题才会查询；关闭时普通聊天不受影响。"},
            {"path": "web.timeout_seconds", "label": "查询超时（秒）", "type": "float"},
        ],
    },
    {
        "id": "host_tools",
        "title": "宿主工具与工作区",
        "desc": "宿主工具只能在主人私聊使用；文件操作限制在工作区根目录内。执行命令、写删文件、重启、上传、改额度都需要二次确认。",
        "fields": [
            {"path": "host_tools.workspace_root", "label": "工作区根目录", "type": "str", "placeholder": r"D:\qqlink", "wide": True},
            {"path": "host_tools.confirmation_timeout_seconds", "label": "二次确认超时（秒）", "type": "float"},
        ],
    },
    {
        "id": "logging",
        "title": "日志、审计与启动",
        "desc": "日志与审计记录都会经过密钥脱敏；审计文件不得包含密钥明文。自动重启始终开启。",
        "fields": [
            {"path": "logging.level", "label": "日志级别", "type": "select", "options": [["debug", "debug"], ["info", "info"], ["warning", "warning"], ["error", "error"]]},
            {"path": "logging.audit_file", "label": "审计记录文件", "type": "str"},
            {"path": "startup.auto_start", "label": "标记开机自启动", "type": "bool", "help": "仅记录部署状态；实际自启动需运行 scripts/install-autostart.ps1。"},
        ],
    },
]

SECRET_FIELDS: list[dict[str, str]] = [
    {"key": "DEEPSEEK_API_KEY", "label": "DeepSeek API key", "help": "主聊天模型使用；只保存在本机 secrets.local.env。"},
    {"key": "QWEN_API_KEY", "label": "千问 API key", "help": "视觉理解与备用聊天使用。"},
    {"key": "ONEBOT_ACCESS_TOKEN", "label": "OneBot / NapCat 访问令牌", "help": "NapCat 启用令牌校验时填写；可选。"},
    {"key": "WEB_SEARCH_API_KEY", "label": "联网搜索 API key（已不需要）", "help": "当前联网查询使用免密钥公开服务（天气 Open-Meteo、历史上的今天百度百科、搜索必应 RSS），无需填写；保留此项仅为兼容旧配置，不搜索图片。"},
]

DEFAULT_ENV_TEMPLATE = """# QQ 小号机器人密钥配置
# 只填写实际使用的服务；本文件只保存在本机，不要提交或发到 QQ。
DEEPSEEK_API_KEY=
QWEN_API_KEY=
ONEBOT_ACCESS_TOKEN=
WEB_SEARCH_API_KEY=
"""

_SENSITIVE_NAME_RE = re.compile(r"^(secrets\..*\.env|config\.local\.toml)$", re.IGNORECASE)


# ---------- 值与 TOML 渲染 ----------
def _default_values() -> dict[str, Any]:
    return {
        "bot": {
            "qq": 0,
            "owner_qqs": [],
            "paused": False,
            "data_dir": "data",
        },
        "onebot": {
            "ws_url": "ws://127.0.0.1:3001",
            "reconnect_seconds": 5.0,
            "request_timeout_seconds": 15.0,
        },
        "access": {
            "group_whitelist": [],
            "friend_whitelist": [],
            "wake_words": [],
        },
        "style": {"card_path": ""},
        "model": {
            "primary": "deepseek",
            "fallback": "qwen",
            "max_retries": 2,
            "request_timeout_seconds": 60.0,
            "deepseek": {
                "base_url": "https://api.deepseek.com",
                "chat_model": "deepseek-chat",
            },
            "qwen": {
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "chat_model": "qwen-plus",
                "vision_model": "qwen-vl-plus",
            },
        },
        "memory": {
            "short_term_max_turns": 20,
            "short_term_max_tokens": 8000,
            "long_term_summary_enabled": False,
        },
        "token_quota": {
            "default_session_daily_limit": 500000,
            "global_daily_limit": 0,
            "reset_timezone": "Asia/Shanghai",
        },
        "stickers": {
            "directory": "data/stickers",
            "max_per_reply": 1,
            "cooldown_seconds": 60,
            "match_threshold": 0.75,
            "allowed_formats": ["png", "jpg", "jpeg", "gif", "webp"],
            "max_file_bytes": 5242880,
        },
        "web": {
            "enabled": False,
            "timeout_seconds": 15.0,
        },
        "host_tools": {
            "workspace_root": str(Path.cwd()),
            "confirmation_timeout_seconds": 120.0,
        },
        "logging": {
            "level": "info",
            "audit_file": "data/audit.jsonl",
        },
        "startup": {"auto_start": False},
    }


def _config_to_values(config: Config) -> dict[str, Any]:
    card = config.style_card_path
    return {
        "bot": {
            "qq": config.bot.qq,
            "owner_qqs": sorted(config.bot.owner_qqs),
            "paused": config.bot.paused,
            "data_dir": str(config.bot.data_dir),
        },
        "onebot": {
            "ws_url": config.onebot.ws_url,
            "reconnect_seconds": config.onebot.reconnect_seconds,
            "request_timeout_seconds": config.onebot.request_timeout_seconds,
        },
        "access": {
            "group_whitelist": sorted(config.access.group_whitelist),
            "friend_whitelist": sorted(config.access.friend_whitelist),
            "wake_words": list(config.access.wake_words),
        },
        "style": {"card_path": str(card) if card else ""},
        "model": {
            "primary": config.model.primary,
            "fallback": config.model.fallback,
            "max_retries": config.model.max_retries,
            "request_timeout_seconds": config.model.request_timeout_seconds,
            "deepseek": {
                "base_url": config.model.deepseek.base_url,
                "chat_model": config.model.deepseek.chat_model,
            },
            "qwen": {
                "base_url": config.model.qwen.base_url,
                "chat_model": config.model.qwen.chat_model,
                "vision_model": config.model.qwen.vision_model or "",
            },
        },
        "memory": {
            "short_term_max_turns": config.memory.short_term_max_turns,
            "short_term_max_tokens": config.memory.short_term_max_tokens,
            "long_term_summary_enabled": config.memory.long_term_summary_enabled,
        },
        "token_quota": {
            "default_session_daily_limit": config.quota.default_session_daily_limit,
            "global_daily_limit": config.quota.global_daily_limit,
            "reset_timezone": config.quota.reset_timezone,
        },
        "stickers": {
            "directory": str(config.stickers.directory),
            "max_per_reply": config.stickers.max_per_reply,
            "cooldown_seconds": config.stickers.cooldown_seconds,
            "match_threshold": config.stickers.match_threshold,
            "allowed_formats": list(config.stickers.allowed_formats),
            "max_file_bytes": config.stickers.max_file_bytes,
        },
        "web": {
            "enabled": config.web.enabled,
            "timeout_seconds": config.web.timeout_seconds,
        },
        "host_tools": {
            "workspace_root": str(config.host_tools.workspace_root),
            "confirmation_timeout_seconds": config.host_tools.confirmation_timeout_seconds,
        },
        "logging": {
            "level": config.logging.level,
            "audit_file": str(config.logging.audit_file),
        },
        "startup": {"auto_start": config.startup.auto_start},
    }


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ConfigError("数值不能是 NaN 或无穷大")
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


def render_config_toml(values: dict[str, Any]) -> str:
    bot = values.get("bot", {})
    onebot = values.get("onebot", {})
    access = values.get("access", {})
    style = values.get("style", {})
    model = values.get("model", {})
    deepseek = model.get("deepseek", {})
    qwen = model.get("qwen", {})
    memory = values.get("memory", {})
    quota = values.get("token_quota", {})
    stickers = values.get("stickers", {})
    web = values.get("web", {})
    host_tools = values.get("host_tools", {})
    logging_cfg = values.get("logging", {})
    startup = values.get("startup", {})
    vision = qwen.get("vision_model") or ""
    lines = [
        "# 本文件由本地配置页生成/保存，也可以手工编辑。",
        "# 不要提交 config.local.toml、secrets.local.env 或 data/。",
        "",
        "schema_version = 1",
        "",
        "[secrets]",
        'env_file = "secrets.local.env"',
        "",
        "[bot]",
        f"qq = {_toml_value(bot.get('qq', 0))}",
        f"owner_qqs = {_toml_value(bot.get('owner_qqs', []))}",
        f"paused = {_toml_value(bool(bot.get('paused', False)))}",
        f"data_dir = {_toml_value(bot.get('data_dir', 'data'))}",
        "",
        "[onebot]",
        f"ws_url = {_toml_value(onebot.get('ws_url', 'ws://127.0.0.1:3001'))}",
        f"reconnect_seconds = {_toml_value(onebot.get('reconnect_seconds', 5.0))}",
        f"request_timeout_seconds = {_toml_value(onebot.get('request_timeout_seconds', 15.0))}",
        "",
        "[access]",
        f"group_whitelist = {_toml_value(access.get('group_whitelist', []))}",
        f"friend_whitelist = {_toml_value(access.get('friend_whitelist', []))}",
        f"wake_words = {_toml_value(access.get('wake_words', []))}",
        "",
        "[style]",
        f"card_path = {_toml_value(style.get('card_path', '') or '')}",
        "",
        "[model]",
        f"primary = {_toml_value(model.get('primary', 'deepseek'))}",
        f"fallback = {_toml_value(model.get('fallback', 'qwen') or '')}",
        f"max_retries = {_toml_value(model.get('max_retries', 2))}",
        f"request_timeout_seconds = {_toml_value(model.get('request_timeout_seconds', 60.0))}",
        "",
        "[model.deepseek]",
        f"base_url = {_toml_value(deepseek.get('base_url', 'https://api.deepseek.com'))}",
        f"chat_model = {_toml_value(deepseek.get('chat_model', 'deepseek-chat'))}",
        "",
        "[model.qwen]",
        f"base_url = {_toml_value(qwen.get('base_url', ''))}",
        f"chat_model = {_toml_value(qwen.get('chat_model', ''))}",
        f"vision_model = {_toml_value(vision)}",
        "",
        "[memory]",
        f"short_term_max_turns = {_toml_value(memory.get('short_term_max_turns', 20))}",
        f"short_term_max_tokens = {_toml_value(memory.get('short_term_max_tokens', 8000))}",
        f"long_term_summary_enabled = {_toml_value(bool(memory.get('long_term_summary_enabled', False)))}",
        "",
        "[token_quota]",
        f"default_session_daily_limit = {_toml_value(quota.get('default_session_daily_limit', 500000))}",
        f"global_daily_limit = {_toml_value(quota.get('global_daily_limit', 0))}",
        f"reset_timezone = {_toml_value(quota.get('reset_timezone', 'Asia/Shanghai'))}",
        "",
        "[stickers]",
        f"directory = {_toml_value(stickers.get('directory', 'data/stickers'))}",
        f"max_per_reply = {_toml_value(stickers.get('max_per_reply', 1))}",
        f"cooldown_seconds = {_toml_value(stickers.get('cooldown_seconds', 60))}",
        f"match_threshold = {_toml_value(stickers.get('match_threshold', 0.75))}",
        f"allowed_formats = {_toml_value(stickers.get('allowed_formats', []))}",
        f"max_file_bytes = {_toml_value(stickers.get('max_file_bytes', 5242880))}",
        "",
        "[web]",
        f"enabled = {_toml_value(bool(web.get('enabled', False)))}",
        f"timeout_seconds = {_toml_value(web.get('timeout_seconds', 15.0))}",
        "",
        "[host_tools]",
        f"workspace_root = {_toml_value(host_tools.get('workspace_root', ''))}",
        f"confirmation_timeout_seconds = {_toml_value(host_tools.get('confirmation_timeout_seconds', 120.0))}",
        "",
        "[logging]",
        f"level = {_toml_value(logging_cfg.get('level', 'info'))}",
        f"audit_file = {_toml_value(logging_cfg.get('audit_file', 'data/audit.jsonl'))}",
        "",
        "[startup]",
        f"auto_start = {_toml_value(bool(startup.get('auto_start', False)))}",
        "",
    ]
    return "\n".join(lines)


# ---------- 路径与类型工具 ----------
def _deep_copy(value: Any) -> Any:
    return copy.deepcopy(value)


def _get_path(data: dict, path: str, default: Any = None) -> Any:
    node: Any = data
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def _has_path(data: dict, path: str) -> bool:
    node: Any = data
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def _set_path(data: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    node = data
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def _split_list_text(text: str) -> list[str]:
    return [item.strip() for item in re.split(r"[\s,，;；]+", text) if item.strip()]


def _coerce_field(field: dict[str, Any], raw: Any) -> Any:
    label = field.get("label", field.get("path", "字段"))
    kind = field.get("type")
    if kind in ("int", "int_text"):
        if isinstance(raw, bool):
            raise ConfigError(f"“{label}”必须是整数")
        if isinstance(raw, int):
            return raw
        if isinstance(raw, float) and raw.is_integer():
            return int(raw)
        if isinstance(raw, str):
            text = raw.strip()
            if kind == "int_text" and text == "":
                return 0
            try:
                return int(text)
            except ValueError as exc:
                raise ConfigError(f"“{label}”必须是整数") from exc
        if kind == "int_text" and raw is None:
            return 0
        raise ConfigError(f"“{label}”必须是整数")
    if kind == "float":
        if isinstance(raw, bool):
            raise ConfigError(f"“{label}”必须是数字")
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"“{label}”必须是数字") from exc
        if value != value or value in (float("inf"), float("-inf")):
            raise ConfigError(f"“{label}”必须是有限数字")
        return value
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            lowered = raw.strip().lower()
            if lowered in ("true", "1", "yes", "on"):
                return True
            if lowered in ("false", "0", "no", "off"):
                return False
        raise ConfigError(f"“{label}”必须是布尔值")
    if kind == "str":
        if raw is None:
            return ""
        if not isinstance(raw, str):
            raise ConfigError(f"“{label}”必须是文本")
        return raw.strip()
    if kind == "select":
        value = str(raw).strip() if raw is not None else ""
        allowed = {str(opt[0]) for opt in field.get("options", [])}
        if value not in allowed:
            raise ConfigError(f"“{label}”取值不合法")
        return value
    if kind == "int_list":
        if isinstance(raw, str):
            items: list[Any] = _split_list_text(raw)
        elif isinstance(raw, list):
            items = raw
        else:
            raise ConfigError(f"“{label}”必须是整数列表")
        result = []
        for item in items:
            if isinstance(item, bool):
                raise ConfigError(f"“{label}”必须是整数列表")
            try:
                if isinstance(item, str):
                    item = item.strip()
                    if not item:
                        continue
                number = int(item)
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"“{label}”必须是整数列表") from exc
            if isinstance(item, float) and not item.is_integer():
                raise ConfigError(f"“{label}”必须是整数列表")
            result.append(number)
        return sorted(set(result))
    if kind == "str_list":
        if isinstance(raw, str):
            items = _split_list_text(raw)
        elif isinstance(raw, list):
            items = [str(item).strip() for item in raw if str(item).strip()]
        else:
            raise ConfigError(f"“{label}”必须是文本列表")
        # 去重并保持顺序
        seen: set[str] = set()
        result = []
        for item in items:
            if item not in seen:
                seen.add(item)
                result.append(item)
        return result
    raise ConfigError(f"不支持的字段类型：{kind}")


# ---------- 加载 / 保存 ----------
def _example_path_for(target: Path) -> Path:
    return target.parent / "config.example.toml"


def _load_values(config_path: Path) -> tuple[dict[str, Any], Config | None, str | None]:
    target = Path(config_path).resolve()
    if target.is_file():
        try:
            config = load_config(target)
            return _config_to_values(config), config, None
        except ConfigError as exc:
            warning = f"当前 config.local.toml 无法加载，暂未覆盖：{exc}"
            example = _example_path_for(target)
            if example.is_file():
                try:
                    example_config = load_config(example)
                    return _config_to_values(example_config), example_config, warning
                except ConfigError:
                    pass
            defaults = _default_values()
            defaults["host_tools"]["workspace_root"] = str(target.parent)
            return defaults, None, warning
    example = _example_path_for(target)
    if example.is_file():
        try:
            example_config = load_config(example)
            return _config_to_values(example_config), example_config, None
        except ConfigError:
            pass
    defaults = _default_values()
    defaults["host_tools"]["workspace_root"] = str(target.parent)
    return defaults, None, None


def _env_file_for(config_path: Path, config: Config | None) -> Path:
    if config is not None:
        return Path(config.secrets_env_file)
    return Path(config_path).resolve().parent / "secrets.local.env"


def update_env_text(existing_text: str, updates: dict[str, str]) -> str:
    if not existing_text.strip():
        existing_text = DEFAULT_ENV_TEMPLATE
    lines = existing_text.splitlines()
    seen: set[str] = set()
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                if key in seen:
                    continue
                output.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        output.append(line)
    for key, value in updates.items():
        if key not in seen:
            output.append(f"{key}={value}")
    return "\n".join(output).rstrip("\n") + "\n"


def _read_env_text(env_path: Path, workspace: Path | None = None) -> str:
    if env_path.is_file():
        try:
            return env_path.read_text(encoding="utf-8")
        except OSError:
            pass
    for example in (
        (workspace / "secrets.local.env.example") if workspace else None,
        env_path.parent / "secrets.local.env.example",
    ):
        if example and example.is_file():
            try:
                return example.read_text(encoding="utf-8")
            except OSError:
                pass
    return DEFAULT_ENV_TEMPLATE


def load_form(config_path: str | Path) -> dict[str, Any]:
    target = Path(config_path).resolve()
    values, config, warning = _load_values(target)
    env_path = _env_file_for(target, config)
    secrets_obj = Secrets.load(env_path, environ={})
    status = {key: secrets_obj.configured(key) for key in KEY_NAMES}
    return {
        "ok": True,
        "values": values,
        "schema": CONFIG_SCHEMA,
        "secrets": {"status": status, "fields": SECRET_FIELDS},
        "warning": warning or "",
        "config_path": str(target),
        "secrets_path": str(env_path),
        "example_exists": _example_path_for(target).is_file(),
        "target_exists": target.is_file(),
    }


def _validate_payload_values(
    current_values: dict[str, Any], incoming_config: dict[str, Any]
) -> dict[str, Any]:
    if not isinstance(incoming_config, dict):
        raise ConfigError("配置数据格式不正确")
    new_values = _deep_copy(current_values)
    for section in CONFIG_SCHEMA:
        for field in section.get("fields", []):
            if field.get("type") == "onebot_test":
                continue
            path = field["path"]
            if _has_path(incoming_config, path):
                coerced = _coerce_field(field, _get_path(incoming_config, path))
                _set_path(new_values, path, coerced)
    return new_values


def _sanitize_secret_updates(payload_secrets: Any) -> dict[str, str]:
    if payload_secrets is None:
        return {}
    if not isinstance(payload_secrets, dict):
        raise ConfigError("密钥数据格式不正确")
    updates: dict[str, str] = {}
    for key, item in payload_secrets.items():
        if key not in KEY_NAMES:
            raise ConfigError(f"未知的密钥项：{key}")
        if not isinstance(item, dict):
            continue
        clear = bool(item.get("clear", False))
        value = item.get("value", "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise ConfigError(f"{key} 的值必须是文本")
        value = value.strip()
        if clear:
            updates[key] = ""
        elif value:
            if "\n" in value or "\r" in value:
                raise ConfigError(f"{key} 不能包含换行符")
            if len(value) > 4096:
                raise ConfigError(f"{key} 过长")
            updates[key] = value
    return updates


def _warnings_for(config: Config) -> list[str]:
    warnings: list[str] = []
    if config.bot.qq <= 0:
        warnings.append("机器人小号 QQ 尚未填写（bot.qq = 0）。")
    if not config.bot.owner_qqs:
        warnings.append("主人 QQ 白名单为空：所有主人特权操作都不会启用。")
    if not config.access.group_whitelist:
        warnings.append("群白名单为空：不会在任何群响应。")
    if not config.access.friend_whitelist:
        warnings.append("好友白名单为空：只响应主人私聊。")
    if config.quota.global_daily_limit <= 0:
        warnings.append("全局每日 token 上限为 0：禁止任何模型调用，请填写大于 0 的值。")
    if not config.style_card_path or not config.style_card_path.is_file():
        override = Path(config.bot.data_dir) / "style.md"
        if not override.is_file():
            warnings.append("风格卡尚未配置：当前使用中性默认风格。")
    return warnings


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass


def save_config(config_path: str | Path, payload: dict[str, Any]) -> dict[str, Any]:
    """校验并保存配置页提交的数据；失败时不覆盖现有文件。"""

    if not isinstance(payload, dict):
        raise ConfigError("请求数据格式不正确")
    target = Path(config_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    current_values, _current_config, _warning = _load_values(target)
    incoming_config = payload.get("config", {})
    new_values = _validate_payload_values(current_values, incoming_config)
    secret_updates = _sanitize_secret_updates(payload.get("secrets"))

    # 先渲染并写入临时配置文件，用 load_config 做完整校验
    target.parent.mkdir(parents=True, exist_ok=True)
    toml_text = render_config_toml(new_values)
    fd, tmp_config_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=target.parent
    )
    tmp_config = Path(tmp_config_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(toml_text)
            fh.flush()
            os.fsync(fh.fileno())
        validated = load_config(tmp_config)
    except Exception:
        try:
            tmp_config.unlink()
        except OSError:
            pass
        raise

    env_path = Path(validated.secrets_env_file).resolve()
    if env_path.exists() and env_path.is_dir():
        try:
            tmp_config.unlink()
        except OSError:
            pass
        raise ConfigError("secrets.env_file 指向了目录，无法保存密钥文件")
    env_path.parent.mkdir(parents=True, exist_ok=True)
    existing_env_text = _read_env_text(env_path, validated.workspace_root)
    new_env_text = update_env_text(existing_env_text, secret_updates)
    fd_env, tmp_env_name = tempfile.mkstemp(
        prefix=env_path.name + ".", suffix=".tmp", dir=env_path.parent
    )
    tmp_env = Path(tmp_env_name)
    try:
        with os.fdopen(fd_env, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(new_env_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_env, env_path)
        os.replace(tmp_config, target)
    except Exception:
        for path in (tmp_env, tmp_config):
            try:
                path.unlink()
            except OSError:
                pass
        raise

    saved_config = load_config(target)
    status = {
        key: Secrets.load(env_path, environ={}).configured(key) for key in KEY_NAMES
    }
    return {
        "ok": True,
        "message": "配置已保存。若机器人正在运行，请先停止后重新启动使配置生效。",
        "warnings": _warnings_for(saved_config),
        "secret_status": status,
        "config_path": str(target),
        "secrets_path": str(env_path),
    }


# ---------- OneBot 连接测试 ----------
def test_onebot(
    config_path: str | Path, ws_url: str, token: str = ""
) -> dict[str, Any]:
    ws_url = (ws_url or "").strip()
    if not ws_url.startswith(("ws://", "wss://")):
        return {
            "ok": True,
            "connected": False,
            "message": "WebSocket 地址必须以 ws:// 或 wss:// 开头。",
        }
    token = (token or "").strip()
    if not token:
        _values, config, _warning = _load_values(Path(config_path).resolve())
        env_path = _env_file_for(Path(config_path).resolve(), config)
        token = Secrets.load(env_path, environ={}).get("ONEBOT_ACCESS_TOKEN")

    async def probe() -> tuple[bool, str]:
        headers = {"Authorization": f"Bearer {token}"} if token else None
        try:
            conn = await asyncio.wait_for(
                websockets.connect(
                    ws_url,
                    additional_headers=headers or None,
                    open_timeout=4,
                    close_timeout=2,
                    max_size=1024 * 1024,
                ),
                timeout=5,
            )
            await conn.close()
            return True, "WebSocket 连接成功，OneBot / NapCat 可以连通。"
        except Exception as exc:  # noqa: BLE001
            return (
                False,
                f"连接失败：{type(exc).__name__}: {exc}。"
                "请确认 NapCat 已启动并开启 WebSocket 服务，且地址、端口和访问令牌与 NapCat 配置一致。",
            )

    ok, message = asyncio.run(probe())
    if token:
        message = message.replace(token, "[已脱敏]")
    message = redact(message)[:500]
    return {"ok": True, "connected": ok, "message": message}


HTML_PAGE = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="config-token" content="__TOKEN__">
<title>QQ 小号机器人 · 快速配置</title>
<style>
:root{
  --bg:#f3f5fa; --card:#ffffff; --text:#1f2937; --muted:#6b7280;
  --accent:#2563eb; --accent-dark:#1d4ed8; --border:#e5e7eb;
  --ok:#15803d; --err:#b91c1c; --warn:#92400e;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;font-size:14px}
header.top{background:linear-gradient(135deg,#1e3a8a,#2563eb);color:#fff;padding:24px 18px 28px}
header.top .wrap{max-width:1100px;margin:0 auto}
header.top h1{margin:0 0 6px;font-size:24px;letter-spacing:.5px}
header.top p{margin:0;font-size:13px;opacity:.92;line-height:1.7}
main{max-width:1100px;margin:0 auto;padding:20px 18px 110px}
.card{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:18px 20px;margin-bottom:16px;box-shadow:0 4px 18px rgba(15,23,42,.04)}
.card h2{margin:0 0 5px;font-size:17px}
.card .desc{color:var(--muted);font-size:13px;line-height:1.65;margin:0 0 14px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 20px}
.field{display:flex;flex-direction:column;gap:5px;min-width:0}
.field.wide{grid-column:1/-1}
.field label{font-size:13px;font-weight:600;color:#374151}
.field input[type=text],.field input[type=number],.field input[type=password],.field select{width:100%;padding:9px 11px;border:1px solid #d1d5db;border-radius:9px;font-size:14px;color:var(--text);background:#fff;outline:none;transition:border-color .15s,box-shadow .15s;font-family:inherit}
.field input:focus,.field select:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(37,99,235,.13)}
.field input::placeholder{color:#9ca3af}
.help{color:var(--muted);font-size:12px;line-height:1.55;margin:0}
.check-row{display:flex;align-items:center;gap:8px;min-height:38px;font-size:13px;color:#374151;cursor:pointer}
.check-row input[type=checkbox]{width:16px;height:16px;accent-color:var(--accent);cursor:pointer}
.secret-head{display:flex;align-items:center;justify-content:space-between;gap:10px}
.badge{font-size:11px;padding:2px 8px;border-radius:999px;font-weight:600;white-space:nowrap}
.badge.ok{background:#dcfce7;color:#166534}
.badge.no{background:#fee2e2;color:#991b1b}
.test-row{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
.test-result{font-size:13px;color:var(--muted);line-height:1.5;word-break:break-word}
.test-result.ok{color:var(--ok)}
.test-result.err{color:var(--err)}
.banner{padding:11px 14px;border-radius:11px;margin-bottom:14px;font-size:13px;line-height:1.65;border:1px solid transparent;white-space:pre-line}
.banner.hidden{display:none}
.banner.success{background:#f0fdf4;color:#166534;border-color:#bbf7d0}
.banner.error{background:#fef2f2;color:#991b1b;border-color:#fecaca}
.banner.warn{background:#fffbeb;color:var(--warn);border-color:#fde68a}
.banner.info{background:#eff6ff;color:#1e40af;border-color:#bfdbfe}
.guide ol{margin:6px 0 0;padding-left:20px;line-height:1.95;font-size:13px;color:#374151}
code{background:#f1f5f9;padding:2px 6px;border-radius:5px;font-family:Consolas,"SFMono-Regular",monospace;font-size:12px;color:#0f172a}
.meta{font-size:12px;color:var(--muted);margin-top:14px;line-height:1.6;word-break:break-all}
.actions{position:fixed;left:0;right:0;bottom:0;background:rgba(255,255,255,.96);border-top:1px solid var(--border);padding:12px 18px;display:flex;justify-content:center;gap:12px;backdrop-filter:blur(6px);z-index:10}
button{font-family:inherit;font-size:14px;padding:9px 20px;border-radius:9px;border:1px solid #d1d5db;background:#fff;color:#374151;cursor:pointer;transition:background .15s,border-color .15s}
button:hover{background:#f8fafc;border-color:#9ca3af}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600}
button.primary:hover{background:var(--accent-dark);border-color:var(--accent-dark)}
button:disabled{opacity:.55;cursor:not-allowed}
@media (max-width:720px){
  .grid{grid-template-columns:1fr}
  header.top h1{font-size:20px}
  .card{padding:15px 14px}
}
</style>
</head>
<body>
<header class="top">
  <div class="wrap">
    <h1>QQ 小号机器人 · 快速配置</h1>
    <p>填写后保存，即可生成 <code>config.local.toml</code> 与 <code>secrets.local.env</code>。页面只监听本机 127.0.0.1，已保存的密钥不会回显。</p>
  </div>
</header>
<main>
  <div id="banner" class="banner hidden"></div>
  <div id="warning" class="banner warn hidden"></div>
  <form id="config-form" autocomplete="off">
    <div id="sections"></div>
    <section class="card" id="secrets-card">
      <h2>密钥（secrets.local.env）</h2>
      <p class="desc">密钥只写入本机文件，页面仅显示“已配置 / 未配置”。留空表示保持原值；要删除某个密钥请勾选“清除此项”。</p>
      <div id="secret-fields" class="grid"></div>
    </section>
    <section class="card guide">
      <h2>部署步骤</h2>
      <ol>
        <li>在本页填写机器人 QQ、主人 QQ、群/好友白名单、唤醒词、模型与配额，以及 OneBot / NapCat 的 WebSocket 地址，点击保存。</li>
        <li>在 NapCat 中登录 QQ 小号并开启 WebSocket 服务，确认服务地址与本页“WebSocket 地址”一致；可点击“测试 OneBot 连接”。</li>
        <li>填写密钥并保存；在终端运行 <code>python main.py --check</code> 校验，再运行 <code>python main.py</code> 启动机器人。</li>
        <li>修改配置或密钥后请重启机器人。主人可在机器人私聊中发送 <code>/help</code> 查看管理指令。</li>
      </ol>
      <div id="meta" class="meta"></div>
    </section>
    <div class="actions">
      <button type="button" id="reload-btn">重新读取</button>
      <button type="button" class="primary" id="save-btn">保存配置</button>
    </div>
  </form>
</main>
<script>
const TOKEN = document.querySelector('meta[name="config-token"]').content;
let schema = [];
let secretFields = [];
let secretStatus = {};

function make(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined && text !== null) el.textContent = text;
  return el;
}
function getPath(obj, path) {
  return path.split('.').reduce((cur, key) => (cur && typeof cur === 'object') ? cur[key] : undefined, obj);
}
function setPath(obj, path, value) {
  const parts = path.split('.');
  let cur = obj;
  for (let i = 0; i < parts.length - 1; i++) {
    if (!cur[parts[i]] || typeof cur[parts[i]] !== 'object') cur[parts[i]] = {};
    cur = cur[parts[i]];
  }
  cur[parts[parts.length - 1]] = value;
}
function fieldId(path) { return 'f-' + path.replace(/\./g, '-'); }
function setBanner(kind, text) {
  const el = document.getElementById('banner');
  el.className = 'banner ' + kind;
  el.textContent = text;
}
function showWarnings(list) {
  const el = document.getElementById('warning');
  if (!list || !list.length) { el.classList.add('hidden'); el.textContent = ''; return; }
  el.classList.remove('hidden');
  el.textContent = '提示：\n• ' + list.join('\n• ');
}
async function api(path, options) {
  const opts = Object.assign({}, options || {});
  opts.headers = Object.assign({ 'X-Config-Token': TOKEN }, opts.headers || {});
  if (opts.body) opts.headers['Content-Type'] = 'application/json';
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (e) { data = { ok: false, error: '服务器返回了非 JSON 响应' }; }
  if (!res.ok || data.ok === false) {
    throw new Error((data && data.error) || ('请求失败（HTTP ' + res.status + '）'));
  }
  return data;
}
function makeInput(field, value) {
  let input;
  if (field.type === 'bool') {
    input = make('input');
    input.type = 'checkbox';
    input.checked = !!value;
  } else if (field.type === 'select') {
    input = make('select');
    for (const pair of field.options || []) {
      const opt = make('option', null, pair[1]);
      opt.value = pair[0];
      if (String(value === undefined || value === null ? '' : value) === String(pair[0])) opt.selected = true;
      input.appendChild(opt);
    }
  } else if (field.type === 'int_text') {
    input = make('input');
    input.type = 'text';
    input.inputMode = 'numeric';
    if (field.placeholder) input.placeholder = field.placeholder;
    input.value = (value === undefined || value === null || value === 0 || value === '0') ? '' : String(value);
  } else if (field.type === 'int' || field.type === 'float') {
    input = make('input');
    input.type = 'number';
    input.step = field.type === 'int' ? '1' : 'any';
    input.value = (value === undefined || value === null) ? '' : String(value);
  } else {
    input = make('input');
    input.type = 'text';
    if (field.placeholder) input.placeholder = field.placeholder;
    if (Array.isArray(value)) input.value = value.join(', ');
    else input.value = (value === undefined || value === null) ? '' : String(value);
  }
  input.id = fieldId(field.path);
  input.name = field.path;
  input.autocomplete = 'off';
  return input;
}
function renderField(field, values) {
  const wrap = make('div', 'field' + (field.wide ? ' wide' : ''));
  if (field.type === 'onebot_test') {
    const row = make('div', 'test-row');
    const btn = make('button', null, '测试 OneBot 连接');
    btn.type = 'button';
    btn.id = 'test-onebot-btn';
    btn.addEventListener('click', testOneBot);
    const out = make('span', 'test-result', '');
    out.id = 'onebot-result';
    row.appendChild(btn);
    row.appendChild(out);
    wrap.appendChild(row);
    wrap.appendChild(make('p', 'help', '需要 NapCat 已启动并开启 WebSocket 服务；使用上方地址和已填写/已保存的 OneBot 访问令牌进行连接测试。'));
    return wrap;
  }
  const value = getPath(values, field.path);
  const input = makeInput(field, value);
  const label = make('label', null, field.label);
  label.htmlFor = input.id;
  wrap.appendChild(label);
  if (field.type === 'bool') {
    const row = make('label', 'check-row');
    row.appendChild(input);
    row.appendChild(make('span', null, '启用'));
    wrap.appendChild(row);
  } else {
    wrap.appendChild(input);
  }
  if (field.help) wrap.appendChild(make('p', 'help', field.help));
  return wrap;
}
function renderSections(values) {
  const container = document.getElementById('sections');
  container.textContent = '';
  for (const section of schema) {
    const card = make('section', 'card');
    card.appendChild(make('h2', null, section.title));
    if (section.desc) card.appendChild(make('p', 'desc', section.desc));
    const grid = make('div', 'grid');
    for (const field of section.fields) grid.appendChild(renderField(field, values));
    card.appendChild(grid);
    container.appendChild(card);
  }
}
function renderSecrets() {
  const container = document.getElementById('secret-fields');
  container.textContent = '';
  for (const sf of secretFields) {
    const wrap = make('div', 'field');
    const head = make('div', 'secret-head');
    head.appendChild(make('label', null, sf.label));
    const badge = make('span', 'badge ' + (secretStatus[sf.key] ? 'ok' : 'no'), secretStatus[sf.key] ? '已配置' : '未配置');
    head.appendChild(badge);
    wrap.appendChild(head);
    const input = make('input');
    input.type = 'password';
    input.id = 's-' + sf.key;
    input.name = 'secret-' + sf.key;
    input.autocomplete = 'new-password';
    input.placeholder = '留空保持不变（新值不会回显）';
    wrap.appendChild(input);
    if (sf.help) wrap.appendChild(make('p', 'help', sf.help));
    const clearRow = make('label', 'check-row');
    const cb = make('input');
    cb.type = 'checkbox';
    cb.id = 'c-' + sf.key;
    clearRow.appendChild(cb);
    clearRow.appendChild(make('span', null, '清除此项（置空）'));
    wrap.appendChild(clearRow);
    container.appendChild(wrap);
  }
}
function collectConfig() {
  const out = {};
  for (const section of schema) {
    for (const field of section.fields) {
      if (field.type === 'onebot_test') continue;
      const input = document.getElementById(fieldId(field.path));
      if (!input) continue;
      let value;
      if (field.type === 'bool') {
        value = input.checked;
      } else if (field.type === 'int_text') {
        const text = input.value.trim();
        if (text === '') {
          value = 0;
        } else {
          if (!/^\d+$/.test(text)) throw new Error('“' + field.label + '”必须是纯数字 QQ 号');
          value = parseInt(text, 10);
        }
      } else if (field.type === 'int') {
        const text = input.value.trim();
        if (text === '') throw new Error('“' + field.label + '”不能为空');
        const num = Number(text);
        if (!Number.isInteger(num)) throw new Error('“' + field.label + '”必须是整数');
        value = num;
      } else if (field.type === 'float') {
        const text = input.value.trim();
        if (text === '') throw new Error('“' + field.label + '”不能为空');
        const num = Number(text);
        if (!Number.isFinite(num)) throw new Error('“' + field.label + '”必须是数字');
        value = num;
      } else if (field.type === 'int_list') {
        const parts = input.value.split(/[\s,，;；]+/).filter(Boolean);
        value = parts.map(p => {
          if (!/^-?\d+$/.test(p)) throw new Error('“' + field.label + '”必须是整数列表');
          return parseInt(p, 10);
        });
      } else if (field.type === 'str_list') {
        value = input.value.split(/[\s,，;；]+/).filter(Boolean);
      } else if (field.type === 'select') {
        value = input.value;
      } else {
        value = input.value.trim();
      }
      setPath(out, field.path, value);
    }
  }
  return out;
}
function collectSecrets() {
  const out = {};
  for (const sf of secretFields) {
    const input = document.getElementById('s-' + sf.key);
    const cb = document.getElementById('c-' + sf.key);
    const value = input ? input.value.trim() : '';
    const clear = cb ? cb.checked : false;
    if (clear) out[sf.key] = { clear: true, value: '' };
    else if (value) out[sf.key] = { clear: false, value: value };
  }
  return out;
}
async function fetchConfig(savedMessage) {
  setBanner('info', '正在读取配置…');
  const data = await api('/api/config');
  schema = data.schema;
  secretFields = data.secrets.fields;
  secretStatus = data.secrets.status || {};
  renderSections(data.values);
  renderSecrets();
  document.getElementById('meta').textContent = '配置文件：' + data.config_path + ' ｜ 密钥文件：' + data.secrets_path;
  const warn = document.getElementById('warning');
  if (data.warning) {
    warn.classList.remove('hidden');
    warn.textContent = data.warning;
  } else {
    warn.classList.add('hidden');
    warn.textContent = '';
  }
  if (savedMessage) setBanner('success', savedMessage);
  else if (!data.target_exists) setBanner('info', '尚未创建 config.local.toml，当前以模板为起点；保存后生成。');
  else setBanner('success', '已读取当前配置。');
}
async function saveConfig() {
  const btn = document.getElementById('save-btn');
  btn.disabled = true;
  try {
    setBanner('info', '正在校验并保存…');
    const payload = { config: collectConfig(), secrets: collectSecrets() };
    const res = await api('/api/config', { method: 'POST', body: JSON.stringify(payload) });
    await fetchConfig(res.message || '配置已保存。');
    showWarnings(res.warnings);
  } catch (e) {
    setBanner('error', (e && e.message) ? e.message : '保存失败');
  } finally {
    btn.disabled = false;
  }
}
async function testOneBot() {
  const btn = document.getElementById('test-onebot-btn');
  const out = document.getElementById('onebot-result');
  const wsInput = document.getElementById('f-onebot-ws_url');
  const tokenInput = document.getElementById('s-ONEBOT_ACCESS_TOKEN');
  const wsUrl = wsInput ? wsInput.value.trim() : '';
  const token = tokenInput ? tokenInput.value.trim() : '';
  if (!wsUrl) {
    out.textContent = '请先填写 WebSocket 地址。';
    out.className = 'test-result err';
    return;
  }
  btn.disabled = true;
  out.textContent = '连接测试中…';
  out.className = 'test-result';
  try {
    const res = await api('/api/test-onebot', { method: 'POST', body: JSON.stringify({ ws_url: wsUrl, token: token }) });
    out.textContent = res.message;
    out.className = 'test-result ' + (res.connected ? 'ok' : 'err');
  } catch (e) {
    out.textContent = (e && e.message) ? e.message : '连接测试失败';
    out.className = 'test-result err';
  } finally {
    btn.disabled = false;
  }
}
document.getElementById('config-form').addEventListener('submit', e => e.preventDefault());
document.getElementById('reload-btn').addEventListener('click', async () => {
  const btn = document.getElementById('reload-btn');
  btn.disabled = true;
  try { await fetchConfig(); } catch (e) { setBanner('error', e.message); }
  finally { btn.disabled = false; }
});
document.getElementById('save-btn').addEventListener('click', saveConfig);
fetchConfig().catch(e => setBanner('error', (e && e.message) ? e.message : '读取配置失败'));
</script>
</body>
</html>
'''


# ---------- HTTP 服务 ----------
class ConfigHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_class, config_path: Path, token: str):
        super().__init__(server_address, handler_class)
        self.config_path = config_path
        self.token = token


class ConfigHandler(BaseHTTPRequestHandler):
    server: ConfigHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        provided = self.headers.get("X-Config-Token", "")
        return hmac.compare_digest(provided, self.server.token)

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ConfigError("请求长度不合法") from exc
        if length < 0 or length > 1024 * 1024:
            raise ConfigError("请求内容过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ConfigError("请求不是合法 JSON") from exc
        if not isinstance(data, dict):
            raise ConfigError("请求数据格式不正确")
        return data

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send_html(HTML_PAGE.replace("__TOKEN__", self.server.token))
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if path == "/api/config":
            if not self._authorized():
                self._send_json(403, {"ok": False, "error": "缺少或无效的配置页令牌"})
                return
            try:
                self._send_json(200, load_form(self.server.config_path))
            except Exception as exc:  # noqa: BLE001
                self._send_json(
                    500, {"ok": False, "error": redact(f"读取配置失败：{exc}")[:500]}
                )
            return
        self._send_json(404, {"ok": False, "error": "未找到"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if not self._authorized():
            self._send_json(403, {"ok": False, "error": "缺少或无效的配置页令牌"})
            return
        if path == "/api/config":
            try:
                payload = self._read_json()
                result = save_config(self.server.config_path, payload)
                self._send_json(200, result)
            except ConfigError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(
                    500, {"ok": False, "error": redact(f"保存失败：{exc}")[:500]}
                )
            return
        if path == "/api/test-onebot":
            try:
                payload = self._read_json()
                result = test_onebot(
                    self.server.config_path,
                    str(payload.get("ws_url", "")),
                    str(payload.get("token", "")),
                )
                self._send_json(200, result)
            except ConfigError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(
                    500, {"ok": False, "error": redact(f"连接测试失败：{exc}")[:500]}
                )
            return
        self._send_json(404, {"ok": False, "error": "未找到"})


def run_config_server(
    config_path: str | Path,
    *,
    port: int = 8765,
    open_browser: bool = True,
) -> int:
    target = Path(config_path).resolve()
    token = pysecrets.token_urlsafe(24)
    server = None
    actual_port = port
    last_error: Exception | None = None
    for candidate in range(port, port + 20):
        try:
            server = ConfigHTTPServer(
                ("127.0.0.1", candidate), ConfigHandler, target, token
            )
            actual_port = candidate
            break
        except OSError as exc:
            last_error = exc
            continue
    if server is None:
        print(
            f"无法绑定本地端口 {port}~{port + 19}：{last_error}", file=sys.stderr
        )
        return 1
    url = f"http://127.0.0.1:{actual_port}/"
    print(f"配置页已启动：{url}")
    print("仅监听本机 127.0.0.1；按 Ctrl+C 关闭。保存后请重启机器人。")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n配置页已关闭。")
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QQ 机器人本地网页快速配置")
    parser.add_argument(
        "--config",
        default=None,
        help="config.local.toml 路径（默认当前目录或程序目录下）",
    )
    parser.add_argument("--port", type=int, default=8765, help="监听端口（仅本机）")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args(argv)
    if args.config:
        config_path = Path(args.config).resolve()
    else:
        cwd_target = Path.cwd() / "config.local.toml"
        if cwd_target.is_file() or (Path.cwd() / "config.example.toml").is_file():
            config_path = cwd_target
        else:
            config_path = Path(__file__).resolve().parent.parent / "config.local.toml"
    try:
        return run_config_server(
            config_path, port=args.port, open_browser=not args.no_open
        )
    except OSError as exc:
        print(f"配置页启动失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
