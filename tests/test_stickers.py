from __future__ import annotations

import asyncio
import base64

import httpx

from conftest import (
    FRIEND,
    OWNER,
    PNG_BYTES,
    FakeClock,
    make_bot,
    private_event,
    send_event,
)


def run(coro):
    return asyncio.run(coro)


def _image_count(onebot) -> int:
    count = 0
    for item in onebot.sent:
        for seg in item["segments"]:
            if seg.get("type") == "image":
                count += 1
    return count


def test_ac06_local_sticker_auto_send_and_cooldown(tmp_path):
    async def scenario():
        clock = FakeClock()
        bot, onebot, models, config, _ = make_bot(
            tmp_path, opts={"cooldown": 60, "max_per_reply": 1}, clock=clock
        )
        entry = bot.stickers.add_bytes(PNG_BYTES, ["开心"])
        await send_event(bot, private_event(FRIEND, "今天真开心"))
        assert _image_count(onebot) == 1
        # 冷却期内不再发送
        await send_event(bot, private_event(FRIEND, "太开心了"))
        assert _image_count(onebot) == 1
        # 冷却结束可以发送
        clock.value += 61
        await send_event(bot, private_event(FRIEND, "好开心呀"))
        assert _image_count(onebot) == 2
        # 主人调整参数并持久化
        await send_event(bot, private_event(OWNER, "/sticker cooldown 0"))
        await send_event(bot, private_event(OWNER, "/sticker max 2"))
        assert bot.stickers.cooldown_seconds() == 0
        assert bot.stickers.max_per_reply() == 2
        second = bot.stickers.add_bytes(PNG_BYTES + b"x", ["开心"])
        onebot.sent.clear()
        await send_event(bot, private_event(FRIEND, "开心开心"))
        assert _image_count(onebot) == 2

        bot2, _onebot2, _models2, _config2, _ = make_bot(
            tmp_path, opts={"cooldown": 60, "max_per_reply": 1}
        )
        assert bot2.stickers.cooldown_seconds() == 0
        assert bot2.stickers.max_per_reply() == 2
        assert bot2.stickers.get_entry(entry.name) is not None
        assert bot2.stickers.get_entry(second.name) is not None

    run(scenario())


def test_ac07_no_match_and_qq_rejection(tmp_path):
    async def scenario():
        (tmp_path / "a").mkdir(parents=True, exist_ok=True)
        bot, onebot, models, config, _ = make_bot(tmp_path / "a")
        bot.stickers.add_bytes(PNG_BYTES, ["难过"])
        await send_event(bot, private_event(FRIEND, "今天天气真好"))
        assert _image_count(onebot) == 0
        assert "收到啦" in onebot.all_text()  # 文本回复不受影响

        # QQ 平台拒绝：文本仍发送，图片标记不可用
        rejected_entry = bot.stickers.add_bytes(PNG_BYTES + b"y", ["开心"])
        onebot.fail_image_message = "平台拒绝：图片违规"
        onebot.sent.clear()
        await send_event(bot, private_event(FRIEND, "好开心"))
        assert _image_count(onebot) == 0
        assert "收到啦" in onebot.all_text()
        stored = bot.stickers.get_entry(rejected_entry.name)
        assert stored is not None and stored.rejected is True and stored.enabled is False
        assert bot.stickers.match_local("开心") is None
        # 被拒图片不会再尝试
        onebot.sent.clear()
        await send_event(bot, private_event(FRIEND, "超级开心"))
        assert _image_count(onebot) == 0

    run(scenario())


def test_ac17_no_online_sticker_search_and_host_write_still_confirmed(tmp_path):
    async def scenario():
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            return httpx.Response(404)

        bot, onebot, models, config, _ = make_bot(
            tmp_path,
            opts={
                "web_enabled": True,
                "secret_values": {"WEB_SEARCH_API_KEY": "search-key"},
            },
            transport=httpx.MockTransport(handler),
        )
        assert not hasattr(bot.stickers, "search_and_store")
        assert not hasattr(config.stickers, "online_search_enabled")
        # 本地无匹配：不联网搜索图片、不发送图片，文本回复正常
        await send_event(bot, private_event(FRIEND, "今天好开心"))
        assert bot.stickers.list_entries() == []
        assert _image_count(onebot) == 0
        assert "收到啦" in onebot.all_text()
        assert bot._pending == {}
        assert calls == []

        # 宿主写文件仍需二次确认
        onebot.sent.clear()
        await send_event(bot, private_event(OWNER, "/host write h.txt hi"))
        assert not (tmp_path / "h.txt").exists()
        assert bot._pending

    run(scenario())


def test_sticker_understand_and_save_from_qq_image(tmp_path):
    async def scenario():
        bot, onebot, models, config, _ = make_bot(tmp_path)
        entry = bot.stickers.add_bytes(PNG_BYTES, ["开心"])
        models.vision_reply = "标签：开心,笑\n一张开心的表情包"
        await send_event(bot, private_event(OWNER, f"/sticker understand {entry.name}"))
        updated = bot.stickers.get_entry(entry.name)
        assert updated.tags == ["开心", "笑"]
        assert "开心的表情包" in updated.description
        assert len(models.vision_calls) == 1
        assert models.vision_calls[0]["scope"] == f"private:{OWNER}"
        assert models.vision_calls[0]["image_url"].startswith("data:image/png;base64,")

        # 主人发送图片并附指令保存
        payload = base64.b64encode(PNG_BYTES + b"z").decode("ascii")
        onebot.sent.clear()
        await send_event(
            bot,
            private_event(
                OWNER,
                "/sticker save 开心,笑 -- 笑脸",
                images=[{"file": f"base64://{payload}"}],
            ),
        )
        entries = [e for e in bot.stickers.list_entries() if e.name != entry.name]
        assert len(entries) == 1
        assert entries[0].tags == ["开心", "笑"]
        assert entries[0].description == "笑脸"
        assert "已保存表情包" in onebot.all_text()

    run(scenario())


def test_sticker_matching_respects_negation_and_threshold(tmp_path):
    async def scenario():
        bot, onebot, models, config, _ = make_bot(tmp_path)
        entry = bot.stickers.add_bytes(PNG_BYTES, ["开心"])
        assert bot.stickers.score(entry, "今天真开心") == 1.0
        assert bot.stickers.score(entry, "不开心") == 0.0
        assert bot.stickers.match_local("不开心") is None
        assert bot.stickers.match_local("真开心") is entry

    run(scenario())


def test_sticker_list_sends_images_and_captions(tmp_path):
    async def scenario():
        bot, onebot, models, config, _ = make_bot(tmp_path)
        entry = bot.stickers.add_bytes(PNG_BYTES, ["开心"])
        onebot.sent.clear()
        await send_event(bot, private_event(OWNER, "/sticker list"))
        image_messages = [
            item
            for item in onebot.sent
            if any(seg.get("type") == "image" for seg in item["segments"])
        ]
        assert len(image_messages) == 1
        image_message = image_messages[0]
        assert image_message["segments"][0]["data"]["file"].startswith("base64://")
        text = "".join(
            seg.get("data", {}).get("text", "")
            for item in onebot.sent
            for seg in item["segments"]
            if seg.get("type") == "text"
        )
        assert entry.name in text
        assert "开心" in text

    run(scenario())
