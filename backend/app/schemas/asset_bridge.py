import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.asset_bridge import AssetSyncTargetType, ConflictPolicy


class AssetSyncPipelineCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    source_connector_id: uuid.UUID
    target_type: AssetSyncTargetType = AssetSyncTargetType.LOCAL_HOSTS
    target_connector_id: uuid.UUID | None = None
    field_mapping: dict[str, str] = Field(
        default_factory=lambda: {
            "ci_id": "key",
            "hostname": "name",
            "ip": "ip_addr",
            "os_family": "os",
            "os_distro": "os_version",
        }
    )
    env_tag_rules: list[dict[str, Any]] = Field(
        default_factory=lambda: [
            {"match_field": "hostname", "regex": "(?i)prd|prod", "env_tag": "PRD"},
            {"match_field": "hostname", "regex": "(?i)uat", "env_tag": "UAT"},
            {"match_field": "hostname", "regex": "(?i)test|qa", "env_tag": "TEST"},
        ]
    )
    conflict_policy: ConflictPolicy = ConflictPolicy.PROTECT_PRD_DOWNGRADE
    enabled: bool = True


class AssetSyncPipelineUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    source_connector_id: uuid.UUID | None = None
    target_type: AssetSyncTargetType | None = None
    target_connector_id: uuid.UUID | None = None
    field_mapping: dict[str, str] | None = None
    env_tag_rules: list[dict[str, Any]] | None = None
    conflict_policy: ConflictPolicy | None = None
    enabled: bool | None = None


class AssetSyncPipelineOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None = None
    source_connector_id: uuid.UUID
    source_connector_name: str | None = None
    source_connector_type: str | None = None
    source_connection_mode: str | None = None
    target_type: str
    target_connector_id: uuid.UUID | None = None
    field_mapping: dict[str, Any]
    env_tag_rules: list[dict[str, Any]]
    conflict_policy: str
    enabled: bool
    last_run_at: datetime | None = None
    created_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class AssetSyncRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    pipeline_id: uuid.UUID
    pipeline_name: str | None = None
    mode: str
    status: str
    total_fetched: int
    created_count: int
    updated_count: int
    skipped_count: int
    conflict_count: int
    diff_snapshot: list[dict[str, Any]]
    error_message: str | None = None
    triggered_by: str | None = None
    started_at: datetime
    finished_at: datetime | None = None


class DiscoveryPushIngestRequest(BaseModel):
    pipeline_id: uuid.UUID | None = None
    auto_commit: bool = False
    assets: list[dict[str, Any]] = Field(..., min_length=1, max_length=500)
