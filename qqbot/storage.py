"""原子 JSON 文件读写工具，供配额、上下文、表情包元数据等使用。"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import json
import os
import tempfile
import time


def read_json(path: Path, default: Any = None) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    except OSError:
        return default
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return default


def write_json(path: Path, data: Any) -> None:
    """原子写入：先写临时文件再替换，避免进程中断留下半截 JSON。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        # Windows 上目标文件短暂被其他进程/杀毒软件占用时 os.replace 可能报拒绝访问；
        # 有限重试，仍失败再向上抛出。
        for attempt in range(6):
            try:
                os.replace(tmp_name, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.05)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass


def scope_filename(scope: str) -> str:
    """把 "group:123" 之类的会话键转成安全文件名。"""

    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in scope)
    return safe or "session"
