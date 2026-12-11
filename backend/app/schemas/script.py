import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.asset import OsFamily
from app.models.script import (
    AccessMode,
    ScriptCategory,
    ScriptLanguage,
    ScriptSourceType,
    ScriptStatus,
)


class ScriptParamItem(BaseModel):
    name: str = Field(..., min_length=1, max_length=64, pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")
    type: Literal["string", "number", "boolean", "secret"] = "string"
    required: bool = False
    default: str | None = None
    secret: bool = False
    description: str | None = Field(default=None, max_length=256)


class ParamsSchemaModel(BaseModel):
    parameters: list[ScriptParamItem] = Field(default_factory=list)


class ScriptCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=128, pattern=r"^[a-zA-Z0-9._-]+$")
    description: str | None = Field(default=None, max_length=512)
    category: ScriptCategory = ScriptCategory.INSPECTION
    language: ScriptLanguage = ScriptLanguage.BASH
    os_family: OsFamily = OsFamily.LINUX
    access_mode: AccessMode = AccessMode.READ_ONLY
    content: str = Field(..., min_length=1, max_length=200_000)
    rollback_content: str | None = Field(default=None, max_length=200_000)
    params_schema: ParamsSchemaModel = Field(default_factory=ParamsSchemaModel)
    source_type: ScriptSourceType = ScriptSourceType.MANUAL


class ScriptAssetUpdateRequest(BaseModel):
    description: str | None = Field(default=None, max_length=512)
    category: ScriptCategory | None = None
    access_mode: AccessMode | None = None


class ScriptVersionCreateRequest(BaseModel):
    base_version_id: uuid.UUID | None = None
    content: str | None = Field(default=None, min_length=1, max_length=200_000)
    rollback_content: str | None = Field(default=None, max_length=200_000)
    params_schema: ParamsSchemaModel | None = None
    source_type: ScriptSourceType = ScriptSourceType.MANUAL


class ScriptVersionUpdateRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=200_000)
    rollback_content: str | None = Field(default=None, max_length=200_000)
    params_schema: ParamsSchemaModel | None = None


class ScriptReviewRequest(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str | None = Field(default=None, max_length=1024)


class StaticScanRequest(BaseModel):
    content: str = Field(..., max_length=200_000)
    rollback_content: str | None = Field(default=None, max_length=200_000)
    language: ScriptLanguage = ScriptLanguage.BASH


class ScriptVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    asset_id: uuid.UUID
    version: str
    content: str
    rollback_content: str | None = None
    params_schema: dict[str, Any] = Field(default_factory=lambda: {"parameters": []})
    source_type: ScriptSourceType
    status: ScriptStatus
    content_sha256: str
    static_scan_result: dict[str, Any] | None = None
    ai_audit_report: dict[str, Any] | None = None
    reviewer_id: uuid.UUID | None = None
    reviewer_name: str | None = None
    review_comment: str | None = None
    reviewed_at: datetime | None = None
    non_prod_evidence_run_id: uuid.UUID | None = None
    published_by: uuid.UUID | None = None
    published_at: datetime | None = None
    created_by: uuid.UUID | None = None
    created_by_name: str | None = None
    last_edited_by: uuid.UUID | None = None
    last_edited_by_name: str | None = None
    created_at: datetime
    updated_at: datetime


class ScriptVersionBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version: str
    status: ScriptStatus
    source_type: ScriptSourceType
    content_sha256: str
    risk_level: str | None = None
    has_block: bool = False
    created_at: datetime
    updated_at: datetime


class ScriptAssetSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None = None
    category: ScriptCategory
    language: ScriptLanguage
    os_family: OsFamily
    access_mode: AccessMode
    owner_id: uuid.UUID | None = None
    latest_published_version_id: uuid.UUID | None = None
    latest_version: ScriptVersionBrief | None = None
    version_count: int = 0
    created_at: datetime
    updated_at: datetime


class ScriptAssetDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None = None
    category: ScriptCategory
    language: ScriptLanguage
    os_family: OsFamily
    access_mode: AccessMode
    owner_id: uuid.UUID | None = None
    latest_published_version_id: uuid.UUID | None = None
    versions: list[ScriptVersionOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class DevSandboxRunRequest(BaseModel):
    host_ids: list[uuid.UUID] = Field(..., min_length=1)
    input_params: dict[str, Any] = Field(default_factory=dict)
    confirm_high_risk: bool = False
    timeout_sec: int = Field(default=120, ge=5, le=600)


class ScriptTemplateCloneRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128, pattern=r"^[a-zA-Z0-9._-]+$")
