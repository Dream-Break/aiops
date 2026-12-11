import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.execution import ExecutionStatus, ExecutionType, TriggerSource


class ExecutionCreateRequest(BaseModel):
    script_version_id: uuid.UUID
    host_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=100)
    input_params: dict[str, Any] = Field(default_factory=dict)
    confirm_high_risk: bool = False
    timeout_sec: int = Field(default=120, ge=5, le=1800)
    itsm_connector_id: uuid.UUID | None = None
    itsm_ticket_id: str | None = Field(default=None, max_length=64)


class ExecutionHostTaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    execution_id: uuid.UUID
    node_id: str
    host_id: uuid.UUID
    host_ci_id: str
    host_hostname: str
    host_env_tag: str
    rendered_script_sha256: str
    exit_code: int | None = None
    status: ExecutionStatus
    stdout_log: str
    stderr_log: str
    error_message: str | None = None
    outputs_json: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ExecutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    exec_type: ExecutionType
    script_version_id: uuid.UUID | None = None
    script_name: str | None = None
    script_version_label: str | None = None
    workflow_template_id: uuid.UUID | None = None
    workflow_name: str | None = None
    trigger_source: TriggerSource
    target_env: str
    itsm_connector_id: uuid.UUID | None = None
    itsm_ticket_id: str | None = None
    change_gate_snapshot: dict[str, Any] | None = None
    input_params: dict[str, Any] = Field(default_factory=dict)
    confirm_high_risk: bool
    timeout_sec: int
    status: ExecutionStatus
    node_states: dict[str, Any] = Field(default_factory=dict)
    ai_failure_analysis: dict[str, Any] | None = None
    started_by: uuid.UUID | None = None
    started_by_name: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    host_tasks: list[ExecutionHostTaskOut] = Field(default_factory=list)


class ExecutionListResponse(BaseModel):
    items: list[ExecutionOut]
    total: int
    page: int
    page_size: int


class WSTicketResponse(BaseModel):
    ticket: str
    expires_in: int = 60


class NodeApprovalRequest(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str | None = Field(default=None, max_length=1024)


class VerifyNonProdRequest(BaseModel):
    execution_id: uuid.UUID
