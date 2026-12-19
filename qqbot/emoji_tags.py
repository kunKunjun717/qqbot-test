"""收到的表情标签记录（EMO-01 ~ EMO-04）。

从 OneBot 消息段读取 QQ 自带的表情标签（例如“动画表情[惊讶]”），
按 JSONL 追加保存到本机文件；不调用模型、不计 token。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
import json
import re
import threading

from .event import IncomingMessage

EMOJI_SEGMENT_TYPES = frozenset({"face", "mface", "bface", "sface"})
UNKNOWN_LABEL = "未知"
_LABEL_KEYS = ("summary", "desc", "text", "alt")
_ID_KEYS = ("emoji_id", "id", "file", "url")
_BRACKET_RE = re.compile(r"[\[【]([^\]】]+)[\]】]")
_TAG_SEP_RE = re.compile(r"[\s,，、;；/]+")
_RECORD_KEYS = (
    "segment_type",
    "emoji_id",
    "package_id",
    "label",
    "url",
)


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def is_sticker_image(segment_type: str, data: dict) -> bool:
    """OneBot 图片段是否为表情（sub_type=1 或带 summary 标签）。"""

    if segment_type != "image":
        return False
    sub_type = data.get("sub_type")
    try:
        if sub_type is not None and int(sub_type) == 1:
            return True
    except (TypeError, ValueError):
        pass
    return bool(_text(data.get("summary")))


def extract_emoji_tags(segments: Iterable[Any]) -> list[dict[str, str]]:
    """返回消息中的表情记录；普通图片和普通文本段会被忽略。"""

    records: list[dict[str, str]] = []
    for segment in segments or ():
        if not isinstance(segment, dict):
            continue
        seg_type = _text(segment.get("type"))
        raw_data = segment.get("data")
        data = raw_data if isinstance(raw_data, dict) else {}
        if seg_type not in EMOJI_SEGMENT_TYPES and not is_sticker_image(seg_type, data):
            continue
        label = ""
        for key in _LABEL_KEYS:
            label = _text(data.get(key))
            if label:
                break
        emoji_id = ""
        for key in _ID_KEYS:
            emoji_id = _text(data.get(key))
            if emoji_id:
                break
        package_id = _text(data.get("emoji_package_id") or data.get("package_id"))
        url = _text(data.get("url"))
        file_value = _text(data.get("file"))
        if not url and file_value.startswith(("http://", "https://")):
            url = file_value
        records.append(
            {
                "segment_type": seg_type,
                "emoji_id": emoji_id,
                "package_id": package_id,
                "label": label or UNKNOWN_LABEL,
                "url": url,
            }
        )
    return records


def tags_from_label(label: str) -> list[str]:
    """把“动画表情[惊讶]”转成可直接用于匹配的标签（如 惊讶、动画表情）。"""

    text = _text(label)
    if not text or text == UNKNOWN_LABEL:
        return []
    tags: list[str] = []
    for match in _BRACKET_RE.finditer(text):
        for item in _TAG_SEP_RE.split(match.group(1)):
            item = item.strip()
            if item and item not in tags:
                tags.append(item)
    outside = _BRACKET_RE.sub(" ", text)
    for item in _TAG_SEP_RE.split(outside):
        item = item.strip()
        if item and item not in tags:
            tags.append(item)
    return tags[:8]


class EmojiTagRecorder:
    """把表情标签按 JSONL 追加写入本机文件（EMO-02）。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(self, message: IncomingMessage, records: list[dict[str, str]]) -> int:
        if not records:
            return 0
        timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        lines: list[str] = []
        for record in records:
            entry = {
                "time": timestamp,
                "sender_id": message.user_id,
                "scope": message.scope,
                "message_id": message.message_id,
            }
            for key in _RECORD_KEYS:
                if key in record and key != "url":
                    entry[key] = record[key]
            lines.append(json.dumps(entry, ensure_ascii=False))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        return len(lines)
