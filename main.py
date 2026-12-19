"""QQ 小号机器人启动入口：`python main.py`（守护模式，异常退出自动重启）。"""

from qqbot.supervisor import main

if __name__ == "__main__":
    raise SystemExit(main())
