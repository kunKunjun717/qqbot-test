"""本机配置加载与校验（config.local.toml）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import tomllib


class ConfigError(Exception):
    """配置缺失或不合法。"""


@dataclass
class BotConfig:
    qq: int = 0
    owner_qqs: set[int] = field(default_factory=set)
    paused: bool = False
    data_dir: Path = Path("data")


@dataclass
class OneBotConfig:
    ws_url: str = "ws://127.0.0.1:3001"
    reconnect_seconds: float = 5.0
    request_timeout_seconds: float = 15.0


@dataclass
class AccessConfig:
    group_whitelist: set[int] = field(default_factory=set)
    friend_whitelist: set[int] = field(default_factory=set)
    wake_words: list[str] = field(default_factory=list)


@dataclass
class ProviderConfig:
    base_url: str = ""
    chat_model: str = ""
    vision_model: str | None = None


@dataclass
class ModelConfig:
    primary: str = "deepseek"
    fallback: str = "qwen"
    max_retries: int = 2
    request_timeout_seconds: float = 60.0
    deepseek: ProviderConfig = field(default_factory=ProviderConfig)
    qwen: ProviderConfig = field(default_factory=ProviderConfig)


@dataclass
class MemoryConfig:
    short_term_max_turns: int = 20
    short_term_max_tokens: int = 8000
    long_term_summary_enabled: bool = False


@dataclass
class TokenQuotaConfig:
    default_session_daily_limit: int = 500_000
    global_daily_limit: int = 0
    reset_timezone: str = "Asia/Shanghai"


@dataclass
class StickerConfig:
    directory: Path = Path("data/stickers")
    max_per_reply: int = 1
    cooldown_seconds: int = 60
    match_threshold: float = 0.75
    allowed_formats: list[str] = field(
        default_factory=lambda: ["png", "jpg", "jpeg", "gif", "webp"]
    )
    max_file_bytes: int = 5_242_880


@dataclass
class WebConfig:
    enabled: bool = False
    timeout_seconds: float = 15.0


@dataclass
class HostToolsConfig:
    workspace_root: Path = Path(".")
    confirmation_timeout_seconds: float = 120.0


@dataclass
class LoggingConfig:
    level: str = "info"
    audit_file: Path = Path("data/audit.jsonl")


@dataclass
class StartupConfig:
    auto_start: bool = False


@dataclass
class Config:
    source_path: Path
    workspace_root: Path
    secrets_env_file: Path
    bot: BotConfig
    onebot: OneBotConfig
    access: AccessConfig
    style_card_path: Path | None
    model: ModelConfig
    memory: MemoryConfig
    quota: TokenQuotaConfig
    stickers: StickerConfig
    web: WebConfig
    host_tools: HostToolsConfig
    logging: LoggingConfig
    startup: StartupConfig


def _int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} 必须是整数")
    return value


def _nonneg_int(value: Any, name: str) -> int:
    result = _int(value, name)
    if result < 0:
        raise ConfigError(f"{name} 不能为负数")
    return result


def _int_list(value: Any, name: str) -> set[int]:
    if value is None:
        return set()
    if not isinstance(value, list):
        raise ConfigError(f"{name} 必须是数组")
    return {_int(item, name) for item in value}


def _section(raw: dict, name: str) -> dict:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] 必须是表")
    return value


def load_config(path: str | Path) -> Config:
    """读取 TOML 配置；相对路径一律相对工作区根目录解析。"""

    source = Path(path).resolve()
    if not source.is_file():
        raise ConfigError(
            f"找不到配置文件：{source}\n请复制 config.example.toml 为 config.local.toml 后填写。"
        )
    try:
        raw = tomllib.loads(source.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:  # pragma: no cover - 依赖 tomllib 行为
        raise ConfigError(f"配置文件不是合法 TOML：{exc}") from exc

    schema = raw.get("schema_version", 1)
    if schema != 1:
        raise ConfigError(f"不支持的 schema_version：{schema}")

    base = source.parent
    host_raw = _section(raw, "host_tools")
    workspace_raw = host_raw.get("workspace_root", str(base))
    workspace = Path(workspace_raw)
    if not workspace.is_absolute():
        workspace = (base / workspace).resolve()
    else:
        workspace = workspace.resolve()

    def resolve(value: str | None, default: str | None = None) -> Path | None:
        text = value if value else default
        if text is None:
            return None
        p = Path(text)
        return p if p.is_absolute() else (workspace / p).resolve()

    bot_raw = _section(raw, "bot")
    bot = BotConfig(
        qq=_nonneg_int(bot_raw.get("qq", 0), "bot.qq"),
        owner_qqs=_int_list(bot_raw.get("owner_qqs", []), "bot.owner_qqs"),
        paused=bool(bot_raw.get("paused", False)),
        data_dir=resolve(bot_raw.get("data_dir", "data")) or (workspace / "data"),
    )

    onebot_raw = _section(raw, "onebot")
    access_raw = _section(raw, "access")

    model_raw = _section(raw, "model")

    def provider(name: str) -> ProviderConfig:
        p = _section(model_raw, name)
        vision = p.get("vision_model")
        return ProviderConfig(
            base_url=str(p.get("base_url", "")).rstrip("/"),
            chat_model=str(p.get("chat_model", "")),
            vision_model=str(vision) if vision else None,
        )

    deepseek = provider("deepseek")
    qwen = provider("qwen")

    memory_raw = _section(raw, "memory")
    quota_raw = _section(raw, "token_quota")
    stickers_raw = _section(raw, "stickers")
    web_raw = _section(raw, "web")
    logging_raw = _section(raw, "logging")
    startup_raw = _section(raw, "startup")
    style_raw = _section(raw, "style")

    default_session_limit = _nonneg_int(
        quota_raw.get("default_session_daily_limit", 500_000),
        "token_quota.default_session_daily_limit",
    )
    global_limit = _nonneg_int(
        quota_raw.get("global_daily_limit", 0), "token_quota.global_daily_limit"
    )

    max_per_reply = _nonneg_int(
        stickers_raw.get("max_per_reply", 1), "stickers.max_per_reply"
    )
    if max_per_reply < 1:
        raise ConfigError("stickers.max_per_reply 至少为 1")
    max_bytes = _nonneg_int(
        stickers_raw.get("max_file_bytes", 5_242_880), "stickers.max_file_bytes"
    )
    if max_bytes <= 0:
        raise ConfigError("stickers.max_file_bytes 必须大于 0")

    max_turns = _nonneg_int(
        memory_raw.get("short_term_max_turns", 20), "memory.short_term_max_turns"
    )
    max_tokens = _nonneg_int(
        memory_raw.get("short_term_max_tokens", 8000), "memory.short_term_max_tokens"
    )
    if max_turns < 1:
        raise ConfigError("memory.short_term_max_turns 至少为 1")
    if max_tokens < 1:
        raise ConfigError("memory.short_term_max_tokens 至少为 1")

    confirmation_timeout = host_raw.get("confirmation_timeout_seconds", 120)
    if not isinstance(confirmation_timeout, (int, float)) or confirmation_timeout <= 0:
        raise ConfigError("host_tools.confirmation_timeout_seconds 必须大于 0")

    threshold = stickers_raw.get("match_threshold", 0.75)
    if not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
        raise ConfigError("stickers.match_threshold 必须在 0~1 之间")

    web_timeout = web_raw.get("timeout_seconds", 15)
    if (
        isinstance(web_timeout, bool)
        or not isinstance(web_timeout, (int, float))
        or web_timeout <= 0
    ):
        raise ConfigError("web.timeout_seconds 必须大于 0")

    card_path = resolve(style_raw.get("card_path") or None)

    formats = stickers_raw.get(
        "allowed_formats", ["png", "jpg", "jpeg", "gif", "webp"]
    )
    if not isinstance(formats, list) or not all(isinstance(x, str) for x in formats):
        raise ConfigError("stickers.allowed_formats 必须是字符串数组")

    config = Config(
        source_path=source,
        workspace_root=workspace,
        secrets_env_file=resolve(
            _section(raw, "secrets").get("env_file", "secrets.local.env")
        )
        or (workspace / "secrets.local.env"),
        bot=bot,
        onebot=OneBotConfig(
            ws_url=str(onebot_raw.get("ws_url", "ws://127.0.0.1:3001")),
            reconnect_seconds=float(onebot_raw.get("reconnect_seconds", 5)),
            request_timeout_seconds=float(
                onebot_raw.get("request_timeout_seconds", 15)
            ),
        ),
        access=AccessConfig(
            group_whitelist=_int_list(
                access_raw.get("group_whitelist", []), "access.group_whitelist"
            ),
            friend_whitelist=_int_list(
                access_raw.get("friend_whitelist", []), "access.friend_whitelist"
            ),
            wake_words=[
                str(w)
                for w in access_raw.get("wake_words", [])
                if isinstance(w, str) and w.strip()
            ],
        ),
        style_card_path=card_path,
        model=ModelConfig(
            primary=str(model_raw.get("primary", "deepseek")),
            fallback=str(model_raw.get("fallback", "qwen")),
            max_retries=_nonneg_int(
                model_raw.get("max_retries", 2), "model.max_retries"
            ),
            request_timeout_seconds=float(
                model_raw.get("request_timeout_seconds", 60)
            ),
            deepseek=deepseek,
            qwen=qwen,
        ),
        memory=MemoryConfig(
            short_term_max_turns=max_turns,
            short_term_max_tokens=max_tokens,
            long_term_summary_enabled=bool(
                memory_raw.get("long_term_summary_enabled", False)
            ),
        ),
        quota=TokenQuotaConfig(
            default_session_daily_limit=default_session_limit,
            global_daily_limit=global_limit,
            reset_timezone=str(quota_raw.get("reset_timezone", "Asia/Shanghai")),
        ),
        stickers=StickerConfig(
            directory=resolve(stickers_raw.get("directory", "data/stickers"))
            or (workspace / "data/stickers"),
            max_per_reply=max_per_reply,
            cooldown_seconds=_nonneg_int(
                stickers_raw.get("cooldown_seconds", 60), "stickers.cooldown_seconds"
            ),
            match_threshold=float(threshold),
            allowed_formats=[f.lower() for f in formats],
            max_file_bytes=max_bytes,
        ),
        web=WebConfig(
            enabled=bool(web_raw.get("enabled", False)),
            timeout_seconds=float(web_timeout),
        ),
        host_tools=HostToolsConfig(
            workspace_root=workspace,
            confirmation_timeout_seconds=float(confirmation_timeout),
        ),
        logging=LoggingConfig(
            level=str(logging_raw.get("level", "info")).lower(),
            audit_file=resolve(logging_raw.get("audit_file", "data/audit.jsonl"))
            or (workspace / "data/audit.jsonl"),
        ),
        startup=StartupConfig(
            auto_start=bool(startup_raw.get("auto_start", False))
        ),
    )

    validate_config(config)
    return config


def validate_config(config: Config) -> None:
    if config.model.primary not in {"deepseek", "qwen"}:
        raise ConfigError("model.primary 只能是 deepseek 或 qwen")
    if config.model.fallback and config.model.fallback not in {"deepseek", "qwen"}:
        raise ConfigError("model.fallback 只能是 deepseek 或 qwen（或留空）")
    if config.model.max_retries < 0:
        raise ConfigError("model.max_retries 不能为负数")
    if config.model.request_timeout_seconds <= 0:
        raise ConfigError("model.request_timeout_seconds 必须大于 0")
    if not config.onebot.ws_url.startswith(("ws://", "wss://")):
        raise ConfigError("onebot.ws_url 必须是 ws:// 或 wss:// 地址")
    if config.onebot.reconnect_seconds <= 0:
        raise ConfigError("onebot.reconnect_seconds 必须大于 0")
    if config.onebot.request_timeout_seconds <= 0:
        raise ConfigError("onebot.request_timeout_seconds 必须大于 0")
    if config.quota.reset_timezone:
        try:
            from zoneinfo import ZoneInfo

            ZoneInfo(config.quota.reset_timezone)
        except Exception as exc:
            raise ConfigError(
                f"token_quota.reset_timezone 不是有效时区：{config.quota.reset_timezone}"
            ) from exc
    if config.style_card_path is not None and not config.style_card_path.is_absolute():
        raise ConfigError("style.card_path 解析失败")
    if config.bot.qq < 0:
        raise ConfigError("bot.qq 不合法")
    for provider_name in ("deepseek", "qwen"):
        provider = getattr(config.model, provider_name)
        if not provider.base_url:
            raise ConfigError(f"model.{provider_name}.base_url 不能为空")
        if not provider.chat_model:
            raise ConfigError(f"model.{provider_name}.chat_model 不能为空")
    if not config.host_tools.workspace_root.exists() or not config.host_tools.workspace_root.is_dir():
        raise ConfigError(
            f"host_tools.workspace_root 不是已存在的目录：{config.host_tools.workspace_root}"
        )
