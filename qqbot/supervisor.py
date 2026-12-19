"""守护/自恢复入口：异常退出自动重启，0 表示主人明确停止（NFR-02）。"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

from .config import ConfigError, load_config
from .secrets import KEY_NAMES, Secrets


def _resolve_config(value: str | None) -> Path:
    if value:
        return Path(value).resolve()
    cwd = Path.cwd() / "config.local.toml"
    if cwd.is_file():
        return cwd.resolve()
    return (Path(__file__).resolve().parent.parent / "config.local.toml").resolve()


def check_config(config_path: Path) -> int:
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    secrets = Secrets.load(config.secrets_env_file)
    print("配置校验通过。")
    print(f"工作区：{config.workspace_root}")
    print(
        f"群白名单：{len(config.access.group_whitelist)} 个；"
        f"好友白名单：{len(config.access.friend_whitelist)} 个；"
        f"主人数量：{len(config.bot.owner_qqs)}"
    )
    print(
        f"全局每日 token 上限："
        f"{config.quota.global_daily_limit if config.quota.global_daily_limit > 0 else '未配置（禁止模型调用）'}"
    )
    print(f"风格卡：{'已配置' if config.style_card_path and config.style_card_path.is_file() else '未配置（默认风格）'}")
    for name in KEY_NAMES:
        print(f"{name}：{'已配置' if secrets.configured(name) else '未配置'}")
    print("机器人 QQ：已配置" if config.bot.qq else "机器人 QQ：未配置")
    print(f"开机自启动：{'已标记开启（需运行 scripts/install-autostart.ps1 安装任务）' if config.startup.auto_start else '关闭'}")
    if not config.quota.global_daily_limit:
        print("提示：全局每日 token 上限为 0 时，任何模型调用都不会发起；部署时请在 config.local.toml 填写。")
    return 0


def _pause_if_interactive() -> None:
    """双击运行时保留窗口，方便查看错误；非交互环境（计划任务等）不阻塞。"""

    try:
        if sys.stdin and sys.stdin.isatty():
            input("按回车键退出……")
    except (EOFError, KeyboardInterrupt, OSError):
        pass


def run_supervisor(config_path: Path) -> int:
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        _pause_if_interactive()
        return 2
    package_root = Path(__file__).resolve().parent.parent
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        str(package_root) + (os.pathsep + existing if existing else "")
    )
    child_cmd = [
        sys.executable,
        "-m",
        "qqbot.worker",
        "--config",
        str(config_path),
    ]
    restart_delay = 3.0
    print(f"守护进程启动：{config_path}")
    while True:
        try:
            proc = subprocess.Popen(child_cmd, cwd=str(config.workspace_root), env=env)
        except OSError as exc:
            print(f"无法启动工作进程：{exc}", file=sys.stderr)
            time.sleep(restart_delay)
            continue
        try:
            code = proc.wait()
        except KeyboardInterrupt:
            print("收到中断，正在停止工作进程……")
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            return 0
        if code == 0:
            print("机器人已按指令停止。")
            return 0
        if code == 3:
            print("已有机器人实例正在运行，本窗口退出。")
            return 0
        print(
            f"工作进程异常退出（代码 {code}），{restart_delay:.0f} 秒后自动重启……",
            file=sys.stderr,
        )
        try:
            time.sleep(restart_delay)
        except KeyboardInterrupt:
            return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QQ 小号机器人")
    parser.add_argument(
        "--config",
        default=None,
        help="配置文件路径（默认工作区/当前目录下的 config.local.toml）",
    )
    parser.add_argument("--check", action="store_true", help="只校验配置并显示状态")
    parser.add_argument(
        "--configure", action="store_true", help="打开本地网页快速配置（仅监听 127.0.0.1）"
    )
    parser.add_argument("--port", type=int, default=8765, help="配置网页端口（默认 8765）")
    parser.add_argument(
        "--no-open", action="store_true", help="配置网页启动后不自动打开浏览器"
    )
    parser.add_argument(
        "--once", action="store_true", help="直接运行工作进程（不启用守护重启）"
    )
    args = parser.parse_args(argv)
    config_path = _resolve_config(args.config)
    if args.configure:
        from .config_web import run_config_server

        return run_config_server(
            config_path, port=args.port, open_browser=not args.no_open
        )
    if args.check:
        return check_config(config_path)
    if args.once:
        from .worker import run_worker

        try:
            return asyncio.run(run_worker(config_path))
        except ConfigError as exc:
            print(f"配置错误：{exc}", file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            return 0
    if not config_path.is_file():
        print(f"未找到配置文件：{config_path}")
        print(
            "首次使用：自动打开本地配置页面；保存配置后关闭本窗口，"
            "再双击“启动机器人.bat”或运行 python main.py 启动机器人。"
        )
        from .config_web import run_config_server

        return run_config_server(
            config_path, port=args.port, open_browser=not args.no_open
        )
    return run_supervisor(config_path)


if __name__ == "__main__":
    raise SystemExit(main())
