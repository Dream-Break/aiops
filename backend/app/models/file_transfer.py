import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

JSONBType = JSONB().with_variant(JSON(), "sqlite")


class TransferType(str, enum.Enum):
    DISTRIBUTE = "DISTRIBUTE"
    FETCH = "FETCH"


class FileTransferStatus(str, enum.Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    PARTIAL_FAILED = "PARTIAL_FAILED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"


class FileTransferJob(Base):
    """Batch SFTP file distribution or secure single-host file fetch audit job."""

    __tablename__ = "file_transfer_jobs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transfer_type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String(256), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    remote_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    file_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    backup_if_exists: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    target_env: Mapped[str] = mapped_column(String(16), nullable=False, default="DEV", index=True)
    itsm_connector_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("itsm_connectors.id", ondelete="SET NULL"), nullable=True
    )
    itsm_ticket_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    change_gate_snapshot: Mapped[dict | None] = mapped_column(JSONBType, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=FileTransferStatus.PENDING.value, index=True
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    host_tasks: Mapped[list["FileTransferHostTask"]] = relationship(
        "FileTransferHostTask",
        back_populates="job",
        cascade="all, delete-orphan",
        order_by="FileTransferHostTask.host_hostname.asc()",
    )


class FileTransferHostTask(Base):
    """Per-host SFTP transfer outcome and checksum verification record."""

    __tablename__ = "file_transfer_host_tasks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("file_transfer_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    host_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("hosts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    host_hostname: Mapped[str] = mapped_column(String(128), nullable=False)
    host_env_tag: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=FileTransferStatus.PENDING.value, index=True
    )
    backup_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    remote_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    job: Mapped[FileTransferJob] = relationship("FileTransferJob", back_populates="host_tasks")
