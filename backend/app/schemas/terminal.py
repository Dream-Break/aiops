import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TerminalTicketRequest(BaseModel):
    confirm_prd_access: bool = False


class TerminalTicketResponse(BaseModel):
    ticket: str
    expires_in: int = 60
    host_id: uuid.UUID
    hostname: str
    env_tag: str


class TerminalSessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    host_id: uuid.UUID
    host_hostname: str
    host_env_tag: str
    user_id: uuid.UUID | None = None
    username: str
    client_ip: str | None = None
    status: str
    command_count: int
    command_history: list[dict[str, Any]] = Field(default_factory=list)
    high_risk_hits: int
    started_at: datetime
    closed_at: datetime | None = None
