"""主人私聊宿主工具：工作区文件、命令、网络请求（HOST-01 ~ HOST-08）。

- 只读操作（列目录、读文件、取公开网页、搜索）直接执行。
- 执行命令、写/删文件、上传本机数据、重启/停止机器人、改额度由 bot 走二次确认。
- 所有文件操作限制在配置的工作区根目录内；敏感配置/密钥文件禁止读取与外传。
- 命令以当前 Windows 用户权限运行，不自动提权。
- 输出统一脱敏后才会发回主人私聊。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable
import asyncio
import shutil

import httpx

from .config import Config


class HostToolError(Exception):
    pass


@dataclass
class PreparedOperation:
    label: str
    summary: str
    irreversible: bool
    run: Callable[[], Awaitable[str]]


class HostTools:
    def __init__(self, config: Config, secrets, *, transport: httpx.AsyncBaseTransport | None = None):
        self.config = config
        self.secrets = secrets
        self.root = Path(config.host_tools.workspace_root).resolve()
        self._transport = transport
        self._protected_paths = {
            Path(config.secrets_env_file).resolve(),
            Path(config.source_path).resolve(),
        }
        self._max_upload_bytes = 10 * 1024 * 1024

    # ---------- 工具 ----------
    def redact(self, text: str) -> str:
        return self.secrets.redact(text)

    def _truncate(self, text: str, limit: int = 8000) -> str:
        text = self.redact(text)
        if len(text) > limit:
            return text[:limit] + f"\n...(已截断，共 {len(text)} 字符)"
        return text

    def _is_protected(self, path: Path) -> bool:
        if path in self._protected_paths:
            return True
        name = path.name.lower()
        if name == "config.local.toml":
            return True
        if name.startswith("secrets.") and name.endswith(".env"):
            return True
        return False

    def resolve(self, path_str: str) -> Path:
        text = (path_str or ".").strip().strip('"')
        p = Path(text)
        if not p.is_absolute():
            p = self.root / p
        resolved = p.resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise HostToolError("路径超出工作区范围，已拒绝")
        return resolved

    def _rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    # ---------- 只读操作 ----------
    def list_dir(self, path_str: str = ".") -> str:
        path = self.resolve(path_str)
        if not path.exists():
            raise HostToolError("目录不存在")
        if not path.is_dir():
            raise HostToolError("目标不是目录")
        lines = []
        try:
            items = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError as exc:
            raise HostToolError(f"无法读取目录：{exc}") from exc
        for item in items[:200]:
            if item.is_dir():
                lines.append(f"[目录] {item.name}/")
            else:
                try:
                    size = item.stat().st_size
                except OSError:
                    size = 0
                lines.append(f"[文件] {item.name} ({size} 字节)")
        if not lines:
            return "（空目录）"
        suffix = "" if len(items) <= 200 else f"\n...（共 {len(items)} 项，仅显示前 200 项）"
        return self._truncate("\n".join(lines) + suffix)

    def read_file(self, path_str: str) -> str:
        path = self.resolve(path_str)
        if self._is_protected(path):
            raise HostToolError("该文件属于敏感配置/密钥，禁止通过宿主工具读取")
        if not path.exists():
            raise HostToolError("文件不存在")
        if not path.is_file():
            raise HostToolError("目标不是文件")
        try:
            if path.stat().st_size > 2 * 1024 * 1024:
                raise HostToolError("文件过大（上限 2MB）")
            raw = path.read_bytes()
        except OSError as exc:
            raise HostToolError(f"读取失败：{exc}") from exc
        if b"\x00" in raw[:1024]:
            raise HostToolError("这是二进制文件，不支持直接读取")
        return self._truncate(raw.decode("utf-8", errors="replace"))

    async def fetch_url(self, url: str) -> str:
        if not url.startswith(("http://", "https://")):
            raise HostToolError("只支持 http:// 或 https:// 地址")
        try:
            async with httpx.AsyncClient(
                timeout=15.0, transport=self._transport, follow_redirects=True
            ) as client:
                response = await client.get(url)
            text = response.text or ""
            return self._truncate(
                f"HTTP {response.status_code}\n{text[:8000]}", limit=8000
            )
        except httpx.HTTPError as exc:
            raise HostToolError(f"网络请求失败：{self.redact(str(exc))[:300]}") from exc

    # ---------- 高风险操作：返回待确认对象 ----------
    def prepare_write(self, path_str: str, content: str) -> PreparedOperation:
        path = self.resolve(path_str)
        if self._is_protected(path):
            raise HostToolError("该文件属于敏感配置/密钥，禁止通过宿主工具写入")
        if hasattr(self.secrets, "contains_secret") and self.secrets.contains_secret(content):
            raise HostToolError("内容疑似包含 API key/密钥，禁止通过 QQ 写入；请在本机直接编辑配置文件")
        if path == self.root:
            raise HostToolError("不能把工作区根目录当文件写入")
        existed = path.exists()
        old_size = path.stat().st_size if path.is_file() else 0
        if existed and path.is_dir():
            raise HostToolError("目标是目录，无法写入文件")
        rel = self._rel(path)
        summary = (
            f"将{'覆盖' if existed else '创建'}文件：{rel}\n"
            f"原大小：{old_size} 字节；新内容：{len(content)} 字符\n"
            f"影响：修改工作区文件，{'原内容会被覆盖且不可恢复' if existed else '新增文件'}。"
        )

        async def run() -> str:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            return f"已写入文件：{rel}（{len(content)} 字符）"

        return PreparedOperation(
            label="写入工作区文件",
            summary=summary,
            irreversible=True,
            run=run,
        )

    def prepare_delete(self, path_str: str) -> PreparedOperation:
        path = self.resolve(path_str)
        if path == self.root:
            raise HostToolError("拒绝删除整个工作区根目录")
        if self._is_protected(path):
            raise HostToolError("该文件属于敏感配置/密钥，禁止通过宿主工具删除")
        if not path.exists():
            raise HostToolError("目标不存在")
        is_dir = path.is_dir()
        rel = self._rel(path)
        summary = (
            f"将删除{'目录（含其中全部内容）' if is_dir else '文件'}：{rel}\n"
            "影响：删除后不可恢复。"
        )

        async def run() -> str:
            if is_dir:
                shutil.rmtree(path)
            else:
                path.unlink()
            return f"已删除：{rel}"

        return PreparedOperation(
            label="删除工作区内容",
            summary=summary,
            irreversible=True,
            run=run,
        )

    def prepare_exec(self, command: str) -> PreparedOperation:
        command = command.strip()
        if not command:
            raise HostToolError("命令不能为空")
        summary = (
            f"将在工作区 {self.root} 执行本机命令：\n{command}\n"
            "影响：以当前 Windows 用户权限运行，可能修改文件或系统状态，"
            "产生的结果可能不可逆；不会自动提权。"
        )

        async def run() -> str:
            proc = await asyncio.create_subprocess_shell(
                command,
                cwd=str(self.root),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                output, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
                return "命令执行超时（60 秒），已终止进程。"
            text = self._decode_output(output)
            code = proc.returncode
            return self._truncate(f"退出码：{code}\n{text}", limit=4000)

        return PreparedOperation(
            label="执行本机命令",
            summary=summary,
            irreversible=True,
            run=run,
        )

    def prepare_upload(self, url: str, path_str: str) -> PreparedOperation:
        if not url.startswith(("http://", "https://")):
            raise HostToolError("只支持 http:// 或 https:// 地址")
        path = self.resolve(path_str)
        if self._is_protected(path):
            raise HostToolError("该文件属于敏感配置/密钥，禁止外传")
        if not path.is_file():
            raise HostToolError("找不到要上传的文件")
        size = path.stat().st_size
        if size > self._max_upload_bytes:
            raise HostToolError("文件过大（上限 10MB）")
        rel = self._rel(path)
        summary = (
            f"将把本机文件上传到：{url}\n文件：{rel}（{size} 字节）\n"
            "影响：文件内容会发送给外部服务，发送后无法撤回。"
        )

        async def run() -> str:
            data = path.read_bytes()
            for value in self.secrets.values.values():
                if value and len(value) >= 4 and value.encode("utf-8") in data:
                    raise HostToolError("文件内容包含已配置的密钥，拒绝外传")
            if hasattr(self.secrets, "contains_secret"):
                try:
                    decoded = data.decode("utf-8", errors="ignore")
                except Exception:  # noqa: BLE001
                    decoded = ""
                if decoded and self.secrets.contains_secret(decoded):
                    raise HostToolError("文件内容疑似包含密钥，拒绝外传")
            try:
                async with httpx.AsyncClient(
                    timeout=30.0, transport=self._transport, follow_redirects=False
                ) as client:
                    response = await client.post(
                        url,
                        content=data,
                        headers={"Content-Type": "application/octet-stream"},
                    )
                body = self._truncate(response.text or "", limit=500)
                return f"上传完成，HTTP {response.status_code}\n{body}"
            except httpx.HTTPError as exc:
                raise HostToolError(f"上传失败：{self.redact(str(exc))[:300]}") from exc

        return PreparedOperation(
            label="联网上传本机数据",
            summary=summary,
            irreversible=True,
            run=run,
        )

    @staticmethod
    def _decode_output(raw: bytes | None) -> str:
        if not raw:
            return ""
        for encoding in ("utf-8", "gbk", "cp936"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")
