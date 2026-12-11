import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.workflow import WorkflowStatus


class WorkflowCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=128, pattern=r"^[a-zA-Z0-9._-]+$")
    description: str | None = Field(default=None, max_length=512)
    dag_definition: dict[str, Any] = Field(default_factory=lambda: {"nodes": [], "edges": []})


class WorkflowUpdateRequest(BaseModel):
    description: str | None = Field(default=None, max_length=512)
    dag_definition: dict[str, Any] | None = None


class WorkflowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None = None
    version: str
    status: WorkflowStatus
    dag_definition: dict[str, Any]
    non_prod_evidence_run_id: uuid.UUID | None = None
    created_by: uuid.UUID | None = None
    published_by: uuid.UUID | None = None
    published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class WorkflowExecuteRequest(BaseModel):
    inputs: dict[str, Any] = Field(default_factory=dict)
    override_host_ids: list[uuid.UUID] | None = None
    confirm_high_risk: bool = False
    timeout_sec: int = Field(default=120, ge=5, le=1800)
    itsm_connector_id: uuid.UUID | None = None
    itsm_ticket_id: str | None = Field(default=None, max_length=64)
