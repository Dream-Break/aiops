import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

JSONBType = JSONB().with_variant(JSON(), "sqlite")


class ScriptCategory(str, enum.Enum):
    INSPECTION = "inspection"
    DIAGNOSIS = "diagnosis"
    CHANGE = "change"
    REMEDIATION = "remediation"


class ScriptLanguage(str, enum.Enum):
    BASH = "bash"
    POWERSHELL = "powershell"
    BAT = "bat"
    PYTHON = "python"


class AccessMode(str, enum.Enum):
    READ_ONLY = "read_only"
    WRITE_CHANGE = "write_change"


class ScriptSourceType(str, enum.Enum):
    AI_GENERATED = "ai_generated"
    MANUAL = "manual"
    UPLOADED = "uploaded"


class ScriptStatus(str, enum.Enum):
    DRAFT = "DRAFT"
    REVIEWING = "REVIEWING"
    REVIEW_APPROVED = "REVIEW_APPROVED"
    NON_PROD_VERIFIED = "NON_PROD_VERIFIED"
    PUBLISHED = "PUBLISHED"
    DEPRECATED = "DEPRECATED"


class ScriptAsset(Base):
    __tablename__ = "script_assets"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, default=ScriptCategory.INSPECTION.value, index=True)
    language: Mapped[str] = mapped_column(String(32), nullable=False, default=ScriptLanguage.BASH.value)
    os_family: Mapped[str] = mapped_column(String(32), nullable=False, default="linux")
    access_mode: Mapped[str] = mapped_column(String(32), nullable=False, default=AccessMode.READ_ONLY.value)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    latest_published_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    versions: Mapped[list["ScriptVersion"]] = relationship(
        "ScriptVersion",
        back_populates="asset",
        cascade="all, delete-orphan",
        order_by="ScriptVersion.created_at.desc()",
    )


class ScriptVersion(Base):
    __tablename__ = "script_versions"
    __table_args__ = (UniqueConstraint("asset_id", "version", name="uq_script_versions_asset_version"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    asset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("script_assets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    rollback_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    params_schema: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=lambda: {"parameters": []})
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default=ScriptSourceType.MANUAL.value)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=ScriptStatus.DRAFT.value, index=True)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    static_scan_result: Mapped[dict | None] = mapped_column(JSONBType, nullable=True)
    ai_audit_report: Mapped[dict | None] = mapped_column(JSONBType, nullable=True)
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    review_comment: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    non_prod_evidence_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    published_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    last_edited_by: Mapped[uuid.UUID | None] = mapped_column(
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

    asset: Mapped[ScriptAsset] = relationship("ScriptAsset", back_populates="versions")
