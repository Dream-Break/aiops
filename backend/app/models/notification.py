import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

JSONBType = JSONB().with_variant(JSON(), "sqlite")


class NotificationChannelType(str, enum.Enum):
    FEISHU = "feishu"
    WECOM = "wecom"
    DINGTALK = "dingtalk"
    GENERIC_WEBHOOK = "generic_webhook"


class NotificationLogStatus(str, enum.Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    DEMO_SIMULATED = "DEMO_SIMULATED"


class NotificationChannel(Base):
    """Encrypted ChatOps webhook channel (Feishu / WeCom / DingTalk / Generic)."""

    __tablename__ = "notification_channels"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    channel_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=NotificationChannelType.FEISHU.value
    )
    connection_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="live")
    webhook_url_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    webhook_url_nonce: Mapped[str] = mapped_column(String(64), nullable=False)
    webhook_url_masked: Mapped[str] = mapped_column(String(256), nullable=False)
    sign_secret_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    sign_secret_nonce: Mapped[str | None] = mapped_column(String(64), nullable=True)
    subscribed_events: Mapped[list] = mapped_column(JSONBType, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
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


class NotificationLog(Base):
    """Audit trail of ChatOps notification card deliveries."""

    __tablename__ = "notification_logs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    channel_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("notification_channels.id", ondelete="SET NULL"), nullable=True, index=True
    )
    channel_name: Mapped[str] = mapped_column(String(128), nullable=False)
    channel_type: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=NotificationLogStatus.SUCCESS.value, index=True
    )
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    payload_preview: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True
    )
