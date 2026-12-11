import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

JSONBType = JSONB().with_variant(JSON(), "sqlite")


class AssetSyncTargetType(str, enum.Enum):
    LOCAL_HOSTS = "local_hosts"
    EXTERNAL_CMDB = "external_cmdb"


class ConflictPolicy(str, enum.Enum):
    PROTECT_PRD_DOWNGRADE = "protect_prd_downgrade"
    OVERWRITE_NON_PRD = "overwrite_non_prd"
    SKIP_EXISTING = "skip_existing"


class AssetSyncRunMode(str, enum.Enum):
    DRY_RUN = "dry_run"
    COMMIT = "commit"
    PUSH_INGEST = "push_ingest"


class AssetSyncRunStatus(str, enum.Enum):
    RUNNING = "RUNNING"
    PREVIEW_READY = "PREVIEW_READY"
    SUCCESS = "SUCCESS"
    PARTIAL_CONFLICT = "PARTIAL_CONFLICT"
    FAILED = "FAILED"


class AssetSyncPipeline(Base):
    __tablename__ = "asset_sync_pipelines"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_connector_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("mcp_connectors.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    target_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=AssetSyncTargetType.LOCAL_HOSTS.value
    )
    target_connector_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("mcp_connectors.id", ondelete="SET NULL"), nullable=True
    )
    field_mapping: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=dict)
    env_tag_rules: Mapped[list] = mapped_column(JSONBType, nullable=False, default=list)
    conflict_policy: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ConflictPolicy.PROTECT_PRD_DOWNGRADE.value
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    runs: Mapped[list["AssetSyncRun"]] = relationship(
        "AssetSyncRun",
        back_populates="pipeline",
        cascade="all, delete-orphan",
        order_by="AssetSyncRun.started_at.desc()",
    )


class AssetSyncRun(Base):
    __tablename__ = "asset_sync_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    pipeline_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("asset_sync_pipelines.id", ondelete="CASCADE"), nullable=False, index=True
    )
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default=AssetSyncRunMode.DRY_RUN.value)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=AssetSyncRunStatus.RUNNING.value, index=True
    )
    total_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    conflict_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    diff_snapshot: Mapped[list] = mapped_column(JSONBType, nullable=False, default=list)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    triggered_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    pipeline: Mapped[AssetSyncPipeline] = relationship("AssetSyncPipeline", back_populates="runs")
