import asyncio
import base64
import time
import uuid
from collections.abc import Awaitable, Callable

import winrm

from app.core.config import settings
from app.services.executor.base import (
    ExecutionResult,
    HealthResult,
    LogChunk,
    RenderedScript,
    ResolvedCredential,
    TargetHost,
)


class WinRMExecutor:
    """WinRM executor for Windows Server PowerShell / Bat targets (V1 protocol implementation)."""

    def __init__(self, connect_timeout_sec: int | None = None) -> None:
        self._timeout = connect_timeout_sec or settings.SSH_CONNECT_TIMEOUT_SEC

    def _build_session(self, target: TargetHost, cred: ResolvedCredential, read_timeout: int) -> winrm.Session:
        scheme = "https" if target.port == 5986 else "http"
        endpoint = f"{scheme}://{target.ip}:{target.port}/wsman"
        return winrm.Session(
            endpoint,
            auth=(cred.username, cred.secret),
            transport="ntlm",
            server_cert_validation="ignore",
            operation_timeout_sec=max(5, read_timeout - 5),
            read_timeout_sec=max(10, read_timeout),
        )

    async def test_connection(
        self,
        target: TargetHost,
        cred: ResolvedCredential,
    ) -> HealthResult:
        start = time.perf_counter()

        def _probe_sync():
            session = self._build_session(target, cred, read_timeout=self._timeout + 5)
            return session.run_ps(
                "$env:COMPUTERNAME; (Get-CimInstance Win32_OperatingSystem).Caption"
            )

        try:
            resp = await asyncio.wait_for(asyncio.to_thread(_probe_sync), timeout=self._timeout + 6)
            elapsed = int((time.perf_counter() - start) * 1000)
            if resp.status_code == 0:
                lines = [
                    ln.strip()
                    for ln in resp.std_out.decode("utf-8", errors="replace").splitlines()
                    if ln.strip()
                ]
                return HealthResult(
                    ok=True,
                    latency_ms=elapsed,
                    remote_hostname=lines[0] if len(lines) >= 1 else None,
                    os_distro=lines[1] if len(lines) >= 2 else "Windows Server",
                    message=f"WinRM 连通正常（耗时 {elapsed}ms）",
                )
            return HealthResult(
                ok=False,
                latency_ms=elapsed,
                message=f"WinRM 探测退出码异常 ({resp.status_code})",
            )
        except TimeoutError:
            elapsed = int((time.perf_counter() - start) * 1000)
            return HealthResult(
                ok=False,
                latency_ms=elapsed,
                message=f"WinRM 连接超时（>{self._timeout}s），请检查端口 {target.port}",
            )
        except Exception as exc:
            elapsed = int((time.perf_counter() - start) * 1000)
            return HealthResult(
                ok=False,
                latency_ms=elapsed,
                message=f"WinRM 连接或认证失败（{type(exc).__name__}）",
            )

    async def execute_script(
        self,
        target: TargetHost,
        cred: ResolvedCredential,
        script: RenderedScript,
        timeout_sec: int,
        stream_callback: Callable[[LogChunk], Awaitable[None]],
    ) -> ExecutionResult:
        def _run_sync():
            session = self._build_session(target, cred, read_timeout=timeout_sec + 10)
            lang = (script.language or "powershell").lower()
            if lang == "bat":
                if "\n" not in script.content and "\r" not in script.content:
                    return session.run_cmd(script.content)
                encoded = base64.b64encode(script.content.encode("utf-8")).decode("ascii")
                tmp_name = f"aiops_{uuid.uuid4().hex[:12]}.cmd"
                ps_wrapper = (
                    f"$tmp = Join-Path $env:TEMP '{tmp_name}'; "
                    f"$bytes = [Convert]::FromBase64String('{encoded}'); "
                    f"[IO.File]::WriteAllText($tmp, [Text.Encoding]::UTF8.GetString($bytes)); "
                    "try { cmd.exe /c $tmp; $rc = $LASTEXITCODE } "
                    "finally { Remove-Item -Force -ErrorAction SilentlyContinue $tmp }; "
                    "exit $rc"
                )
                return session.run_ps(ps_wrapper)
            if lang == "python":
                encoded = base64.b64encode(script.content.encode("utf-8")).decode("ascii")
                ps_wrapper = (
                    f"$code = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}')); "
                    "$code | python -; "
                    "exit $LASTEXITCODE"
                )
                return session.run_ps(ps_wrapper)
            return session.run_ps(script.content)

        try:
            resp = await asyncio.wait_for(asyncio.to_thread(_run_sync), timeout=timeout_sec + 5)
            stdout_text = resp.std_out.decode("utf-8", errors="replace")
            stderr_text = resp.std_err.decode("utf-8", errors="replace")
            for ln in stdout_text.splitlines():
                await stream_callback(LogChunk(stream="stdout", line=ln))
            for ln in stderr_text.splitlines():
                await stream_callback(LogChunk(stream="stderr", line=ln))
            return ExecutionResult(
                exit_code=int(resp.status_code),
                stdout=stdout_text,
                stderr=stderr_text,
            )
        except TimeoutError:
            msg = f"[TIMEOUT] WinRM 脚本执行超过 {timeout_sec}s 已超时中止"
            await stream_callback(LogChunk(stream="stderr", line=msg))
            return ExecutionResult(exit_code=124, stdout="", stderr=msg)
