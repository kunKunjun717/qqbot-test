"""OneBot 事件解析：把上报的 message 事件整理为统一结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import re

_CQ_RE = re.compile(r"\[CQ:([a-zA-Z_]+)((?:,[^,\]]*=.*?)*)\]")


def _unescape_cq(text: str) -> str:
    return (
        text.replace("&#91;", "[")
        .replace("&#93;", "]")
        .replace("&#44;", ",")
        .replace("&amp;", "&")
    )


def _parse_cq_string(message: str) -> list[dict]:
    segments: list[dict] = []
    pos = 0
    for match in _CQ_RE.finditer(message):
        if match.start() > pos:
            segments.append(
                {"type": "text", "data": {"text": _unescape_cq(message[pos:match.start()])}}
            )
        seg_type = match.group(1)
        data: dict[str, str] = {}
        raw_params = match.group(2) or ""
        for item in raw_params.split(","):
            if not item:
                continue
            if "=" in item:
                key, value = item.split("=", 1)
                data[key] = _unescape_cq(value)
        segments.append({"type": seg_type, "data": data})
        pos = match.end()
    if pos < len(message):
        segments.append({"type": "text", "data": {"text": _unescape_cq(message[pos:])}})
    return segments


def normalize_segments(message: Any) -> list[dict]:
    if isinstance(message, str):
        return _parse_cq_string(message)
    if isinstance(message, list):
        result: list[dict] = []
        for seg in message:
            if isinstance(seg, dict):
                result.append(
                    {
                        "type": str(seg.get("type", "")),
                        "data": seg.get("data") if isinstance(seg.get("data"), dict) else {},
                    }
                )
        return result
    return []


@dataclass
class IncomingMessage:
    message_type: str  # "group" | "private"
    user_id: int
    self_id: int
    group_id: int | None
    message_id: int | None
    text: str
    segments: list[dict] = field(default_factory=list)
    at_targets: list[str] = field(default_factory=list)
    images: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    sender_nickname: str = ""

    @property
    def is_group(self) -> bool:
        return self.message_type == "group"

    @property
    def scope(self) -> str:
        if self.is_group:
            return f"group:{self.group_id}"
        return f"private:{self.user_id}"

    def at_all(self) -> bool:
        return "all" in self.at_targets


def parse_event(event: Any, fallback_self_id: int = 0) -> IncomingMessage | None:
    if not isinstance(event, dict):
        return None
    if event.get("post_type") != "message":
        return None
    message_type = event.get("message_type")
    if message_type not in ("group", "private"):
        return None
    try:
        user_id = int(event.get("user_id"))
        self_id = int(event.get("self_id") or fallback_self_id or 0)
    except (TypeError, ValueError):
        return None
    group_id: int | None = None
    if message_type == "group":
        try:
            group_id = int(event.get("group_id"))
        except (TypeError, ValueError):
            return None
    raw_message = event.get("message")
    if raw_message is None:
        raw_message = event.get("raw_message", "")
    segments = normalize_segments(raw_message)
    texts: list[str] = []
    at_targets: list[str] = []
    images: list[dict] = []
    for seg in segments:
        seg_type = seg.get("type")
        data = seg.get("data", {})
        if seg_type == "text":
            texts.append(str(data.get("text", "")))
        elif seg_type == "at":
            qq = data.get("qq")
            if qq is not None:
                at_targets.append(str(qq))
        elif seg_type == "image":
            images.append(dict(data))
    text = "".join(texts)
    message_id = event.get("message_id")
    try:
        message_id = int(message_id) if message_id is not None else None
    except (TypeError, ValueError):
        message_id = None
    sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
    return IncomingMessage(
        message_type=message_type,
        user_id=user_id,
        self_id=self_id,
        group_id=group_id,
        message_id=message_id,
        text=text,
        segments=segments,
        at_targets=at_targets,
        images=images,
        raw=event,
        sender_nickname=str(sender.get("card") or sender.get("nickname") or ""),
    )
