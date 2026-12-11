import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_id: uuid.UUID | None = None
    actor_name: str
    action: str
    resource_type: str
    resource_id: str | None = None
    env_tag: str | None = None
    risk_level: str
    detail: dict[str, Any]
    client_ip: str | None = None
    created_at: datetime


class AuditLogListResponse(BaseModel):
    items: list[AuditLogOut]
    total: int
    page: int
    page_size: int


class AuditStatsResponse(BaseModel):
    total_logs: int
    high_risk_count: int
    command_blocked_count: int
    prd_guard_count: int
    itsm_gate_count: int
