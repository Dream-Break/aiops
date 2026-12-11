import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

JSONBType = JSONB().with_variant(JSON(), "sqlite")


class MCPConnectorCategory(str, enum.Enum):
    MONITORING = "monitoring"
    LOGGING = "logging"
    CICD = "cicd"
    DISCOVERY = "discovery"
    CMDB = "cmdb"
    CUSTOM_MCP = "custom_mcp"


class MCPConnectorType(str, enum.Enum):
    ZABBIX = "zabbix"
    PROMETHEUS = "prometheus"
    ELASTICSEARCH = "elasticsearch"
    GITLAB = "gitlab"
    JENKINS = "jenkins"
    BMC_DISCOVERY = "bmc_discovery"
    EXTERNAL_CMDB = "external_cmdb"
    CUSTOM_MCP_HTTP = "custom_mcp_http"


class ConnectionMode(str, enum.Enum):
    LIVE = "live"
    DEMO_MOCK = "demo_mock"


class MCPHealthStatus(str, enum.Enum):
    OK = "ok"
    ERROR = "error"
    UNKNOWN = "unknown"


class AlertSeverity(str, enum.Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    WARNING = "WARNING"
    INFO = "INFO"


class AlertStatus(str, enum.Enum):
    FIRING = "FIRING"
    ACKED = "ACKED"
    RESOLVED = "RESOLVED"


class MCPConnector(Base):
    __tablename__ = "mcp_connectors"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    connector_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    connection_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ConnectionMode.LIVE.value
    )
    base_url: Mapped[str] = mapped_column(String(512), nullable=False)
    external_ui_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    auth_config_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    auth_config_nonce: Mapped[str | None] = mapped_column(String(64), nullable=True)
    webhook_secret_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    webhook_secret_nonce: Mapped[str | None] = mapped_column(String(64), nullable=True)
    extra_config: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_health_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=MCPHealthStatus.UNKNOWN.value
    )
    last_health_message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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


class UnifiedAlert(Base):
    __tablename__ = "unified_alerts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    connector_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("mcp_connectors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default="webhook", index=True)
    external_alert_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    severity: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AlertSeverity.WARNING.value, index=True
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AlertStatus.FIRING.value, index=True
    )
    host_ci_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    hostname: Mapped[str | None] = mapped_column(String(128), nullable=True)
    env_tag: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    metric_summary: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=dict)
    raw_payload: Mapped[dict] = mapped_column(JSONBType, nullable=False, default=dict)
    linked_execution_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    linked_ticket_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    fired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acked_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    acked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
