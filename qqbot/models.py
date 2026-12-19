"""DeepSeek / 千问 模型调用：OpenAI 兼容接口、有限重试、备用模型、计量计费。

对应 needs.md：STY-03、NFR-03、TOK-06 ~ TOK-08、AC-14。
所有调用（聊天、视觉理解、摘要、表情包理解等）都经过同一配额管理器。
"""

from __future__ import annotations

import asyncio
import math
from typing import Any

import httpx

from .config import Config, ProviderConfig
from .quota import GlobalQuotaNotConfigured, QuotaManager
from .secrets import Secrets

KEY_BY_PROVIDER = {
    "deepseek": "DEEPSEEK_API_KEY",
    "qwen": "QWEN_API_KEY",
}


class ModelError(Exception):
    """模型调用失败（已按配置完成有限重试与备用模型尝试）。"""


class ModelCallError(Exception):
    """单次模型调用失败。"""


def estimate_tokens(text: str) -> int:
    """保守估算 token：CJK 字符按 1 token，其他字符按 1/3 token，再上浮 10%。"""

    if not text:
        return 0
    cjk = 0
    for ch in text:
        code = ord(ch)
        if (
            0x4E00 <= code <= 0x9FFF
            or 0x3400 <= code <= 0x4DBF
            or 0x3000 <= code <= 0x30FF
            or 0xAC00 <= code <= 0xD7AF
        ):
            cjk += 1
    other = len(text) - cjk
    est = cjk + other / 3.0
    return max(1, int(math.ceil(est * 1.1)))


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "".join(parts)
    return str(content or "")


def estimate_messages_tokens(messages: list[dict]) -> int:
    total = 2
    for message in messages:
        total += 4
        content = message.get("content", "")
        total += estimate_tokens(_content_text(content))
        if isinstance(content, list):
            # 图片输入按保守固定值估算（视觉模型未返回 usage 时使用）
            for item in content:
                if isinstance(item, dict) and item.get("type") == "image_url":
                    total += 1000
        role = message.get("role", "")
        total += estimate_tokens(str(role))
    return total


