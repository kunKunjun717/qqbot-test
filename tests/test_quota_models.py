from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from qqbot.bot import QqBot
from qqbot.config import load_config
from qqbot.models import ModelError, ModelService
from qqbot.quota import (
    GlobalQuotaNotConfigured,
    QuotaExceeded,
    QuotaManager,
)
from qqbot.secrets import Secrets

from conftest import FRIEND, OWNER, FakeOneBot, make_bot, private_event, send_event, write_config


def run(coro):
    return asyncio.run(coro)


TZ = ZoneInfo("Asia/Shanghai")


def fixed_now(iso: str):
    value = datetime.fromisoformat(iso).replace(tzinfo=TZ)

    def now():
        return value

    return now


def _make_real_bot(tmp_path: Path, opts: dict, transport: httpx.AsyncBaseTransport):
    tmp_path.mkdir(parents=True, exist_ok=True)
    config = load_config(write_config(tmp_path, **opts))
    secrets = Secrets.load(config.secrets_env_file, environ={})
    onebot = FakeOneBot()
    bot = QqBot.create(config, secrets, onebot, transport=transport)
    return bot, onebot, config, secrets


def _sse_json(content: str, total_tokens: int | None = 100) -> httpx.Response:
    payload = {"choices": [{"message": {"content": content}}]}
    if total_tokens is not None:
        payload["usage"] = {"total_tokens": total_tokens}
    return httpx.Response(200, json=payload)


def test_all_model_calls_count_and_summary_included(tmp_path):
    async def scenario():
        requests: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            requests.append({"url": str(request.url), "body": body})
            system = body["messages"][0]["content"]
            if "摘要生成器" in system:
                return _sse_json("会话摘要内容", 100)
            return _sse_json("回复内容", 100)

        transport = httpx.MockTransport(handler)
        bot, onebot, config, secrets = _make_real_bot(
            tmp_path,
            {
                "secret_values": {
                    "DEEPSEEK_API_KEY": "test-key",
                    "QWEN_API_KEY": "test-key-qwen",
                },
                "session_limit": 100000,
                "global_limit": 100000,
                "max_turns": 1,
                "memory_enabled": True,
            },
            transport,
        )
        for i in range(3):
            await send_event(bot, private_event(FRIEND, f"第{i + 1}句"))
        summary_requests = [
            r for r in requests if "摘要生成器" in r["body"]["messages"][0]["content"]
        ]
        assert len(summary_requests) >= 1
        snap = await bot.quota.snapshot()
        assert snap["global"]["used"] == 100 * len(requests)
        assert snap["sessions"][f"private:{FRIEND}"]["used"] == 100 * len(requests)
        outbound = onebot.all_text()
        assert "额度已用尽" not in outbound

    run(scenario())


def test_ac08_session_quota_blocks_further_calls(tmp_path):
    async def scenario():
        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return _sse_json("回复", 3500)

        transport = httpx.MockTransport(handler)
        bot, onebot, config, secrets = _make_real_bot(
            tmp_path,
            {
                "secret_values": {"DEEPSEEK_API_KEY": "k", "QWEN_API_KEY": "q"},
                "session_limit": 4000,
                "global_limit": 100000,
            },
            transport,
        )
        await send_event(bot, private_event(FRIEND, "第一句"))
        assert len(requests) == 1
        await send_event(bot, private_event(FRIEND, "第二句"))
        assert len(requests) == 1  # 第二次调用在预检阶段被拦截
        assert "额度已用尽" in onebot.all_text()
        snap = await bot.quota.snapshot()
        assert snap["sessions"][f"private:{FRIEND}"]["used"] == 3500
        assert snap["sessions"][f"private:{FRIEND}"]["remaining"] == 500

    run(scenario())


def test_ac10_global_unconfigured_and_private_unlimited(tmp_path):
    async def scenario():
        # 全局上限为 0：不发起任何模型调用
        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return _sse_json("回复", 10)

        transport = httpx.MockTransport(handler)
        bot, onebot, _config, _secrets = _make_real_bot(
            tmp_path / "g0",
            {
                "secret_values": {"DEEPSEEK_API_KEY": "k", "QWEN_API_KEY": "q"},
                "global_limit": 0,
            },
            transport,
        )
        await send_event(bot, private_event(OWNER, "你好"))
        assert requests == []
        assert "未配置" in onebot.all_text()

        # 主人私聊不受单会话上限限制，但仍计入全局
        quota = QuotaManager(
            tmp_path / "q1",
            default_session_limit=100,
            config_global_limit=10000,
            unlimited_sessions={f"private:{OWNER}"},
        )
        reservation = await quota.reserve(f"private:{OWNER}", 5000)
        await quota.settle(reservation, 5000)
        snap = await quota.snapshot()
        assert snap["sessions"][f"private:{OWNER}"]["limit"] is None
        assert snap["sessions"][f"private:{OWNER}"]["used"] == 5000
        assert snap["global"]["used"] == 5000
        with pytest.raises(QuotaExceeded):
            await quota.reserve(f"private:{OWNER}", 5001)  # 全局只剩 5000
        with pytest.raises(QuotaExceeded):
            await quota.reserve("group:1", 101)  # 群聊受默认会话上限约束
        # 主人所在群聊不豁免
        assert quota.session_limit("group:1") == 100

        # 全局耗尽：所有会话停止
        quota2 = QuotaManager(
            tmp_path / "q2",
            default_session_limit=5000,
            config_global_limit=1000,
        )
        r = await quota2.reserve(f"private:{OWNER}", 800)
        await quota2.settle(r, 800)
        with pytest.raises(QuotaExceeded) as exc:
            await quota2.reserve("group:1", 300)
        assert exc.value.scope_kind == "global"
        # 未配置全局上限
        quota3 = QuotaManager(
            tmp_path / "q3",
            default_session_limit=500,
            config_global_limit=0,
        )
        with pytest.raises(GlobalQuotaNotConfigured):
            await quota3.reserve("group:1", 1)

    run(scenario())


