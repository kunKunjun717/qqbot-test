"""守护进程下的工作进程：运行 OneBot 机器人，直到收到退出/重启请求。"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from .bot import QqBot
from .config import ConfigError, load_config
from .instance_lock import InstanceLock
from .logging_utils import setup_logging
from .onebot import OneBotClient
from .secrets import Secrets

logger = logging.getLogger(__name__)


async def run_worker(config_path: str | Path) -> int:
    config = load_config(config_path)
    secrets = Secrets.load(config.secrets_env_file)
    setup_logging(config.logging.level, secrets.redact)

    lock = InstanceLock(Path(config.bot.data_dir) / "bot.instance.lock")
    if not lock.acquire():
        logger.error("已有机器人实例正在运行，本实例退出。")
        print("已有机器人实例正在运行，本实例退出。", file=sys.stderr)
        return 3
    try:
        return await _run_worker_locked(config, secrets)
    finally:
        lock.release()


async def _run_worker_locked(config, secrets) -> int:
    onebot = OneBotClient(config, secrets)
    bot = QqBot.create(config, secrets, onebot)
    onebot.on_event = bot.handle_event
    onebot.on_connected = bot.on_connected

    logger.info(
        "机器人工作进程启动：主模型=%s 备用=%s 群白名单数=%d 好友白名单数=%d 全局日额度=%s 风格卡=%s",
        config.model.primary,
        config.model.fallback or "无",
        len(config.access.group_whitelist),
        len(config.access.friend_whitelist),
        config.quota.global_daily_limit if config.quota.global_daily_limit > 0 else "未配置",
        "已配置" if bot.style.is_configured() else "未配置（默认风格）",
    )

    run_task = asyncio.create_task(onebot.run_forever())
    exit_wait = asyncio.create_task(bot.exit_event.wait())
    try:
        done, _pending = await asyncio.wait(
            {run_task, exit_wait}, return_when=asyncio.FIRST_COMPLETED
        )
        code = bot.exit_code if bot.exit_code is not None else 1
        if exit_wait not in done:
            logger.error("OneBot 运行循环意外结束")
            code = 1
    finally:
        bot.close()
        onebot.stop()
        for task in (run_task, exit_wait):
            if not task.done():
                task.cancel()
        await asyncio.gather(run_task, exit_wait, return_exceptions=True)
    logger.info("机器人工作进程退出，代码=%s", code)
    return int(code)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QQ 机器人工作进程")
    parser.add_argument(
        "--config",
        default=str(Path.cwd() / "config.local.toml"),
        help="config.local.toml 路径",
    )
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run_worker(args.config))
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
