"""按会话隔离的短期上下文与长期摘要持久化（MEM-01 ~ MEM-06）。"""

from __future__ import annotations

from pathlib import Path

from .models import estimate_tokens
from .storage import read_json, scope_filename, write_json


class ConversationStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.context_dir = self.data_dir / "context"
        self.memory_dir = self.data_dir / "memory"

    def _context_path(self, scope: str) -> Path:
        return self.context_dir / f"{scope_filename(scope)}.json"

    def _summary_path(self, scope: str) -> Path:
        return self.memory_dir / f"{scope_filename(scope)}.json"

    # ---------- 短期上下文 ----------
    def get_messages(self, scope: str) -> list[dict]:
        data = read_json(self._context_path(scope), {}) or {}
        messages = data.get("messages", []) if isinstance(data, dict) else []
        result = []
        if isinstance(messages, list):
            for item in messages:
                if (
                    isinstance(item, dict)
                    and item.get("role") in ("user", "assistant", "system")
                    and isinstance(item.get("content"), str)
                ):
                    result.append(
                        {"role": item["role"], "content": item["content"]}
                    )
        return result

    def save_messages(self, scope: str, messages: list[dict]) -> None:
        write_json(
            self._context_path(scope),
            {"messages": messages, "updated_at": _now_iso()},
        )

    def append(self, scope: str, role: str, content: str) -> list[dict]:
        messages = self.get_messages(scope)
        messages.append({"role": role, "content": content})
        self.save_messages(scope, messages)
        return messages

    def clear(self, scope: str) -> None:
        for path in (self._context_path(scope), self._summary_path(scope)):
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def clear_all(self) -> None:
        for directory in (self.context_dir, self.memory_dir):
            if directory.is_dir():
                for path in directory.glob("*.json"):
                    try:
                        path.unlink()
                    except OSError:
                        pass

    # ---------- 长期摘要 ----------
    def get_summary(self, scope: str) -> str:
        data = read_json(self._summary_path(scope), {}) or {}
        if isinstance(data, dict):
            summary = data.get("summary", "")
            return summary if isinstance(summary, str) else ""
        return ""

    def set_summary(self, scope: str, summary: str) -> None:
        write_json(
            self._summary_path(scope),
            {"summary": summary, "updated_at": _now_iso()},
        )


def trim_messages(
    messages: list[dict], *, max_turns: int, max_tokens: int
) -> list[dict]:
    """保留最近 max_turns 轮（一轮=用户+助手）且在 max_tokens 预算内。"""

    max_messages = max(2, max_turns * 2)
    trimmed = messages[-max_messages:]
    # 尽量从用户消息开始，避免历史以助手消息开头造成角色错乱
    while trimmed and trimmed[0].get("role") != "user" and len(trimmed) > 1:
        trimmed = trimmed[1:]
    total = 0
    budgeted: list[dict] = []
    for message in reversed(trimmed):
        cost = estimate_tokens(str(message.get("content", ""))) + 4
        if budgeted and total + cost > max_tokens:
            break
        total += cost
        budgeted.append(message)
    budgeted.reverse()
    return budgeted


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()
