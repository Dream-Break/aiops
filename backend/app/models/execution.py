import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

JSONBType = JSONB().with_variant(JSON(), "sqlite")


class ExecutionType(str, enum.Enum):
    SCRIPT_SINGLE = "script_single"
    WORKFLOW_DAG = "workflow_dag"


class TriggerSource(str, enum.Enum):
    MANUAL = "manual"
    ITSM_WEBHOOK = "itsm_webhook"
    SCHEDULE = "schedule"
    AI_CONFIRMED = "ai_confirmed"
    DEV_SANDBOX = "dev_sandbox"


class ExecutionStatus(str, enum.Enum):
    PENDING = "PENDING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"


class JobExecution(Base):
    __tablename__ = "job_executions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    exec_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ExecutionType.SCRIPT_SINGLE.value, index=True
    )
    script_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("script_versions.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    workflow_template_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("workflow_templates.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    trigger_source: Mapped[str] = mapped_column(
        String(32), nullable=False, default=TriggerSource.MANUAL.value
    )
    target_env: Mapped[str] = mapped_column(String(16), nullable=False, default="DEV", index=True)
    itsm_connector_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("itsm_connectors.id", ondelete="SET NULL"), nullable=True
    )
    itsm_ticket_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    change_gate_snapshot: Mapped[dict | None] = mapped_column(JSONBType, nullable=True)
    callback_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    input_params: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=dict)
    confirm_high_risk: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    timeout_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=120)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ExecutionStatus.PENDING.value, index=True
    )
    node_states: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=dict)
    ai_failure_analysis: Mapped[dict | None] = mapped_column(JSONBType, nullable=True)
    started_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True
    )

    host_tasks: Mapped[list["ExecutionHostTask"]] = relationship(
        "ExecutionHostTask",
        back_populates="execution",
        cascade="all, delete-orphan",
        order_by="ExecutionHostTask.created_at.asc()",
    )


class ExecutionHostTask(Base):
    __tablename__ = "execution_host_tasks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    execution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("job_executions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    node_id: Mapped[str] = mapped_column(String(64), nullable=False, default="main")
    host_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("hosts.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    host_ci_id: Mapped[str] = mapped_column(String(128), nullable=False)
    host_hostname: Mapped[str] = mapped_column(String(128), nullable=False)
    host_env_tag: Mapped[str] = mapped_column(String(16), nullable=False)
    rendered_script_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ExecutionStatus.PENDING.value, index=True
    )
    stdout_log: Mapped[str] = mapped_column(Text, nullable=False, default="")
    stderr_log: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error_message: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    outputs_json: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )

    execution: Mapped[JobExecution] = relationship("JobExecution", back_populates="host_tasks")
