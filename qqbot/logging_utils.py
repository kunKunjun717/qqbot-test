"""日志与审计：所有输出统一脱敏（SEC-03 / SEC-05 / OWN-06）。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import json
import logging
import threading
from typing import Callable


class RedactingFormatter(logging.Formatter):
    def __init__(self, redactor: Callable[[str], str]):
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:  # noqa: D401
        return self._redactor(super().format(record))


def setup_logging(level: str, redactor: Callable[[str], str]) -> None:
    numeric = getattr(logging, level.upper(), logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter(redactor))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(numeric)
    # httpx 默认会在 INFO 级别打印完整请求 URL；降低噪音并避免任何泄漏
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)


class AuditLog:
    """本机 JSONL 审计记录，写入内容必须已脱敏。"""

    def __init__(self, path: Path, redactor: Callable[[str], str]):
        self.path = path
        self._redactor = redactor
        self._lock = threading.Lock()

    def write(self, event: str, actor: str = "", detail: dict | str | None = None) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "actor": str(actor),
            "detail": detail,
        }
        line = self._redactor(json.dumps(record, ensure_ascii=False, default=str))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except OSError:
            logging.getLogger(__name__).exception("写入审计记录失败")
