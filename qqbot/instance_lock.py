"""单实例文件锁：防止重复启动机器人导致并发写入冲突。"""

from __future__ import annotations

from pathlib import Path
import os
import sys


class InstanceLock:
    """基于操作系统文件锁的单实例保护。

    锁在进程退出时由操作系统自动释放；锁文件本身可以保留。
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        try:
            # 不要读取可能已被其他进程锁定的字节；只在空文件时补一个占位字节。
            if os.fstat(fh.fileno()).st_size == 0:
                fh.write(b"0")
                fh.flush()
            fh.seek(0)
            if sys.platform == "win32":
                import msvcrt

                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    fh.close()
                    return False
            else:
                import fcntl

                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    fh.close()
                    return False
            self._fh = fh
            return True
        except Exception:
            try:
                fh.close()
            except OSError:
                pass
            raise

    def release(self) -> None:
        fh = self._fh
        self._fh = None
        if fh is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass

    def __enter__(self) -> "InstanceLock":
        if not self.acquire():
            raise RuntimeError("已有机器人实例正在运行")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
