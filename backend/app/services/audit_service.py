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


def _sanitize_detail(data: Any) -> Any:
    if isinstance(data, dict):
        cleaned: dict[str, Any] = {}
        for k, v in data.items():
            if str(k).lower() in SENSITIVE_KEYS:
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
        actor_name=actor_name,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        env_tag=env_tag,
        risk_level=risk_level,
        detail=_sanitize_detail(detail or {}),
        client_ip=client_ip,
    )
    db.add(entry)
    return entry
