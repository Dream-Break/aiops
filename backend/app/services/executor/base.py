from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class UserContext:
    user_id: str
    username: str
    role: str


@dataclass(frozen=True)
class TargetHost:
    host_id: str
    ci_id: str
    hostname: str
    ip: str
    port: int
    os_family: str
    env_tag: str


@dataclass(frozen=True)
class ResolvedCredential:
    credential_id: str
    auth_type: str  # password | ssh_key
    username: str
    secret: str

    def __repr__(self) -> str:
        return (
            f"ResolvedCredential(credential_id={self.credential_id!r}, "
            f"auth_type={self.auth_type!r}, username={self.username!r}, secret='***REDACTED***')"
        )


@dataclass(frozen=True)
class HealthResult:
    ok: bool
    latency_ms: int
    message: str
    remote_hostname: str | None = None
    os_distro: str | None = None


@dataclass(frozen=True)
class RenderedScript:
    language: str
    content: str
    sha256: str


@dataclass(frozen=True)
class LogChunk:
    stream: str  # stdout | stderr
    line: str


@dataclass(frozen=True)
class ExecutionResult:
    exit_code: int
    stdout: str
    stderr: str


class CredentialProvider(Protocol):
    """V1: LocalVaultProvider; V2: JumpServer / PAM dynamic vault."""

    async def resolve(
        self,
        credential_ref: str,
        target: TargetHost,
        operator: UserContext,
    ) -> ResolvedCredential: ...


class Executor(Protocol):
    """V1: SSHExecutor / WinRMExecutor; V2: AgentExecutor / ProxyExecutor."""

    async def test_connection(
        self,
        target: TargetHost,
        cred: ResolvedCredential,
    ) -> HealthResult: ...

    async def execute_script(
        self,
        target: TargetHost,
        cred: ResolvedCredential,
        script: RenderedScript,
        timeout_sec: int,
        stream_callback: Callable[[LogChunk], Awaitable[None]],
    ) -> ExecutionResult: ...
