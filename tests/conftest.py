from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qqbot.bot import QqBot  # noqa: E402
from qqbot.config import load_config  # noqa: E402
from qqbot.secrets import Secrets  # noqa: E402

SELF_QQ = 999
OWNER = 10001
FRIEND = 10002
MEMBER = 10003
GROUP = 20001
OTHER_GROUP = 20002

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/p9sAAAAASUVORK5CYII="
)


def _toml(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(value, ensure_ascii=False)


def write_config(tmp_path: Path, **opts: Any) -> Path:
    workspace = tmp_path.as_posix()
    text = f"""schema_version = 1

[secrets]
env_file = "secrets.local.env"

[bot]
qq = {opts.get("bot_qq", SELF_QQ)}
owner_qqs = {_toml(opts.get("owner_qqs", [OWNER]))}
paused = {_toml(opts.get("paused", False))}
data_dir = "data"

[onebot]
ws_url = "ws://127.0.0.1:3001"
reconnect_seconds = 1
request_timeout_seconds = 5

[access]
group_whitelist = {_toml(opts.get("group_whitelist", [GROUP]))}
friend_whitelist = {_toml(opts.get("friend_whitelist", [FRIEND]))}
wake_words = {_toml(opts.get("wake_words", []))}

[style]
card_path = ""

[model]
primary = "deepseek"
fallback = "qwen"
max_retries = {opts.get("max_retries", 1)}
request_timeout_seconds = 5

[model.deepseek]
base_url = "https://api.deepseek.test"
chat_model = "deepseek-chat"

[model.qwen]
base_url = "https://api.qwen.test/v1"
chat_model = "qwen-plus"
vision_model = "qwen-vl-plus"

[memory]
short_term_max_turns = {opts.get("max_turns", 20)}
short_term_max_tokens = {opts.get("max_tokens", 8000)}
long_term_summary_enabled = {_toml(opts.get("memory_enabled", False))}

[token_quota]
default_session_daily_limit = {opts.get("session_limit", 500000)}
global_daily_limit = {opts.get("global_limit", 1000000)}
reset_timezone = "Asia/Shanghai"

[stickers]
directory = "data/stickers"
max_per_reply = {opts.get("max_per_reply", 1)}
cooldown_seconds = {opts.get("cooldown", 60)}
match_threshold = 0.75
allowed_formats = ["png", "jpg", "jpeg", "gif", "webp"]
max_file_bytes = 5242880

[web]
enabled = {_toml(opts.get("web_enabled", False))}
timeout_seconds = 5

[host_tools]
workspace_root = "{workspace}"
confirmation_timeout_seconds = {opts.get("confirm_timeout", 120)}

[logging]
level = "warning"
audit_file = "data/audit.jsonl"

[startup]
auto_start = false
"""
    path = tmp_path / "config.local.toml"
    path.write_text(text, encoding="utf-8")
    secrets_lines = []
    for key, value in (opts.get("secret_values") or {}).items():
        secrets_lines.append(f"{key}={value}")
    (tmp_path / "secrets.local.env").write_text(
        "\n".join(secrets_lines) + "\n", encoding="utf-8"
    )
    return path


class FakeClock:
    def __init__(self, value: float = 1_000_000.0):
        self.value = value

    def __call__(self) -> float:
        return self.value


class FakeOneBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.connected = True
        self.member_ok = True
        self.fail_image_message: str | None = None
        self.send_error: str | None = None

    def _record(self, scope_type: str, target: int, segments: list[dict]) -> None:
        if any(seg.get("type") == "image" for seg in segments):
            if self.fail_image_message:
                raise RuntimeError(self.fail_image_message)
        if self.send_error:
            raise RuntimeError(self.send_error)
        self.sent.append({"type": scope_type, "target": target, "segments": segments})

    async def send_private_msg(self, user_id: int, segments: list[dict]) -> Any:
        self._record("private", user_id, segments)
        return {"message_id": len(self.sent)}

    async def send_group_msg(self, group_id: int, segments: list[dict]) -> Any:
        self._record("group", group_id, segments)
        return {"message_id": len(self.sent)}

    async def get_group_member_info(self, group_id: int, user_id: int) -> Any:
        if not self.member_ok:
            raise RuntimeError("member not found")
        return {"group_id": group_id, "user_id": user_id, "nickname": "member"}

    def texts_to(self, target: int | None = None, scope_type: str | None = None) -> list[str]:
        result = []
        for item in self.sent:
            if target is not None and item["target"] != target:
                continue
            if scope_type is not None and item["type"] != scope_type:
                continue
            for seg in item["segments"]:
                if seg.get("type") == "text":
                    result.append(seg.get("data", {}).get("text", ""))
        return result

    def all_text(self) -> str:
        return "\n".join(self.texts_to())


class FakeModels:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.reply: Any = "收到啦。"
        self.error: Exception | None = None
        self.vision_reply = "标签：开心,笑\n一张开心的表情包"
        self.vision_error: Exception | None = None
        self.vision_calls: list[dict] = []
        self._counter = 0

    async def chat(
        self,
        scope: str,
        messages: list[dict],
        *,
        kind: str = "chat",
        max_tokens: int = 1024,
        temperature: float = 0.8,
    ) -> str:
        self.calls.append(
            {
                "scope": scope,
                "messages": messages,
                "kind": kind,
                "max_tokens": max_tokens,
            }
        )
        if self.error is not None:
            raise self.error
        if callable(self.reply):
            return self.reply(scope, messages, kind)
        self._counter += 1
        if kind == "chat" and self.reply == "收到啦。":
            return f"收到啦。{self._counter}"
        return self.reply

    async def vision(
        self,
        scope: str,
        prompt: str,
        image_url: str,
        *,
        kind: str = "vision",
        max_tokens: int = 512,
    ) -> str:
        self.vision_calls.append(
            {"scope": scope, "prompt": prompt, "image_url": image_url, "kind": kind}
        )
        if self.vision_error is not None:
            raise self.vision_error
        return self.vision_reply


def make_bot(
    tmp_path: Path,
    *,
    opts: dict[str, Any] | None = None,
    transport=None,
    clock: FakeClock | None = None,
    models: FakeModels | None = None,
    now_fn=None,
):
    config = load_config(write_config(tmp_path, **(opts or {})))
    secrets = Secrets.load(config.secrets_env_file, environ={})
    onebot = FakeOneBot()
    bot = QqBot.create(
        config,
        secrets,
        onebot,
        transport=transport,
        clock=clock or FakeClock(),
        now_fn=now_fn,
    )
    fake_models = models or FakeModels()
    bot.models = fake_models
    return bot, onebot, fake_models, config, secrets


async def send_event(bot: QqBot, event: dict) -> None:
    await bot.handle_event(event)


def private_event(
    user_id: int,
    text: str = "",
    *,
    images: list[dict] | None = None,
    message_id: int = 1,
    self_id: int = SELF_QQ,
) -> dict:
    message: list[dict] = []
    if text:
        message.append({"type": "text", "data": {"text": text}})
    for img in images or []:
        message.append({"type": "image", "data": img})
    if not message:
        message.append({"type": "text", "data": {"text": ""}})
    return {
        "post_type": "message",
        "message_type": "private",
        "self_id": self_id,
        "user_id": user_id,
        "message_id": message_id,
        "message": message,
        "sender": {"nickname": "u"},
    }


def group_event(
    user_id: int,
    text: str = "",
    *,
    at_self: bool = False,
    at: list[int] | None = None,
    group_id: int = GROUP,
    images: list[dict] | None = None,
    message_id: int = 1,
    self_id: int = SELF_QQ,
) -> dict:
    message: list[dict] = []
    if at_self:
        message.append({"type": "at", "data": {"qq": str(self_id)}})
    for target in at or []:
        message.append({"type": "at", "data": {"qq": str(target)}})
    if text:
        message.append({"type": "text", "data": {"text": text}})
    for img in images or []:
        message.append({"type": "image", "data": img})
    return {
        "post_type": "message",
        "message_type": "group",
        "self_id": self_id,
        "user_id": user_id,
        "group_id": group_id,
        "message_id": message_id,
        "message": message,
        "sender": {"nickname": "u"},
    }
