import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

JSONBType = JSONB().with_variant(JSON(), "sqlite")


class ITSMConnectorType(str, enum.Enum):
    MOCK_ITSM = "mock_itsm"
    SELF_ITSM = "self_itsm"
    BMC_HELIX = "bmc_helix"
    IVANTI = "ivanti"


class ITSMTicketType(str, enum.Enum):
    CHANGE = "CHANGE"
    SERVICE_REQUEST = "SERVICE_REQUEST"
    INCIDENT = "INCIDENT"


class ITSMConnector(Base):
    __tablename__ = "itsm_connectors"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    connector_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ITSMConnectorType.MOCK_ITSM.value
    )
    base_url: Mapped[str] = mapped_column(String(512), nullable=False, default="internal://mock-itsm")
    auth_config_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    auth_config_nonce: Mapped[str | None] = mapped_column(String(64), nullable=True)
    webhook_secret_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    webhook_secret_nonce: Mapped[str | None] = mapped_column(String(64), nullable=True)
    field_mapping: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=dict)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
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


class MockITSMTicket(Base):
    __tablename__ = "mock_itsm_tickets"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    ticket_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    ticket_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ITSMTicketType.CHANGE.value
    )
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(
        String(64), nullable=False, default="SCHEDULED_FOR_IMPLEMENTATION", index=True
    )
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    related_ci_ids: Mapped[list] = mapped_column(JSONBType, nullable=False, default=list)
    worklogs: Mapped[list] = mapped_column(JSONBType, nullable=False, default=list)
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
