"""主人 @ 传话（REL-01 ~ REL-08）。

- 只有主人可发起；目标必须是白名单群内的单个成员（非机器人自身、不得 @全体）。
- 内容标明“主人要求转达”，不冒充主人本人。
- 直接发送，不需要预览/二次确认；不跟踪回复、不催办。
- 失败只向主人私聊报告，绝不改发给其他人。
"""

from __future__ import annotations

from typing import Any

from .config import Config
from .event import IncomingMessage

RELAY_PREFIX = "【主人要求转达】"


class RelayError(Exception):
    pass


class RelayService:
    def __init__(self, config: Config, onebot: Any):
        self.config = config
        self.onebot = onebot

    @staticmethod
    def format_content(content: str) -> str:
        return f"{RELAY_PREFIX}{content}"

    async def send(
        self, group_id: int, target_qq: int, content: str
    ) -> str:
        content = (content or "").strip()
        if not content:
            raise RelayError("传话内容不能为空")
        if len(content) > 1000:
            raise RelayError("传话内容过长（上限 1000 字符）")
        if group_id not in self.config.access.group_whitelist:
            raise RelayError("目标群不在群白名单中")
        if "@全体成员" in content or "@all" in content.lower():
            raise RelayError("传话内容不得包含 @全体成员")
        bot_qq = self.config.bot.qq
        if target_qq <= 0:
            raise RelayError("目标成员不合法")
        if bot_qq and target_qq == bot_qq:
            raise RelayError("不能 @ 机器人自己")
        # 目标必须是该白名单群内的单个成员：向 OneBot 查询成员信息
        try:
            info = await self.onebot.get_group_member_info(group_id, target_qq)
        except Exception as exc:  # noqa: BLE001
            raise RelayError(f"目标成员解析失败：{self._safe(exc)}") from exc
        if not info:
            raise RelayError("目标不是该群成员或成员信息不可用")
        segments = [
            {"type": "at", "data": {"qq": str(target_qq)}},
            {"type": "text", "data": {"text": " " + self.format_content(content)}},
        ]
        try:
            await self.onebot.send_group_msg(group_id, segments)
        except Exception as exc:  # noqa: BLE001
            raise RelayError(f"传话发送失败：{self._safe(exc)}") from exc
        return f"已在群 {group_id} 向成员 {target_qq} 转达。"

    def _safe(self, exc: Exception) -> str:
        return str(exc)[:200]


def parse_private_relay(text: str) -> tuple[int, int, str] | None:
    """解析主人私聊指令：/relay <群号> <目标QQ> <内容>"""

    parts = text.strip().split(maxsplit=3)
    if len(parts) < 4:
        return None
    if parts[0] not in ("/relay", "／relay", "/传话", "／传话"):
        return None
    try:
        group_id = int(parts[1])
        target = int(parts[2])
    except ValueError:
        return None
    return group_id, target, parts[3]


def parse_group_relay(
    msg: IncomingMessage, cleaned_text: str, bot_qq: int = 0
) -> tuple[int, str] | None:
    """解析群内主人指令：/relay @成员 内容 或 /传话 @成员 内容。

    目标来自消息里的 @ 段（排除机器人自身与 @全体）；不在文本里猜数字 QQ，避免误解。
    """

    text = cleaned_text.strip()
    parts = text.split(maxsplit=1)
    if not parts or parts[0] not in ("/relay", "／relay", "/传话", "／传话"):
        return None
    bot = str(bot_qq) if bot_qq else ""
    targets = [qw for qw in msg.at_targets if qw != "all" and qw != bot]
    if len(targets) != 1:
        return None
    try:
        target = int(targets[0])
    except ValueError:
        return None
    content = parts[1].strip() if len(parts) > 1 else ""
    return target, content
