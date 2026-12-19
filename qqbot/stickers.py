"""本地表情包库与语境匹配（STK-01 ~ STK-13、EMO-02）。

- 元数据保存在 <stickers.directory>/index.json。
- 只使用本地表情包库，不联网搜索或下载网络图片。
- 匹配是确定性的关键词/情绪匹配（基于当前消息与最近上下文）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import hashlib
import re

from .config import Config
from .secrets import Secrets
from .storage import read_json, write_json

# 情绪/场景词表：用于从聊天文本识别语境，并与表情包标签对应
EMOTION_LEXICON: dict[str, list[str]] = {
    "开心": ["开心", "高兴", "快乐", "哈哈", "嘻嘻", "太好了", "好耶", "笑死", "笑", "愉快", "兴奋"],
    "难过": ["难过", "伤心", "哭", "呜呜", "难受", "心碎", "失落", "emo", "悲伤"],
    "生气": ["生气", "愤怒", "气死", "恼火", "烦死", "火大", "可恶"],
    "无语": ["无语", "服了", "离谱", "绝了", "无奈", "呵呵", "真是服了"],
    "惊讶": ["惊讶", "震惊", "卧槽", "我靠", "天哪", "竟然", "居然", "惊了"],
    "疑惑": ["疑惑", "问号", "为什么", "啥意思", "不懂", "迷惑", "?", "？"],
    "感谢": ["谢谢", "感谢", "多谢", "辛苦了", "感谢感谢", "谢啦", "thank"],
    "打招呼": ["你好", "在吗", "早上好", "早安", "晚上好", "晚安", "哈喽", "hello", "hi", "嗨"],
    "加油": ["加油", "冲", "努力", "支持", "一定行", "奥利给", "棒"],
    "困": ["困", "睡觉", "晚安", "累了", "疲惫", "休息", "好累"],
    "害羞": ["害羞", "脸红", "羞", "不好意思", "哈哈害羞"],
    "得意": ["得意", "骄傲", "厉害吧", "佩服", "牛", "666", "优秀"],
    "委屈": ["委屈", "欺负", "冤枉", "可怜", "呜呜呜"],
    "尴尬": ["尴尬", "社死", "汗", "勉强", "无语了"],
    "再见": ["再见", "拜拜", "下线", "先走了", "回头见", "bye"],
    "期待": ["期待", "好想", "希望", "等不及", "盼着"],
    "安慰": ["没事的", "别难过了", "抱抱", "振作", "会好的", "安慰"],
    "赞同": ["赞同", "确实", "对的", "有道理", "同意", "是的"],
}

_IMAGE_SIGNATURES: list[tuple[bytes, str]] = [
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
]

_TAG_SPLIT_RE = re.compile(r"[,，、;；\s]+")

class StickerError(Exception):
    pass


@dataclass
class StickerEntry:
    name: str
    file: str
    tags: list[str] = field(default_factory=list)
    description: str = ""
    enabled: bool = True
    rejected: bool = False
    source: str = "local"
    added_at: str = ""
    used_count: int = 0

    def to_meta(self) -> dict:
        return {
            "file": self.file,
            "tags": self.tags,
            "description": self.description,
            "enabled": self.enabled,
            "rejected": self.rejected,
            "source": self.source,
            "added_at": self.added_at,
            "used_count": self.used_count,
        }


def detect_image_ext(data: bytes) -> str | None:
    for signature, ext in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            return ext
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def split_tags(text: str) -> list[str]:
    return [t.strip() for t in _TAG_SPLIT_RE.split(text or "") if t.strip()]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_rejection_message(message: str) -> bool:
    lowered = (message or "").lower()
    words = ("reject", "refuse", "blocked", "违规", "拒绝", "风险", "不安全", "unsupported", "审核")
    return any(word in lowered for word in words)


class StickerService:
    def __init__(self, config: Config, secrets: Secrets):
        self.config = config
        self.secrets = secrets
        self.cfg = config.stickers
        self.directory = Path(self.cfg.directory)
        self.index_path = self.directory / "index.json"
        self.settings_path = Path(config.bot.data_dir) / "sticker_settings.json"
        self.workspace_root = Path(config.host_tools.workspace_root)
        self._entries: dict[str, StickerEntry] = {}
        self._load()
        self._scan_unindexed()
        self.prune_missing()
        settings = read_json(self.settings_path, {}) or {}
        self._settings = settings if isinstance(settings, dict) else {}

    # ---------- 设置（主人可调，持久化） ----------
    def max_per_reply(self) -> int:
        value = self._settings.get("max_per_reply")
        return int(value) if isinstance(value, int) and value >= 1 else self.cfg.max_per_reply

    def cooldown_seconds(self) -> int:
        value = self._settings.get("cooldown_seconds")
        return int(value) if isinstance(value, int) and value >= 0 else self.cfg.cooldown_seconds

    def match_threshold(self) -> float:
        value = self._settings.get("match_threshold")
        if isinstance(value, (int, float)) and 0 <= float(value) <= 1:
            return float(value)
        return float(self.cfg.match_threshold)

    def set_setting(self, key: str, value: Any) -> None:
        if key == "max_per_reply":
            value = int(value)
            if value < 1:
                raise StickerError("max_per_reply 至少为 1")
        elif key == "cooldown_seconds":
            value = int(value)
            if value < 0:
                raise StickerError("cooldown_seconds 不能为负数")
        elif key == "match_threshold":
            value = float(value)
            if not 0 <= value <= 1:
                raise StickerError("match_threshold 必须在 0~1 之间")
        else:
            raise StickerError("未知的表情包配置项")
        self._settings[key] = value
        write_json(self.settings_path, self._settings)

    # ---------- 索引 ----------
    def _load(self) -> None:
        data = read_json(self.index_path, {}) or {}
        raw = data.get("stickers", {}) if isinstance(data, dict) else {}
        self._entries = {}
        if isinstance(raw, dict):
            for name, meta in raw.items():
                if not isinstance(meta, dict):
                    continue
                tags = meta.get("tags") if isinstance(meta.get("tags"), list) else []
                file = str(meta.get("file", name))
                self._entries[str(name)] = StickerEntry(
                    name=str(name),
                    file=file,
                    tags=[str(t) for t in tags if str(t).strip()],
                    description=str(meta.get("description", "")),
                    enabled=bool(meta.get("enabled", True)),
                    rejected=bool(meta.get("rejected", False)),
                    source=str(meta.get("source", "local")),
                    added_at=str(meta.get("added_at", "")),
                    used_count=int(meta.get("used_count", 0) or 0),
                )

    def _save(self) -> None:
        write_json(
            self.index_path,
            {"stickers": {name: entry.to_meta() for name, entry in self._entries.items()}},
        )

    def _scan_unindexed(self) -> None:
        if not self.directory.is_dir():
            return
        known_files = {entry.file for entry in self._entries.values()}
        changed = False
        for path in sorted(self.directory.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self.directory).as_posix()
            if rel == "index.json" or rel in known_files:
                continue
            ext = path.suffix.lower().lstrip(".")
            if not self._ext_allowed(ext):
                continue
            try:
                head = path.read_bytes()[:16]
            except OSError:
                continue
            detected = detect_image_ext(head)
            if not detected or not self._ext_allowed(detected):
                continue
            name = path.name
            base = name
            counter = 1
            while name in self._entries:
                name = f"{path.stem}_{counter}{path.suffix}"
                counter += 1
            tags = split_tags(path.stem.replace("_", " ").replace("-", " "))
            self._entries[name] = StickerEntry(
                name=name,
                file=rel,
                tags=tags,
                description="",
                source="local",
                added_at=_now_iso(),
            )
            changed = True
        if changed:
            self._save()

    # ---------- 基础查询/管理 ----------
    def _ext_allowed(self, ext: str) -> bool:
        def norm(value: str) -> str:
            value = value.lower().lstrip(".")
            return "jpg" if value in ("jpeg", "jpg") else value

        allowed = {norm(a) for a in self.cfg.allowed_formats}
        return norm(ext) in allowed

    def _path(self, entry: StickerEntry) -> Path:
        return self.directory / entry.file

    def has_file(self, entry: StickerEntry) -> bool:
        try:
            return self._path(entry).is_file()
        except OSError:
            return False

    def prune_missing(self) -> list[str]:
        """移除索引里图片文件已不存在的条目，返回被清理的名字。"""

        if not self.directory.is_dir():
            return []
        missing = [
            name
            for name, entry in self._entries.items()
            if not self.has_file(entry)
        ]
        for name in missing:
            self._entries.pop(name, None)
        if missing:
            self._save()
        return missing

    def _find(self, name: str) -> StickerEntry | None:
        key = name.strip().replace("\\", "/")
        if key in self._entries:
            return self._entries[key]
        base = Path(key).name
        for entry in self._entries.values():
            if entry.name == base or Path(entry.file).name == base:
                return entry
        return None

    def list_entries(self, *, include_missing: bool = False) -> list[StickerEntry]:
        entries = [self._entries[k] for k in sorted(self._entries)]
        if include_missing:
            return entries
        return [entry for entry in entries if self.has_file(entry)]

    def get_entry(self, name: str) -> StickerEntry | None:
        return self._find(name)

    def validate_image(self, data: bytes, filename_ext: str = "") -> tuple[bool, str, str]:
        if not data:
            return False, "", "图片内容为空"
        if len(data) > self.cfg.max_file_bytes:
            return False, "", f"图片超过大小上限（{self.cfg.max_file_bytes} 字节）"
        ext = detect_image_ext(data)
        if not ext:
            return False, "", "文件不是受支持的图片格式（PNG/JPG/GIF/WebP）"
        if not self._ext_allowed(ext):
            return False, "", "图片格式不在允许列表中"
        if filename_ext:
            lower = filename_ext.lower().lstrip(".")
            if lower == "jpeg":
                lower = "jpg"
            if lower in {"png", "jpg", "gif", "webp"} and lower != ext:
                return False, "", "文件扩展名与实际图片类型不一致"
        return True, ext, ""

    def _unique_name(self, digest: str, ext: str) -> str:
        name = f"{digest[:16]}.{ext}"
        counter = 1
        while name in self._entries:
            name = f"{digest[:16]}_{counter}.{ext}"
            counter += 1
        return name

    def find_by_digest(self, digest: str) -> StickerEntry | None:
        prefix = digest[:16]
        for entry in self._entries.values():
            if not (
                entry.name.startswith(prefix + ".")
                or entry.name.startswith(prefix + "_")
            ):
                continue
            if self.has_file(entry):
                return entry
        return None

    def add_bytes(
        self,
        data: bytes,
        tags: list[str],
        description: str = "",
        *,
        source: str = "local",
        filename_ext: str = "",
        dedupe: bool = False,
    ) -> StickerEntry:
        ok, ext, reason = self.validate_image(data, filename_ext)
        if not ok:
            raise StickerError(reason)
        digest = hashlib.sha256(data).hexdigest()
        safe_tags = [self.secrets.redact(t) for t in tags if t]
        safe_description = self.secrets.redact(description or "")
        if dedupe:
            existing = self.find_by_digest(digest)
            if existing is not None:
                changed = False
                for tag in safe_tags:
                    if tag not in existing.tags:
                        existing.tags.append(tag)
                        changed = True
                if safe_description and not existing.description:
                    existing.description = safe_description
                    changed = True
                if changed:
                    self._save()
                return existing
        name = self._unique_name(digest, ext)
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / name
        # 只写入表情包目录，绝不执行
        target.write_bytes(data)
        rel = target.relative_to(self.directory).as_posix()
        entry = StickerEntry(
            name=name,
            file=rel,
            tags=safe_tags,
            description=safe_description,
            source=source,
            added_at=_now_iso(),
        )
        self._entries[name] = entry
        self._save()
        return entry

    def add_local(self, src: str, tags: list[str], description: str = "") -> StickerEntry:
        path = Path(src)
        if not path.is_absolute():
            path = self.workspace_root / path
        path = path.resolve()
        root = self.workspace_root.resolve()
        if path != root and root not in path.parents:
            raise StickerError("只能从工作区读取要加入表情包库的图片")
        if not path.is_file():
            raise StickerError("找不到图片文件")
        if path.stat().st_size > self.cfg.max_file_bytes:
            raise StickerError("图片超过大小上限")
        data = path.read_bytes()
        return self.add_bytes(
            data,
            tags,
            description,
            source="local",
            filename_ext=path.suffix,
        )

    def delete(self, name: str) -> bool:
        entry = self._find(name)
        if not entry:
            return False
        path = self._path(entry)
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass
        self._entries.pop(entry.name, None)
        self._save()
        return True

    def update(
        self,
        name: str,
        tags: list[str] | None = None,
        description: str | None = None,
        enabled: bool | None = None,
    ) -> StickerEntry:
        entry = self._find(name)
        if not entry:
            raise StickerError("找不到该表情包")
        if tags is not None:
            entry.tags = [self.secrets.redact(t) for t in tags if t]
        if description is not None:
            entry.description = self.secrets.redact(description.strip())
        if enabled is not None:
            entry.enabled = enabled
        self._save()
        return entry

    def mark_rejected(self, name: str) -> None:
        entry = self._find(name)
        if entry:
            entry.rejected = True
            entry.enabled = False
            self._save()

    def mark_used(self, name: str) -> None:
        entry = self._find(name)
        if entry:
            entry.used_count += 1
            self._save()

    # ---------- 语境匹配 ----------
    @staticmethod
    def _has_unnegated(text_lower: str, word: str) -> bool:
        """词出现且前面紧邻没有否定词（不/没/别/未），避免“不开心”命中“开心”。"""

        if not word:
            return False
        start = 0
        while True:
            idx = text_lower.find(word, start)
            if idx < 0:
                return False
            prefix = text_lower[max(0, idx - 2) : idx]
            if not any(ch in prefix for ch in "不没别未"):
                return True
            start = idx + 1

    def detect_context_keywords(self, text: str) -> list[str]:
        lowered = (text or "").lower()
        found: list[str] = []
        for canonical, words in EMOTION_LEXICON.items():
            if any(self._has_unnegated(lowered, word.lower()) for word in words):
                found.append(canonical)
        return found

    def _tag_matches(self, tag: str, text_lower: str, keywords: list[str]) -> bool:
        tag = tag.strip().lower()
        if not tag:
            return False
        if self._has_unnegated(text_lower, tag):
            return True
        for canonical in keywords:
            if tag == canonical.lower() or tag in canonical.lower() or canonical.lower() in tag:
                return True
        return False

    def score(self, entry: StickerEntry, text: str) -> float:
        if not entry.enabled or entry.rejected:
            return 0.0
        text_lower = (text or "").lower()
        keywords = self.detect_context_keywords(text)
        for tag in entry.tags:
            if self._tag_matches(tag, text_lower, keywords):
                return 1.0
        return 0.0

    def match_local(
        self, text: str, *, exclude: str | None = None
    ) -> StickerEntry | None:
        threshold = self.match_threshold()
        candidates: list[tuple[float, int, str, StickerEntry]] = []
        for entry in self._entries.values():
            if entry.name == exclude:
                continue
            if not self.has_file(entry):
                continue
            score = self.score(entry, text)
            if score <= 0 or score < threshold:
                continue
            candidates.append((score, -entry.used_count, entry.name, entry))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))
        return candidates[0][3]

    def choose(
        self, text: str, *, recent_text: str = "", last_name: str | None = None
    ) -> StickerEntry | None:
        """根据当前消息与最近上下文从本地库选择表情包。"""

        context = f"{text}\n{recent_text}".strip()
        return self.match_local(context, exclude=last_name) or self.match_local(context)
