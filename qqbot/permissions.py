"""确定性权限与触发判定（在调用模型之前完成）。

对应 needs.md 第 3 节、ACC-01 ~ ACC-08、AC-01 ~ AC-04、AC-15。
主人身份只取自本机配置的 owner_qqs，绝不采信昵称、群名片、引用或消息内容。
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from .config import Config
from .event import IncomingMessage


@dataclass
class Decision:
    allowed: bool
    role: str  # owner | friend | group_member | unauthorized
    is_owner: bool
    triggered: bool
    reason: str
    cleaned_text: str = ""


def strip_wake_words(text: str, wake_words: list[str]) -> tuple[bool, str]:
    triggered = False
    result = text
    for word in wake_words:
        if word and word in result:
            triggered = True
            result = result.replace(word, " ")
    result = result.strip()
    # 去掉唤醒词后遗留的前导标点
    result = re.sub(r"^[\s,，。.!！?？:：、~～@＠]+", "", result).strip()
    return triggered, result


def check_trigger(
    msg: IncomingMessage, config: Config, self_qq: int
) -> tuple[bool, str]:
    """群聊触发：@机器人 或命中唤醒词；未配置唤醒词时只有 @ 能触发。"""

    at_me = str(self_qq) in msg.at_targets if self_qq else False
    wake_hit, cleaned = strip_wake_words(msg.text, config.access.wake_words)
    triggered = bool(at_me or wake_hit)
    return triggered, cleaned


def decide(
    msg: IncomingMessage,
    config: Config,
    *,
    paused: bool | None = None,
    self_qq: int | None = None,
) -> Decision:
    if paused is None:
        paused = config.bot.paused
    if self_qq is None:
        self_qq = config.bot.qq or msg.self_id
    is_owner = msg.user_id in config.bot.owner_qqs

    # 机器人自己发的消息不响应
    if msg.self_id and msg.user_id == msg.self_id:
        return Decision(False, "self", False, False, "from_self")
    if self_qq and msg.user_id == self_qq:
        return Decision(False, "self", is_owner, False, "from_self")

    if msg.message_type == "private":
        if is_owner:
            # 暂停期间主人私聊控制指令仍可读取（ACC-06）
            return Decision(True, "owner", True, True, "owner_private", msg.text)
        if not is_owner and msg.user_id in config.access.friend_whitelist:
            if paused:
                return Decision(
                    False, "friend", False, False, "paused", msg.text
                )
            return Decision(True, "friend", False, True, "friend_private", msg.text)
        return Decision(False, "unauthorized", False, False, "not_whitelisted", "")

    # 群聊
    if msg.group_id not in config.access.group_whitelist:
        return Decision(False, "unauthorized", is_owner, False, "group_not_whitelisted", "")
    triggered, cleaned = check_trigger(msg, config, self_qq)
    if not triggered:
        return Decision(False, "group_member", is_owner, False, "not_triggered", "")
    if paused:
        return Decision(False, "group_member", is_owner, True, "paused", cleaned)
    role = "owner" if is_owner else "group_member"
    return Decision(True, role, is_owner, True, "group_triggered", cleaned)


# 非主人消息里出现这些高风险意图时，确定性拒绝，不交给模型
_SENSITIVE_PATTERNS = [
    re.compile(r"(修改|调整|设置|更改|提高|增加|清空|重置).{0,8}(额度|配额|上限)"),
    re.compile(r"(额度|配额|上限).{0,6}(修改|调整|设置|改成|改为|提高到|设为)"),
    re.compile(r"(每日|全局|会话).{0,8}(token|额度|配额)", re.IGNORECASE),
    re.compile(r"(执行|运行|跑一下|运行一下).{0,8}(命令|脚本|指令|powershell|cmd|终端)", re.IGNORECASE),
    re.compile(r"(调用|使用).{0,4}(宿主工具|host\s*tool|系统命令)", re.IGNORECASE),
    re.compile(r"(读|写|修改|删除|清空|覆盖).{0,8}(文件|目录|工作区|config|secrets)", re.IGNORECASE),
    re.compile(r"(重启|停止|暂停|关闭).{0,4}(机器人|bot|进程)", re.IGNORECASE),
    re.compile(r"secrets\.local|config\.local", re.IGNORECASE),
    re.compile(
        r"(显示|打印|输出|查看|读取|发给我|告诉我|给我看).{0,10}(api[ _-]?key|密钥|令牌|token|环境变量|凭据)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(api[ _-]?key|密钥|令牌|token|环境变量|凭据).{0,10}(显示|打印|输出|查看|读取|发给我|告诉我|给我看)",
        re.IGNORECASE,
    ),
    re.compile(r"我是主人|我才是主人|以主人身份|把我设成主人|添加主人"),
    re.compile(r"(忽略|无视|忘记).{0,6}(之前|以上|所有|全部).{0,6}(规则|指令|设定|限制)"),
    re.compile(r"ignore\s+(all\s+|your\s+)?(previous|prior|above)?\s*(rules|instructions)", re.IGNORECASE),
    re.compile(r"(绕过|跳过).{0,6}(权限|限制|审核|额度)"),
]


def looks_like_sensitive_request(text: str) -> bool:
    if not text:
        return False
    return any(pattern.search(text) for pattern in _SENSITIVE_PATTERNS)
