from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from conftest import (
    FRIEND,
    GROUP,
    MEMBER,
    OWNER,
    PNG_BYTES,
    SELF_QQ,
    make_bot,
    private_event,
    send_event,
)
from qqbot.emoji_tags import extract_emoji_tags, tags_from_label


def run(coro):
    return asyncio.run(coro)


def _event(
    segments: list[dict],
    *,
    user_id: int = OWNER,
    message_type: str = "private",
    message_id: int = 7,
    group_id: int | None = None,
) -> dict:
    event = {
        "post_type": "message",
        "message_type": message_type,
        "self_id": SELF_QQ,
        "user_id": user_id,
        "message_id": message_id,
        "message": segments,
        "sender": {"nickname": "u"},
    }
    if group_id is not None:
        event["group_id"] = group_id
    return event


def _records(tmp_path):
    path = tmp_path / "data" / "emoji_tags.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "img.test":
            return httpx.Response(
                200, content=PNG_BYTES, headers={"content-type": "image/png"}
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_tags_from_label_and_extract_url():
    assert tags_from_label("动画表情[惊讶]") == ["惊讶", "动画表情"]
    assert tags_from_label("[动画表情]") == ["动画表情"]
    assert tags_from_label("未知") == []
    records = extract_emoji_tags(
        [
            {
                "type": "mface",
                "data": {
                    "emoji_id": "e1",
                    "summary": "动画表情[惊讶]",
                    "url": "https://img.test/e1.png",
                },
            }
        ]
    )
    assert records[0]["url"] == "https://img.test/e1.png"


def test_ac19_records_emoji_tags_without_model_call(tmp_path):
    async def scenario():
        bot, _onebot, models, _config, _ = make_bot(tmp_path)
        await send_event(
            bot,
            _event(
                [
                    {"type": "text", "data": {"text": "/status"}},
                    {
                        "type": "mface",
                        "data": {
                            "emoji_id": "abc",
                            "emoji_package_id": "pkg",
                            "summary": "动画表情[惊讶]",
                        },
                    },
                    {"type": "face", "data": {"id": "14"}},
                ],
                message_id=42,
            ),
        )
        records = _records(tmp_path)
        assert len(records) == 2
        first, second = records
        assert first["label"] == "动画表情[惊讶]"
        assert first["segment_type"] == "mface"
        assert first["emoji_id"] == "abc"
        assert first["package_id"] == "pkg"
        assert first["sender_id"] == OWNER
        assert first["scope"] == f"private:{OWNER}"
        assert first["message_id"] == 42
        assert first["time"]
        assert second["label"] == "未知"
        assert second["segment_type"] == "face"
        assert second["emoji_id"] == "14"
        assert models.calls == []

    run(scenario())


def test_ac19_only_allowed_messages_are_recorded(tmp_path):
    async def scenario():
        bot, _onebot, _models, _config, _ = make_bot(tmp_path)
        sticker = {
            "type": "mface",
            "data": {"emoji_id": "x", "summary": "动画表情[惊讶]"},
        }
        # 白名单群内未触发（没有 @ / 唤醒词）的消息不记录
        await send_event(
            bot,
            _event(
                [sticker],
                user_id=MEMBER,
                message_type="group",
                group_id=GROUP,
            ),
        )
        # 非白名单私聊不记录
        await send_event(bot, _event([sticker], user_id=99999))
        assert _records(tmp_path) == []

    run(scenario())


def test_ac19_image_sticker_recorded_but_normal_image_ignored(tmp_path):
    async def scenario():
        bot, _onebot, models, _config, _ = make_bot(tmp_path)
        await send_event(
            bot,
            _event(
                [
                    {"type": "text", "data": {"text": "/status"}},
                    {
                        "type": "image",
                        "data": {
                            "file": "emoji.gif",
                            "sub_type": 1,
                            "summary": "动画表情[惊讶]",
                        },
                    },
                    {
                        "type": "image",
                        "data": {"file": "photo.jpg", "sub_type": 0},
                    },
                ],
                message_id=5,
            ),
        )
        records = _records(tmp_path)
        assert len(records) == 1
        assert records[0]["segment_type"] == "image"
        assert records[0]["emoji_id"] == "emoji.gif"
        assert records[0]["label"] == "动画表情[惊讶]"
        assert models.calls == []

    run(scenario())


def test_ac19_triggered_group_message_recorded_and_jsonl_appends(tmp_path):
    async def scenario():
        bot, _onebot, _models, _config, _ = make_bot(tmp_path)
        await send_event(
            bot,
            _event(
                [
                    {"type": "at", "data": {"qq": str(SELF_QQ)}},
                    {
                        "type": "mface",
                        "data": {"emoji_id": "g1", "summary": "动画表情[惊讶]"},
                    },
                ],
                user_id=MEMBER,
                message_type="group",
                group_id=GROUP,
                message_id=11,
            ),
        )
        records = _records(tmp_path)
        assert len(records) == 1
        assert records[0]["scope"] == f"group:{GROUP}"
        assert records[0]["sender_id"] == MEMBER
        assert records[0]["message_id"] == 11

        # 重启后继续追加，旧记录仍在
        bot2, _onebot2, _models2, _config2, _ = make_bot(tmp_path)
        await send_event(
            bot2,
            _event(
                [
                    {"type": "text", "data": {"text": "/status"}},
                    {
                        "type": "face",
                        "data": {"id": "1"},
                    },
                ],
                user_id=FRIEND,
                message_id=12,
            ),
        )
        records = _records(tmp_path)
        assert len(records) == 2
        assert records[0]["emoji_id"] == "g1"
        assert records[1]["scope"] == f"private:{FRIEND}"

    run(scenario())


def test_ac19_received_sticker_downloaded_into_library_and_listed(tmp_path):
    async def scenario():
        bot, onebot, models, config, _ = make_bot(tmp_path, transport=_transport())
        event = _event(
            [
                {"type": "text", "data": {"text": "/status"}},
                {
                    "type": "image",
                    "data": {
                        "file": "a.png",
                        "sub_type": 1,
                        "summary": "动画表情[惊讶]",
                        "url": "https://img.test/a.png",
                    },
                },
            ],
            message_id=20,
        )
        await send_event(bot, event)
        entries = bot.stickers.list_entries()
        assert len(entries) == 1
        entry = entries[0]
        assert "惊讶" in entry.tags
        assert entry.source == "qq"
        assert (Path(config.stickers.directory) / entry.file).is_file()
        # 同一表情重复发送不重复入库
        await send_event(bot, event)
        assert len(bot.stickers.list_entries()) == 1
        assert models.calls == []

        onebot.sent.clear()
        await send_event(bot, private_event(OWNER, "/sticker list"))
        text = onebot.all_text()
        assert entry.name in text
        assert "惊讶" in text
        assert "图片文件不存在" not in text
        assert any(
            seg.get("type") == "image"
            for item in onebot.sent
            for seg in item["segments"]
        )

    run(scenario())


def test_ac19_missing_sticker_file_pruned_on_startup(tmp_path):
    async def scenario():
        bot, _onebot, _models, config, _ = make_bot(tmp_path)
        entry = bot.stickers.add_bytes(PNG_BYTES, ["开心"])
        path = Path(config.stickers.directory) / entry.file
        path.unlink()
        assert bot.stickers.list_entries() == []

        bot2, _onebot2, _models2, _config2, _ = make_bot(tmp_path)
        assert bot2.stickers.get_entry(entry.name) is None
        index = json.loads(
            (Path(config.stickers.directory) / "index.json").read_text(
                encoding="utf-8"
            )
        )
        assert entry.name not in index["stickers"]

    run(scenario())


def test_ac19_sticker_list_prunes_missing_file_at_runtime(tmp_path):
    async def scenario():
        bot, onebot, _models, config, _ = make_bot(tmp_path)
        entry = bot.stickers.add_bytes(PNG_BYTES, ["开心"])
        (Path(config.stickers.directory) / entry.file).unlink()
        onebot.sent.clear()
        await send_event(bot, private_event(OWNER, "/sticker list"))
        text = onebot.all_text()
        assert "图片文件不存在" not in text
        assert "表情包库为空" in text
        assert "已清理 1 个" in text

    run(scenario())
