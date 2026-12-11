import hashlib
import posixpath
import re
import shlex
import stat
import time
from datetime import datetime, timezone
from urllib.parse import unquote

import asyncssh
from fastapi import HTTPException, status

from app.services.executor import ResolvedCredential, SSHExecutor, TargetHost

MAX_TRANSFER_FILE_BYTES = 20 * 1024 * 1024  # 20 MB hard cap
FILE_MODE_RE = re.compile(r"^0?[0-7]{3}$")


class SensitivePathBlockedError(Exception):
    """Raised when SFTP realpath resolves to a sensitive credential/system path."""

    def __init__(self, real_path: str, reason: str) -> None:
        super().__init__(reason)
        self.real_path = real_path
        self.reason = reason

_SENSITIVE_EXACT_PATHS = {
    "/etc/shadow",
    "/etc/gshadow",
    "/etc/sudoers",
    "/etc/master.passwd",
    "/etc/security/passwd",
}
_SENSITIVE_NAME_TOKENS = ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "authorized_keys")
_SENSITIVE_EXTENSIONS = (".pem", ".key", ".p12", ".pfx", ".jks", ".ppk", ".kdbx")


def validate_remote_path(raw_path: str) -> str:
    """Validate and normalize remote POSIX absolute path; hard-reject traversal and control chars."""
    candidate = (raw_path or "").strip()
    decoded = unquote(candidate)
    for val in (candidate, decoded):
        if not val or "\x00" in val or "\r" in val or "\n" in val or "\\" in val:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="远端路径非法：禁止包含空字节、换行或反斜杠",
            )
        if not val.startswith("/"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="远端路径必须为以 / 开头的 POSIX 绝对路径",
            )
        segments = val.split("/")
        if ".." in segments:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="路径穿越拦截：远端路径严禁包含 .. 相对上级目录",
            )

    normalized = posixpath.normpath(candidate)
    if normalized == "/" or not normalized.startswith("/"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="远端路径必须指向具体的目标文件路径，不可为根目录 /",
        )
    return normalized


def validate_file_mode(file_mode: str) -> str:
    mode_str = (file_mode or "0644").strip()
    if not FILE_MODE_RE.match(mode_str):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="文件权限掩码非法，仅允许 3 位八进制格式（如 0644、0755）",
        )
    return mode_str if mode_str.startswith("0") else f"0{mode_str}"


def is_sensitive_fetch_path(normalized_path: str) -> str | None:
    """Return block reason if normalized POSIX path points to credentials/private keys/shadow."""
    low = normalized_path.lower()
    if low in _SENSITIVE_EXACT_PATHS or low.startswith("/etc/sudoers.d/"):
        return f"禁止拉取系统高敏认证文件 ({normalized_path})"
    if low == "/root/.ssh" or low.startswith("/root/.ssh/") or "/.ssh/" in low:
        return f"禁止拉取 SSH 密钥目录文件 ({normalized_path})"
    if low.startswith("/proc/") and low.endswith("/environ"):
        return "禁止拉取进程环境变量凭据 (/proc/*/environ)"
    base = posixpath.basename(low)
    for tok in _SENSITIVE_NAME_TOKENS:
        if tok in base:
            return f"禁止拉取私钥或 SSH 授权文件 ({base})"
    for ext in _SENSITIVE_EXTENSIONS:
        if base.endswith(ext):
            return f"禁止拉取私钥或证书文件 ({ext})"
    return None


def is_sensitive_upload_path(normalized_path: str) -> str | None:
    """Block overwriting critical auth, sudoers, or SSH trust files via SFTP distribute."""
    low = normalized_path.lower()
    if low in _SENSITIVE_EXACT_PATHS or low == "/etc/passwd" or low.startswith("/etc/sudoers.d/"):
        return f"禁止通过文件分发覆写系统高敏认证文件 ({normalized_path})"
    if low == "/root/.ssh" or low.startswith("/root/.ssh/") or "/.ssh/" in low:
        return f"禁止通过文件分发修改 SSH 密钥与信任目录 ({normalized_path})"
    base = posixpath.basename(low)
    for tok in _SENSITIVE_NAME_TOKENS:
        if tok in base:
            return f"禁止通过文件分发覆写私钥或授权密钥文件 ({base})"
    return None


