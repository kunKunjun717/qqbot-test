"""OneBot / NapCat WebSocket 接入：断线重连、动作调用、事件分发（ACC-01 / ACC-07 / NFR-02）。"""

from __future__ import annotations

from typing import Any, Awaitable, Callable
import asyncio
import json
import logging

import websockets

from .config import Config
from .secrets import Secrets

logger = logging.getLogger(__name__)


class OneBotError(Exception):
    pass


class OneBotClient:
    def __init__(
        self,
        config: Config,
        secrets: Secrets,
        *,
        on_event: Callable[[dict], Awaitable[None]] | None = None,
        on_connected: Callable[[], Awaitable[None]] | None = None,
    ):
        self.config = config
        self.secrets = secrets
        self.on_event = on_event
        self.on_connected = on_connected
        self._ws: Any = None
        self._pending: dict[str, asyncio.Future] = {}
        self._echo = 0
        self._closed = False
        self._connected = asyncio.Event()
        self._background: set[asyncio.Task] = set()
        self._send_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    async def wait_connected(self, timeout: float | None = None) -> bool:
        try:
            await asyncio.wait_for(self._connected.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    def stop(self) -> None:
        self._closed = True
        ws = self._ws
        if ws is not None:
            try:
                asyncio.get_running_loop().create_task(self._safe_close(ws))
            except RuntimeError:
                pass

    async def _safe_close(self, ws: Any) -> None:
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass

    async def run_forever(self) -> None:
        reconnect = self.config.onebot.reconnect_seconds
        while not self._closed:
            try:
                headers: dict[str, str] = {}
                token = self.secrets.get("ONEBOT_ACCESS_TOKEN")
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                ws = await websockets.connect(
                    self.config.onebot.ws_url,
                    additional_headers=headers or None,
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=64 * 1024 * 1024,
                )
                self._ws = ws
                self._connected.set()
                logger.info("已连接到 OneBot：%s", self.config.onebot.ws_url)
                if self.on_connected is not None:
                    self._spawn(self.on_connected())
                await self._receive_loop(ws)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "OneBot 连接异常：%s",
                    self.secrets.redact(f"{type(exc).__name__}: {exc}")[:300],
                )
            finally:
                self._connected.clear()
                ws = self._ws
                self._ws = None
                if ws is not None:
                    await self._safe_close(ws)
                self._fail_pending("OneBot 连接已断开")
            if self._closed:
                break
            try:
                await asyncio.sleep(reconnect)
            except asyncio.CancelledError:
                raise
        await self._wait_background()

    async def _receive_loop(self, ws: Any) -> None:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            if "post_type" in data:
                if self.on_event is not None:
                    self._spawn(self.on_event(data))
                continue
            echo = str(data.get("echo", ""))
            future = self._pending.pop(echo, None)
            if future is None or future.done():
                continue
            if data.get("status") == "failed" or (
                isinstance(data.get("retcode"), int) and data.get("retcode") != 0
            ):
                detail = data.get("message") or data.get("wording") or data.get("msg") or ""
                future.set_exception(
                    OneBotError(self.secrets.redact(str(detail))[:300] or "OneBot 动作失败")
                )
            else:
                future.set_result(data.get("data"))

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.create_task(coro)  # type: ignore[arg-type]
        self._background.add(task)

        def _done(t: asyncio.Task) -> None:
            self._background.discard(t)
            try:
                t.result()
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                logger.exception("OneBot 后台任务异常")

        task.add_done_callback(_done)

    def _fail_pending(self, message: str) -> None:
        pending = self._pending
        self._pending = {}
        for future in pending.values():
            if not future.done():
                future.set_exception(OneBotError(message))

    async def _wait_background(self) -> None:
        if self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    async def call_action(
        self, action: str, params: dict | None = None, timeout: float | None = None
    ) -> Any:
        ws = self._ws
        if ws is None:
            raise OneBotError("OneBot 尚未连接")
        self._echo += 1
        echo = str(self._echo)
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        self._pending[echo] = future
        payload = json.dumps(
            {"action": action, "params": params or {}, "echo": echo},
            ensure_ascii=False,
        )
        try:
            async with self._send_lock:
                await ws.send(payload)
            t = timeout if timeout is not None else self.config.onebot.request_timeout_seconds
            return await asyncio.wait_for(future, timeout=t)
        except asyncio.TimeoutError as exc:
            raise OneBotError(f"OneBot 请求超时：{action}") from exc
        except OneBotError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise OneBotError(
                self.secrets.redact(f"OneBot 请求失败：{type(exc).__name__}: {exc}")[:300]
            ) from exc
        finally:
            self._pending.pop(echo, None)

    async def send_group_msg(self, group_id: int, segments: list[dict]) -> Any:
        return await self.call_action(
            "send_group_msg", {"group_id": int(group_id), "message": segments}
        )

    async def send_private_msg(self, user_id: int, segments: list[dict]) -> Any:
        return await self.call_action(
            "send_private_msg", {"user_id": int(user_id), "message": segments}
        )

    async def get_group_member_info(self, group_id: int, user_id: int) -> Any:
        return await self.call_action(
            "get_group_member_info",
            {"group_id": int(group_id), "user_id": int(user_id)},
        )

    async def send_private_text(self, user_id: int, text: str) -> Any:
        return await self.send_private_msg(
            user_id, [{"type": "text", "data": {"text": text}}]
        )

    async def send_group_text(self, group_id: int, text: str) -> Any:
        return await self.send_group_msg(
            group_id, [{"type": "text", "data": {"text": text}}]
        )
