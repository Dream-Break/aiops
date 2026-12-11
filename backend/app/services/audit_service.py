import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import AuditLog

SENSITIVE_KEYS = {
    "password",
    "secret",
    "private_key",
    "ssh_key",
    "secret_ciphertext",
    "secret_nonce",
    "access_token",
    "token",
    "api_key",
}


SENSITIVE_KEY_SUBSTRINGS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "private_key",
    "ssh_key",
    "authorization",
    "cookie",
    "credential",
)


def _is_sensitive_key(key: str) -> bool:
    low = key.lower()
    if low in SENSITIVE_KEYS:
        return True
    if low.startswith("has_") or low.endswith("_count") or low.endswith("_id"):
        return False
    return any(sub in low for sub in SENSITIVE_KEY_SUBSTRINGS)


def _sanitize_detail(data: Any) -> Any:
    if isinstance(data, dict):
        cleaned: dict[str, Any] = {}
        for k, v in data.items():
            if _is_sensitive_key(str(k)):
                cleaned[k] = "***REDACTED***"
            else:
                cleaned[k] = _sanitize_detail(v)
        return cleaned
    if isinstance(data, list):
        return [_sanitize_detail(item) for item in data]
    return data


async def record_audit(
    db: AsyncSession,
    *,
    actor_id: uuid.UUID | None,
    actor_name: str,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    env_tag: str | None = None,
    risk_level: str = "LOW",
    detail: dict[str, Any] | None = None,
    client_ip: str | None = None,
) -> AuditLog:
    entry = AuditLog(
        actor_id=actor_id,
        actor_name=(actor_name or "system")[:64],
        action=(action or "UNKNOWN")[:64],
        resource_type=(resource_type or "system")[:64],
        resource_id=resource_id[:128] if resource_id is not None else None,
        env_tag=env_tag[:16] if env_tag is not None else None,
        risk_level=(risk_level or "LOW")[:16],
        detail=_sanitize_detail(detail or {}),
        client_ip=client_ip[:64] if client_ip is not None else None,
    )
    db.add(entry)
    return entry