class ModelService:
    def __init__(
        self,
        config: Config,
        secrets: Secrets,
        quota: QuotaManager,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.config = config
        self.secrets = secrets
        self.quota = quota
        self._transport = transport

    # ---------- 对外接口 ----------
    async def chat(
        self,
        scope: str,
        messages: list[dict],
        *,
        kind: str = "chat",
        max_tokens: int = 1024,
        temperature: float = 0.8,
    ) -> str:
        """主模型失败后按配置尝试备用模型；每次尝试都经配额预留与结算。"""

        order: list[str] = []
        if self.config.model.primary:
            order.append(self.config.model.primary)
        if self.config.model.fallback and self.config.model.fallback not in order:
            order.append(self.config.model.fallback)

        errors: list[str] = []
        for provider_name in order:
            for _attempt in range(self.config.model.max_retries + 1):
                try:
                    return await self._call_provider(
                        scope,
                        provider_name,
                        messages,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        kind=kind,
                    )
                except ModelCallError as exc:
                    errors.append(f"{provider_name}: {exc}")
                    continue
                # QuotaError 直接向上抛：任何模型都不会发起超配额调用
        safe_errors = self.secrets.redact("; ".join(errors)) if errors else "unknown"
        raise ModelError(
            f"模型调用失败（已按配置有限重试并尝试备用模型）：{safe_errors}"
        )

    async def vision(
        self,
        scope: str,
        prompt: str,
        image_url: str,
        *,
        kind: str = "vision",
        max_tokens: int = 512,
    ) -> str:
        """使用千问视觉模型理解图片。image_url 支持 http(s) 或 data:image/...;base64。"""

        provider_name = "qwen"
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_url}},
                ],
            }
        ]
        errors: list[str] = []
        for _attempt in range(self.config.model.max_retries + 1):
            try:
                return await self._call_provider(
                    scope,
                    provider_name,
                    messages,
                    max_tokens=max_tokens,
                    temperature=0.2,
                    kind=kind,
                    vision=True,
                )
            except ModelCallError as exc:
                errors.append(str(exc))
        raise ModelError(
            f"视觉模型调用失败（已按配置有限重试）：{self.secrets.redact('; '.join(errors))}"
        )

    # ---------- 内部 ----------
    def _provider(self, name: str) -> tuple[ProviderConfig, str]:
        if name == "deepseek":
            return self.config.model.deepseek, "deepseek"
        if name == "qwen":
            return self.config.model.qwen, "qwen"
        raise ModelCallError(f"未知模型提供方：{name}")

    @staticmethod
    def _endpoint(base_url: str) -> str:
        base = base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    async def _call_provider(
        self,
        scope: str,
        provider_name: str,
        messages: list[dict],
        *,
        max_tokens: int,
        temperature: float,
        kind: str,
        vision: bool = False,
    ) -> str:
        try:
            provider, _ = self._provider(provider_name)
        except ModelCallError:
            raise

        # 全局上限未配置时，连调用准备都不进行（TOK-05）
        if self.quota.global_limit() <= 0:
            raise GlobalQuotaNotConfigured(
                "机器人全局每日 token 上限未配置，禁止发起模型调用。"
            )

        key_name = KEY_BY_PROVIDER[provider_name]
        api_key = self.secrets.get(key_name)
        if not api_key:
            raise ModelCallError(f"{provider_name} 未配置 API key（{key_name}）")

        if not provider.base_url:
            raise ModelCallError(f"{provider_name}.base_url 未配置")
        model = provider.chat_model
        if vision:
            model = provider.vision_model or provider.chat_model
        if not model:
            raise ModelCallError(f"{provider_name} 模型 ID 未配置")

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        url = self._endpoint(provider.base_url)

        input_estimate = estimate_messages_tokens(messages)
        # 预估可能超限时提前失败；reserve 内部原子检查会话与全局额度
        reservation = await self.quota.reserve(scope, input_estimate + int(max_tokens))
        settled = False

        async def settle(actual: int) -> None:
            nonlocal settled
            if settled:
                return
            settled = True
            await self.quota.settle(reservation, actual)

        try:
            async with httpx.AsyncClient(
                timeout=self.config.model.request_timeout_seconds,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                response = await client.post(url, headers=headers, json=payload)

            if response.status_code != 200:
                snippet = self.secrets.redact(response.text or "")[:300]
                raise ModelCallError(f"HTTP {response.status_code}: {snippet}")

            try:
                data = response.json()
            except ValueError as exc:
                raise ModelCallError("模型服务返回了非 JSON 响应") from exc

            choices = data.get("choices") if isinstance(data, dict) else None
            if not isinstance(choices, list) or not choices:
                raise ModelCallError("模型服务未返回 choices")
            message = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
            content = message.get("content")
            if content is None:
                raise ModelCallError("模型服务返回内容为空")
            text = _content_text(content)

            usage = data.get("usage") if isinstance(data, dict) else None
            total = usage.get("total_tokens") if isinstance(usage, dict) else None
            if not isinstance(total, int) or total < 0:
                # 无 usage：保守估算，不得按 0 计入
                total = input_estimate + estimate_tokens(text)
            await settle(total)
            return text
        except asyncio.CancelledError:
            if not settled:
                settled = True
                try:
                    await self.quota.release(reservation)
                except Exception:  # noqa: BLE001
                    pass
            raise
        except ModelCallError:
            # 失败尝试按输入估算保守计入（TOK-07）
            await settle(input_estimate)
            raise
        except httpx.HTTPError as exc:
            await settle(input_estimate)
            raise ModelCallError(
                f"网络错误：{self.secrets.redact(type(exc).__name__ + ': ' + str(exc))[:300]}"
            ) from exc
        except Exception as exc:  # noqa: BLE001
            await settle(input_estimate)
            raise ModelCallError(
                f"调用异常：{self.secrets.redact(type(exc).__name__ + ': ' + str(exc))[:300]}"
            ) from exc
