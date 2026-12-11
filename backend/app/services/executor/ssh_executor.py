import asyncio
import time
from collections.abc import Awaitable, Callable

import asyncssh

from app.core.config import settings
from app.models.asset import AuthType
from app.services.executor.base import (
    ExecutionResult,
    HealthResult,
    LogChunk,
    RenderedScript,
    ResolvedCredential,
    TargetHost,
)

# Strictly read-only host identification probe
READONLY_PROBE_CMD = (
    "hostname && "
    "(grep -m1 '^PRETTY_NAME=' /etc/os-release 2>/dev/null | cut -d= -f2- | tr -d '\"' || uname -sr)"
)


class SSHExecutor:
    """AsyncSSH executor supporting real-time streaming stdout/stderr, timeout, and cancellation."""

    def __init__(self, connect_timeout_sec: int | None = None) -> None:
        self._timeout = connect_timeout_sec or settings.SSH_CONNECT_TIMEOUT_SEC

    def _build_connect_kwargs(self, target: TargetHost, cred: ResolvedCredential) -> dict:
        connect_kwargs: dict = {
            "host": target.ip,
            "port": target.port,
            "username": cred.username,
            "known_hosts": None,
            "connect_timeout": self._timeout,
            "login_timeout": self._timeout,
        }
        if cred.auth_type == AuthType.SSH_KEY.value:
            private_key = asyncssh.import_private_key(cred.secret)
            connect_kwargs["client_keys"] = [private_key]
            connect_kwargs["preferred_auth"] = "publickey"
        else:
            connect_kwargs["password"] = cred.secret
            connect_kwargs["client_keys"] = []
            connect_kwargs["preferred_auth"] = "password,keyboard-interactive"
        return connect_kwargs

    async def test_connection(
        self,
        target: TargetHost,
        cred: ResolvedCredential,
    ) -> HealthResult:
        start = time.perf_counter()
        try:
            connect_kwargs = self._build_connect_kwargs(target, cred)
        except Exception:
            elapsed = int((time.perf_counter() - start) * 1000)
            return HealthResult(
                ok=False,
                latency_ms=elapsed,
                message="SSH 私钥格式无效或无法解析",
            )

        try:
            async with asyncio.timeout(self._timeout + 3):
                async with asyncssh.connect(**connect_kwargs) as conn:
                    proc = await conn.run(READONLY_PROBE_CMD, check=False, timeout=5)
                    elapsed = int((time.perf_counter() - start) * 1000)
                    lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
                    remote_hostname = lines[0] if len(lines) >= 1 else None
                    os_distro = lines[1] if len(lines) >= 2 else None
                    return HealthResult(
                        ok=True,
                        latency_ms=elapsed,
                        remote_hostname=remote_hostname,
                        os_distro=os_distro,
                        message=f"SSH 连通正常（耗时 {elapsed}ms）",
                    )
        except TimeoutError:
            elapsed = int((time.perf_counter() - start) * 1000)
            return HealthResult(
                ok=False,
                latency_ms=elapsed,
                message=f"SSH 连接超时（>{self._timeout}s），请检查主机网络与端口 {target.port}",
            )
        except asyncssh.PermissionDenied:
            elapsed = int((time.perf_counter() - start) * 1000)
            return HealthResult(
                ok=False,
                latency_ms=elapsed,
                message="SSH 认证失败：用户名或凭证（密码/私钥）不正确",
            )
        except asyncssh.DisconnectError as exc:
            elapsed = int((time.perf_counter() - start) * 1000)
            return HealthResult(
                ok=False,
                latency_ms=elapsed,
                message=f"SSH 远端断开连接：{exc.reason or '连接被拒'}",
            )
        except OSError as exc:
            elapsed = int((time.perf_counter() - start) * 1000)
            return HealthResult(
                ok=False,
                latency_ms=elapsed,
                message=f"网络不可达或端口拒绝连接：{exc.strerror or type(exc).__name__}",
            )
        except Exception as exc:
            elapsed = int((time.perf_counter() - start) * 1000)
            return HealthResult(
                ok=False,
                latency_ms=elapsed,
                message=f"SSH 探测异常：{type(exc).__name__}",
            )

    async def execute_script(
        self,
        target: TargetHost,
        cred: ResolvedCredential,
        script: RenderedScript,
        timeout_sec: int,
        stream_callback: Callable[[LogChunk], Awaitable[None]],
    ) -> ExecutionResult:
        connect_kwargs = self._build_connect_kwargs(target, cred)
        # Pass script via stdin instead of remote command line so secrets never appear in /proc/<pid>/cmdline
        # and payloads are not constrained by OS ARG_MAX limits.
        remote_cmd = "python3 -" if script.language == "python" else "bash -s"

        stdout_lines: list[str] = []
        stderr_lines: list[str] = []

        async with asyncssh.connect(**connect_kwargs) as conn:
            proc = await conn.create_process(remote_cmd, encoding="utf-8", errors="replace")
            proc.stdin.write(script.content)
            proc.stdin.write_eof()

            async def _pump(stream, stream_name: str, bucket: list[str]) -> None:
                while True:
                    line = await stream.readline()
                    if not line:
                        break
                    cleaned = line.rstrip("\r\n")
                    bucket.append(cleaned)
                    await stream_callback(LogChunk(stream=stream_name, line=cleaned))

            try:
                async with asyncio.timeout(timeout_sec):
                    await asyncio.gather(
                        _pump(proc.stdout, "stdout", stdout_lines),
                        _pump(proc.stderr, "stderr", stderr_lines),
                    )
                    await proc.wait()
            except TimeoutError:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3)
                except Exception:
                    proc.kill()
                msg = f"[TIMEOUT] 脚本执行超过 {timeout_sec}s 已强制终止"
                stderr_lines.append(msg)
                await stream_callback(LogChunk(stream="stderr", line=msg))
                return ExecutionResult(
                    exit_code=124,
                    stdout="\n".join(stdout_lines),
                    stderr="\n".join(stderr_lines),
                )
            except asyncio.CancelledError:
                proc.terminate()
                raise

            return ExecutionResult(
                exit_code=proc.exit_status if proc.exit_status is not None else -1,
                stdout="\n".join(stdout_lines),
                stderr="\n".join(stderr_lines),
            )