def test_ac09_quota_reset_persist_and_clear_context_keeps_usage(tmp_path):
    async def scenario():
        data_dir = tmp_path / "data"
        day1 = fixed_now("2026-12-15T10:00:00")
        quota = QuotaManager(
            data_dir,
            default_session_limit=1000,
            config_global_limit=5000,
            now_fn=day1,
            unlimited_sessions={f"private:{OWNER}"},
        )
        r = await quota.reserve("group:20001", 100)
        await quota.settle(r, 400)
        await quota.set_session_limit("group:20001", 8000)
        await quota.set_global_limit(6000)
        snap = await quota.snapshot()
        assert snap["global"]["used"] == 400
        assert snap["date"] == "2026-12-15"

        # 模拟重启：用量与额度上限都保留
        quota_restart = QuotaManager(
            data_dir,
            default_session_limit=1000,
            config_global_limit=5000,
            now_fn=day1,
        )
        snap2 = await quota_restart.snapshot()
        assert snap2["global"]["used"] == 400
        assert snap2["global"]["limit"] == 6000
        assert snap2["sessions"]["group:20001"]["used"] == 400
        assert snap2["sessions"]["group:20001"]["limit"] == 8000

        # 次日 00:00 按 Asia/Shanghai 重置用量，但额度上限保留
        day2 = fixed_now("2026-12-16T00:00:01")
        quota_next = QuotaManager(
            data_dir,
            default_session_limit=1000,
            config_global_limit=5000,
            now_fn=day2,
        )
        snap3 = await quota_next.snapshot()
        assert snap3["date"] == "2026-12-16"
        assert snap3["global"]["used"] == 0
        assert snap3["global"]["limit"] == 6000
        # 会话额度上限同样保留，用量归零
        assert snap3["sessions"]["group:20001"]["used"] == 0
        assert snap3["sessions"]["group:20001"]["limit"] == 8000

        # 在真实 bot 上清空上下文、暂停不改变当日用量
        (tmp_path / "bot").mkdir(parents=True, exist_ok=True)
        bot, onebot, models, config, _ = make_bot(tmp_path / "bot")
        # 通过配额管理器记录一笔用量（模拟模型已消费）
        reservation = await bot.quota.reserve(f"private:{OWNER}", 100)
        await bot.quota.settle(reservation, 700)
        await send_event(bot, private_event(OWNER, "/clear all"))
        await send_event(bot, private_event(OWNER, "/pause"))
        await send_event(bot, private_event(OWNER, "/resume"))
        snap4 = await bot.quota.snapshot()
        assert snap4["global"]["used"] == 700

    run(scenario())


