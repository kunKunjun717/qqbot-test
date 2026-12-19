"""本机密钥加载与统一脱敏（SEC-01 ~ SEC-09）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import re

# 需要读取的密钥变量（与 secrets.local.env.example 一致）
KEY_NAMES = (
    "DEEPSEEK_API_KEY",
    "QWEN_API_KEY",
    "ONEBOT_ACCESS_TOKEN",
    "WEB_SEARCH_API_KEY",
)

_SECRET_PATTERNS = [
    # 常见 API key / token 形态
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)(api[_-]?key|access[_-]?token|secret|password)\s*[:=]\s*\S+"),
    re.compile(r"(?i)(authorization)\s*[:=]\s*\S+"),
]
_MASK = "[已脱敏]"

# 高置信度密钥形态（用于拒绝通过 QQ 写入/转发疑似密钥，避免误伤普通代码文本）
_STRONG_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._\-]{12,}"),
]


@dataclass
class Secrets:
    values: dict[str, str]

    @classmethod
    def load(cls, env_file: Path, environ: dict[str, str] | None = None) -> "Secrets":
        """从 env 文件读取密钥；环境变量中已存在的同名值优先。"""

        env = os.environ if environ is None else environ
        values: dict[str, str] = {}
        if env_file.is_file():
            try:
                text = env_file.read_text(encoding="utf-8")
            except OSError:
                text = ""
            for line in text.splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key in KEY_NAMES:
                    values[key] = value
        for key in KEY_NAMES:
            env_value = env.get(key)
            if env_value:
                values[key] = env_value
        return cls(values)

    def get(self, name: str) -> str:
        return self.values.get(name, "")

    def configured(self, name: str) -> bool:
        return bool(self.values.get(name))

    def redact(self, text: str) -> str:
        return redact(text, self.values.values())

    def contains_secret(self, text: str) -> bool:
        """文本中是否出现已配置的密钥值或明显的密钥形态。"""

        if not text:
            return False
        for value in self.values.values():
            if value and len(value) >= 4 and value in text:
                return True
        return any(pattern.search(text) for pattern in _STRONG_SECRET_PATTERNS)


def redact(text: str, secret_values=()) -> str:
    """按已配置密钥值与常见密钥格式脱敏，用于日志、QQ 输出、工具输出。"""

    if not isinstance(text, str):
        text = str(text)
    result = text
    for value in sorted({v for v in secret_values if v}, key=len, reverse=True):
        # 太短的值替换会破坏正常文本；真实 key 远长于该阈值
        if len(value) >= 4:
            result = result.replace(value, _MASK)
    for pattern in _SECRET_PATTERNS:
        result = pattern.sub(_MASK, result)
    return result


class Redactor:
    """绑定 Secrets 的脱敏器，可注入到日志、工具与事件处理。"""

    def __init__(self, secrets: Secrets):
        self._secrets = secrets

    def __call__(self, text: str) -> str:
        return self._secrets.redact(text)
