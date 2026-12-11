import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class FileTransferHostTaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    job_id: uuid.UUID
    host_id: uuid.UUID
    host_hostname: str
    host_env_tag: str
    status: str
    backup_path: str | None = None
    remote_sha256: str | None = None
    duration_ms: int | None = None
    error_message: str | None = None
    finished_at: datetime | None = None


class FileTransferJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    transfer_type: str
    filename: str
    file_size_bytes: int
    file_sha256: str
    remote_path: str
    file_mode: str | None = None
    backup_if_exists: bool
    target_env: str
    itsm_connector_id: uuid.UUID | None = None
    itsm_ticket_id: str | None = None
    change_gate_snapshot: dict[str, Any] | None = None
    status: str
    created_by: uuid.UUID | None = None
    created_at: datetime
    finished_at: datetime | None = None
    host_tasks: list[FileTransferHostTaskOut] = Field(default_factory=list)


class FileFetchRequest(BaseModel):
    host_id: uuid.UUID
    remote_path: str = Field(..., min_length=2, max_length=1024)