def test_ac14_fallback_retry_and_metering(tmp_path):
    async def scenario():
        def make_services(name: str, handler, max_retries: int = 1):
            directory = tmp_path / name
            directory.mkdir(parents=True, exist_ok=True)
            config = load_config(
                write_config(
                    directory,
                    secret_values={
                        "DEEPSEEK_API_KEY": "sk-leak-12345678",
                        "QWEN_API_KEY": "qwen-key-12345678",
                    },
                    max_retries=max_retries,
                    global_limit=100000,
                    session_limit=100000,
                )
            )
            secrets = Secrets.load(config.secrets_env_file, environ={})
            quota = QuotaManager(
                config.bot.data_dir,
                default_session_limit=50000,
                config_global_limit=100000,
            )
            transport = httpx.MockTransport(handler)
            service = ModelService(config, secrets, quota, transport=transport)
            return service, quota

        # 1) 成功调用：按 usage 精确结算
        requests = []

        def ok_handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return _sse_json("主模型回复", 123)

        service, quota = make_services("ok", ok_handler)
        text = await service.chat("private:1", [{"role": "user", "content": "hi"}])
        assert text == "主模型回复"
        assert len(requests) == 1
        assert json.loads(requests[0].content)["model"] == "deepseek-chat"
        snap = await quota.snapshot()
        assert snap["global"]["used"] == 123
        assert snap["sessions"]["private:1"]["used"] == 123

        # 无 usage 时保守估算且非 0
        service2, quota2 = make_services(
            "nousage",
            lambda request: _sse_json("没有usage的回复", None),
        )
        await service2.chat("private:2", [{"role": "user", "content": "hi"}])
        snap2 = await quota2.snapshot()
        assert snap2["global"]["used"] > 0

        # 2) 主模型失败 → 千问备用；全部调用计入同一会话额度
        fallback_requests = []

        def fallback_handler(request: httpx.Request) -> httpx.Response:
            fallback_requests.append(request)
            if "api.deepseek.test" in str(request.url):
                return httpx.Response(500, text="deepseek down")
            return _sse_json("备用模型回复", 77)

        service3, quota3 = make_services("fallback", fallback_handler, max_retries=1)
        text3 = await service3.chat("private:3", [{"role": "user", "content": "hi"}])
        assert text3 == "备用模型回复"
        models_called = [json.loads(r.content)["model"] for r in fallback_requests]
        assert models_called == ["deepseek-chat", "deepseek-chat", "qwen-plus"]
        snap3 = await quota3.snapshot()
        assert snap3["sessions"]["private:3"]["used"] == snap3["global"]["used"]
        assert snap3["global"]["used"] > 77  # 失败的两次尝试也保守计入

        # 3) 两个模型都失败：有限次失败，不无限重试
        fail_requests = []

        def fail_handler(request: httpx.Request) -> httpx.Response:
            fail_requests.append(request)
            return httpx.Response(500, text="down sk-leak-12345678")

        service4, quota4 = make_services("fail", fail_handler, max_retries=1)
        with pytest.raises(ModelError) as excinfo:
            await service4.chat("private:4", [{"role": "user", "content": "hi"}])
        assert len(fail_requests) == 4  # (1 + max_retries) * 2 个提供方
        assert "sk-leak-12345678" not in str(excinfo.value)
        assert (await quota4.snapshot())["global"]["used"] > 0

        # 4) 视觉调用使用千问视觉模型并计入额度
        vision_requests = []

        def vision_handler(request: httpx.Request) -> httpx.Response:
            vision_requests.append(request)
            return _sse_json("一只猫", 50)

        service5, quota5 = make_services("vision", vision_handler)
        vision_text = await service5.vision(
            "private:5", "描述图片", "data:image/png;base64,AAAA"
        )
        assert vision_text == "一只猫"
        body = json.loads(vision_requests[0].content)
        assert body["model"] == "qwen-vl-plus"
        assert (await quota5.snapshot())["global"]["used"] == 50

        # 5) 全局上限未配置：不发出 HTTP 请求
        zero_requests = []

        def zero_handler(request: httpx.Request) -> httpx.Response:
            zero_requests.append(request)
            return _sse_json("x", 1)

        directory = tmp_path / "zero"
        directory.mkdir()
        config = load_config(
            write_config(
                directory,
                global_limit=0,
                secret_values={
                    "DEEPSEEK_API_KEY": "k",
                    "QWEN_API_KEY": "q",
                },
            )
        )
        secrets = Secrets.load(config.secrets_env_file, environ={})
        quota_zero = QuotaManager(
            config.bot.data_dir,
            default_session_limit=500,
            config_global_limit=0,
        )
        service_zero = ModelService(
            config, secrets, quota_zero, transport=httpx.MockTransport(zero_handler)
        )
        with pytest.raises(GlobalQuotaNotConfigured):
            await service_zero.chat("group:1", [{"role": "user", "content": "hi"}])
        assert zero_requests == []

    run(scenario())


def test_ac18_concurrent_quota_not_overdrawn(tmp_path):
    async def scenario():
        quota = QuotaManager(
            tmp_path / "data",
            default_session_limit=4000,
            config_global_limit=1000,
        )

        async def try_reserve():
            try:
                res = await quota.reserve("group:1", 200)
                return res
            except QuotaExceeded:
                return None

        results = await asyncio.gather(*[try_reserve() for _ in range(10)])
        succeeded = [r for r in results if r is not None]
        assert len(succeeded) == 5  # 1000 / 200，恰好 5 个通过
        assert len([r for r in results if r is None]) == 5
        for res in succeeded:
            await quota.settle(res, 200)
        snap = await quota.snapshot()
        assert snap["global"]["used"] == 1000
        with pytest.raises(QuotaExceeded):
            await quota.reserve("group:1", 1)

        # 不同会话并发同样受全局上限约束
        quota2 = QuotaManager(
            tmp_path / "data2",
            default_session_limit=4000,
            config_global_limit=1000,
        )

        async def try_scope(scope: str):
            try:
                await quota2.reserve(scope, 300)
                return True
            except QuotaExceeded:
                return False

        outcomes = await asyncio.gather(*[try_scope(f"group:{i}") for i in range(4)])
        assert outcomes.count(True) == 3

    run(scenario())