async def sftp_upload_to_host(
    *,
    target: TargetHost,
    cred: ResolvedCredential,
    remote_path: str,
    content: bytes,
    file_mode: str,
    backup_if_exists: bool,
) -> dict:
    """Upload bytes to remote Linux host via AsyncSSH SFTP with optional backup and SHA-256 verification."""
    t0 = time.perf_counter()
    ssh_exec = SSHExecutor(connect_timeout_sec=10)
    connect_kwargs = ssh_exec._build_connect_kwargs(target, cred)
    backup_path: str | None = None

    async with asyncssh.connect(**connect_kwargs) as conn:
        parent_dir = posixpath.dirname(remote_path)
        if parent_dir and parent_dir != "/":
            await conn.run(f"mkdir -p {shlex.quote(parent_dir)}", check=False, timeout=5)

        async with conn.start_sftp_client() as sftp:
            if parent_dir:
                try:
                    real_parent = await sftp.realpath(parent_dir)
                    real_target = posixpath.normpath(posixpath.join(real_parent, posixpath.basename(remote_path)))
                    sens_real = is_sensitive_upload_path(real_target)
                    if sens_real is not None:
                        raise SensitivePathBlockedError(real_target, f"软链接真实目标敏感拦截：{sens_real}")
                except SensitivePathBlockedError:
                    raise
                except Exception:
                    pass

            if backup_if_exists:
                try:
                    await sftp.stat(remote_path)
                    ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
                    cand_backup = f"{remote_path}.{ts}.bak"
                    await sftp.rename(remote_path, cand_backup)
                    backup_path = cand_backup
                except FileNotFoundError:
                    pass
                except asyncssh.SFTPFailure:
                    pass

            async with sftp.open(remote_path, "wb") as f:
                await f.write(content)
            await sftp.chmod(remote_path, int(file_mode, 8))

        quoted_path = shlex.quote(remote_path)
        sha_proc = await conn.run(f"sha256sum {quoted_path}", check=False, timeout=8)
        remote_sha = ""
        if sha_proc.exit_status == 0 and sha_proc.stdout:
            remote_sha = sha_proc.stdout.strip().split()[0]
        else:
            py_sha_proc = await conn.run(
                f"python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1], \"rb\").read()).hexdigest())' {quoted_path}",
                check=False,
                timeout=8,
            )
            if py_sha_proc.exit_status == 0 and py_sha_proc.stdout:
                remote_sha = py_sha_proc.stdout.strip().split()[0]
            else:
                shasum_proc = await conn.run(f"shasum -a 256 {quoted_path}", check=False, timeout=8)
                if shasum_proc.exit_status == 0 and shasum_proc.stdout:
                    remote_sha = shasum_proc.stdout.strip().split()[0]
                else:
                    raise RuntimeError("远端主机缺少 sha256sum/python3/shasum，无法完成远端文件 SHA-256 完整性校验")

    duration_ms = max(1, int((time.perf_counter() - t0) * 1000))
    return {
        "backup_path": backup_path,
        "remote_sha256": remote_sha,
        "duration_ms": duration_ms,
    }


async def sftp_fetch_from_host(
    *,
    target: TargetHost,
    cred: ResolvedCredential,
    remote_path: str,
) -> dict:
    """Fetch regular file <= 20MB from remote Linux host via AsyncSSH SFTP."""
    t0 = time.perf_counter()
    ssh_exec = SSHExecutor(connect_timeout_sec=10)
    connect_kwargs = ssh_exec._build_connect_kwargs(target, cred)

    async with asyncssh.connect(**connect_kwargs) as conn:
        async with conn.start_sftp_client() as sftp:
            resolved_real = await sftp.realpath(remote_path)
            norm_real = posixpath.normpath(resolved_real)
            real_sensitive = is_sensitive_fetch_path(norm_real)
            if real_sensitive is not None:
                raise SensitivePathBlockedError(norm_real, f"软链接真实目标敏感拦截：{real_sensitive}")

            attrs = await sftp.stat(norm_real)
            perms = getattr(attrs, "permissions", None)
            if perms is not None and not stat.S_ISREG(perms):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"远端路径 [{norm_real}] 不是常规文件（目录/管道/设备文件禁止拉取）",
                )
            size = int(getattr(attrs, "size", 0) or 0)
            if size > MAX_TRANSFER_FILE_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=f"远端文件大小 ({size} bytes) 超过 20MB 安全上限，拒绝拉取",
                )
            async with sftp.open(norm_real, "rb") as f:
                data = await f.read(MAX_TRANSFER_FILE_BYTES + 1)
                if len(data) > MAX_TRANSFER_FILE_BYTES:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail="远端文件实际大小超过 20MB 安全上限，已中止下载",
                    )

    duration_ms = max(1, int((time.perf_counter() - t0) * 1000))
    return {
        "content": data,
        "sha256": hashlib.sha256(data).hexdigest(),
        "duration_ms": duration_ms,
    }
