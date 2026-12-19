"""每日 token 配额（计划模式）：按会话 + 全局，原子预留与实际结算。

对应 needs.md 4.8 节（TOK-01 ~ TOK-13）。
- 计费来源：模型返回的 usage；缺失时由调用方保守估算后传入实际值。
- 调用前 reserve() 预留，调用后 settle() 按实际用量结算。
- 所有读写都在同一 asyncio.Lock 内，保证并发下不超额。
- 按配置时区自然日 00:00 重置当日用量；额度上限单独持久化，不随重置清空。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Callable
import asyncio

from .storage import read_json, write_json


class QuotaError(Exception):
    """配额相关错误的基类（不调用模型）。"""


class GlobalQuotaNotConfigured(QuotaError):
    """全局每日上限未配置（<=0），禁止任何模型调用。"""


class QuotaExceeded(QuotaError):
    """本次调用预计会超出会话或全局额度。"""

    def __init__(self, scope_kind: str, message: str):
        super().__init__(message)
        self.scope_kind = scope_kind  # "session" | "global"


@dataclass
class Reservation:
    id: int
    scope: str
    tokens: int
    day: str


class QuotaManager:
    def __init__(
        self,
        data_dir: Path,
        *,
        default_session_limit: int,
        config_global_limit: int,
        timezone: str = "Asia/Shanghai",
        unlimited_sessions: set[str] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ):
        self.data_dir = Path(data_dir)
        self.usage_path = self.data_dir / "usage.json"
        self.limits_path = self.data_dir / "limits.json"
        self.default_session_limit = int(default_session_limit)
        self.config_global_limit = int(config_global_limit)
        self.timezone = timezone
        self._tz = ZoneInfo(timezone)
        self.unlimited_sessions = set(unlimited_sessions or set())
        self._now = now_fn or (lambda: datetime.now(self._tz))
        self._lock = asyncio.Lock()
        self._reserved_global = 0
        self._reserved_sessions: dict[str, int] = {}
        self._next_id = 1
        self._reservations: dict[int, Reservation] = {}

        usage = read_json(self.usage_path, {}) or {}
        self._date: str = str(usage.get("date", ""))
        self._global_used: int = int(usage.get("global_used", 0) or 0)
        sessions = usage.get("sessions", {})
        self._sessions_used: dict[str, int] = (
            {str(k): int(v or 0) for k, v in sessions.items()}
            if isinstance(sessions, dict)
            else {}
        )

        limits = read_json(self.limits_path, {}) or {}
        g = limits.get("global")
        self._global_override: int | None = int(g) if isinstance(g, int) else None
        lim_sessions = limits.get("sessions", {})
        self._session_overrides: dict[str, int] = {}
        if isinstance(lim_sessions, dict):
            for k, v in lim_sessions.items():
                if isinstance(v, int) and not isinstance(v, bool):
                    self._session_overrides[str(k)] = v

        self._rollover_locked()  # 启动时如果跨日，立即重置并持久化

    # ---------- 日期 / 持久化 ----------
    def today(self) -> str:
        return self._now().astimezone(self._tz).date().isoformat()

    def _rollover_locked(self) -> bool:
        today = self.today()
        if today != self._date:
            self._date = today
            self._global_used = 0
            self._sessions_used.clear()
            self._reserved_global = 0
            self._reserved_sessions.clear()
            self._reservations.clear()
            self._save_usage_locked()
            return True
        return False

    def _save_usage_locked(self) -> None:
        write_json(
            self.usage_path,
            {
                "date": self._date,
                "global_used": self._global_used,
                "sessions": self._sessions_used,
            },
        )

    def _save_limits_locked(self) -> None:
        write_json(
            self.limits_path,
            {"global": self._global_override, "sessions": self._session_overrides},
        )

    # ---------- 额度 ----------
    def global_limit(self) -> int:
        if self._global_override is not None:
            return self._global_override
        return self.config_global_limit

    def session_limit(self, scope: str) -> int | None:
        """返回会话每日上限；None 表示主人私聊（不受单会话上限约束）。"""

        if scope in self.unlimited_sessions:
            return None
        if scope in self._session_overrides:
            return self._session_overrides[scope]
        return self.default_session_limit

    def session_limit_override(self, scope: str) -> int | None:
        return self._session_overrides.get(scope)

    # ---------- 预留 / 结算 ----------
    async def reserve(self, scope: str, tokens: int) -> Reservation:
        tokens = int(tokens)
        if tokens <= 0:
            tokens = 1
        async with self._lock:
            self._rollover_locked()
            limit = self.global_limit()
            if limit <= 0:
                raise GlobalQuotaNotConfigured(
                    "机器人全局每日 token 上限未配置，禁止发起模型调用。"
                )
            remaining_global = limit - self._global_used - self._reserved_global
            if tokens > remaining_global:
                raise QuotaExceeded(
                    "global", "机器人全局每日 token 额度不足，本次调用已取消。"
                )
            s_limit = self.session_limit(scope)
            if s_limit is not None:
                used = self._sessions_used.get(scope, 0)
                reserved = self._reserved_sessions.get(scope, 0)
                if tokens > s_limit - used - reserved:
                    raise QuotaExceeded(
                        "session", "本会话每日 token 额度不足，本次调用已取消。"
                    )
            reservation = Reservation(
                id=self._next_id, scope=scope, tokens=tokens, day=self._date
            )
            self._next_id += 1
            self._reservations[reservation.id] = reservation
            self._reserved_global += tokens
            self._reserved_sessions[scope] = (
                self._reserved_sessions.get(scope, 0) + tokens
            )
            return reservation

    async def settle(self, reservation: Reservation, actual_tokens: int) -> None:
        """按实际 usage 结算；actual 超过预留时如实记账（之后预检会更严格）。"""

        actual = max(0, int(actual_tokens or 0))
        async with self._lock:
            self._rollover_locked()
            active = self._reservations.pop(reservation.id, None)
            if active is not None:
                self._reserved_global = max(
                    0, self._reserved_global - active.tokens
                )
                left = self._reserved_sessions.get(active.scope, 0) - active.tokens
                if left > 0:
                    self._reserved_sessions[active.scope] = left
                else:
                    self._reserved_sessions.pop(active.scope, None)
            self._global_used += actual
            self._sessions_used[reservation.scope] = (
                self._sessions_used.get(reservation.scope, 0) + actual
            )
            self._save_usage_locked()

    async def release(self, reservation: Reservation) -> None:
        await self.settle(reservation, 0)

    # ---------- 限额修改 ----------
    async def set_global_limit(self, value: int) -> None:
        value = int(value)
        if value < 0:
            raise ValueError("全局额度不能为负数")
        async with self._lock:
            self._global_override = value
            self._save_limits_locked()

    async def set_session_limit(self, scope: str, value: int) -> None:
        value = int(value)
        if value < 0:
            raise ValueError("会话额度不能为负数")
        if scope in self.unlimited_sessions:
            raise ValueError("主人私聊不受单会话上限约束，无需设置")
        async with self._lock:
            self._session_overrides[scope] = value
            self._save_limits_locked()

    async def clear_session_limit(self, scope: str) -> None:
        async with self._lock:
            self._session_overrides.pop(scope, None)
            self._save_limits_locked()

    # ---------- 查询 ----------
    def _snapshot_locked(self) -> dict:
        self._rollover_locked()
        gl = self.global_limit()
        global_used = self._global_used
        sessions: dict[str, dict] = {}
        all_scopes = set(self._sessions_used) | set(self._session_overrides)
        for scope in sorted(all_scopes):
            used = self._sessions_used.get(scope, 0)
            sl = self.session_limit(scope)
            item: dict = {
                "used": used,
                "limit": sl,
                "remaining": None if sl is None else max(0, sl - used),
            }
            if scope in self._reserved_sessions:
                item["reserved"] = self._reserved_sessions[scope]
            sessions[scope] = item
        return {
            "date": self._date,
            "timezone": self.timezone,
            "global": {
                "used": global_used,
                "limit": gl,
                "configured": gl > 0,
                "remaining": max(0, gl - global_used) if gl > 0 else 0,
                "reserved": self._reserved_global,
            },
            "sessions": sessions,
        }

    async def snapshot(self) -> dict:
        async with self._lock:
            return self._snapshot_locked()

    async def remaining(self, scope: str) -> dict:
        async with self._lock:
            self._rollover_locked()
            gl = self.global_limit()
            sl = self.session_limit(scope)
            used = self._sessions_used.get(scope, 0)
            return {
                "global_remaining": max(0, gl - self._global_used) if gl > 0 else 0,
                "session_remaining": None if sl is None else max(0, sl - used),
                "date": self._date,
            }
