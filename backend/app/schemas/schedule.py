import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.schedule import ScheduledJobType


class ScheduledJobCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    job_type: ScheduledJobType = ScheduledJobType.SCRIPT
    script_version_id: uuid.UUID | None = None
    workflow_template_id: uuid.UUID | None = None
    host_ids: list[uuid.UUID] = Field(..., min_length=1)
    input_params: dict[str, Any] = Field(default_factory=dict)
    cron_expr: str = Field(..., min_length=9, max_length=64, description="标准 5 段 Cron 表达式")
    is_inspection: bool = True
    enabled: bool = True


class ScheduledJobUpdateRequest(BaseModel):
    description: str | None = Field(default=None, max_length=512)
    host_ids: list[uuid.UUID] | None = Field(default=None, min_length=1)
    input_params: dict[str, Any] | None = None
    cron_expr: str | None = Field(default=None, min_length=9, max_length=64)
    is_inspection: bool | None = None
    enabled: bool | None = None


class ScheduledJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None = None
    job_type: str
    script_version_id: uuid.UUID | None = None
    script_name: str | None = None
    script_version_label: str | None = None
    workflow_template_id: uuid.UUID | None = None
    workflow_name: str | None = None
    host_ids: list[str] = Field(default_factory=list)
    host_names: list[str] = Field(default_factory=list)
    target_env: str = "DEV"
    input_params: dict[str, Any] = Field(default_factory=dict)
    cron_expr: str
    is_inspection: bool
    enabled: bool
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None
    last_execution_id: uuid.UUID | None = None
    created_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class InspectionReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    scheduled_job_id: uuid.UUID | None = None
    execution_id: uuid.UUID | None = None
    title: str
    target_env: str
    total_hosts: int
    healthy_hosts: int
    unhealthy_hosts: int
    health_score: int
    summary_markdown: str
    host_items: list[dict[str, Any]] = Field(default_factory=list)
    created_by: uuid.UUID | None = None
    created_at: datetime
