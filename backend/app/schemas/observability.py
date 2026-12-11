import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class UnifiedAlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    connector_id: uuid.UUID | None = None
    connector_name: str | None = None
    connection_mode: str | None = None
    source_type: str
    external_alert_id: str | None = None
    fingerprint: str
    title: str
    severity: str
    status: str
    host_ci_id: str | None = None
    matched_host_id: uuid.UUID | None = None
    hostname: str | None = None
    env_tag: str | None = None
    metric_summary: dict[str, Any]
    linked_execution_id: uuid.UUID | None = None
    linked_ticket_id: str | None = None
    fired_at: datetime
    resolved_at: datetime | None = None
    acked_by: str | None = None
    acked_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class AlertListResponse(BaseModel):
    items: list[UnifiedAlertOut]
    total: int
    page: int
    page_size: int


class AlertAckRequest(BaseModel):
    comment: str | None = Field(default="已在 AI Ops Hub 门户确认告警", max_length=500)


class MonitoringOverviewResponse(BaseModel):
    summary: dict[str, Any]
    connectors: list[dict[str, Any]]
    host_metrics: list[dict[str, Any]]
    prometheus_alerts: list[dict[str, Any]]
    recent_alerts: list[UnifiedAlertOut]


class LogSearchRequest(BaseModel):
    connector_id: uuid.UUID | None = None
    index: str | None = Field(default=None, max_length=128)
    keyword: str | None = Field(default="", max_length=256)
    level: str = Field(default="ALL", max_length=16)
    hostname: str | None = Field(default=None, max_length=128)
    minutes: int = Field(default=60, ge=5, le=10080)
    size: int = Field(default=50, ge=1, le=200)


class LogSearchResponse(BaseModel):
    connector_id: str | None = None
    connector_name: str | None = None
    connection_mode: str = "demo_mock"
    external_ui_url: str | None = None
    total: int
    hits: list[dict[str, Any]]
    buckets: list[dict[str, Any]]
    error_patterns: list[dict[str, Any]]


class CicdTriggerRequest(BaseModel):
    connector_id: uuid.UUID
    target: str = Field(..., min_length=1, max_length=256, description="GitLab project_id 或 Jenkins job_name")
    ref: str | None = Field(default="main", max_length=128)
    parameters: dict[str, Any] = Field(default_factory=dict)


class HostMetricPoint(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    host_id: uuid.UUID
    cpu_pct: float
    mem_pct: float
    disk_pct: float
    load_1m: float
    net_rx_kb: float | None = None
    net_tx_kb: float | None = None
    sampled_at: datetime


class HostMetricsSeriesResponse(BaseModel):
    host_id: uuid.UUID
    hostname: str
    env_tag: str
    os_family: str
    status: str
    window: str
    latest: HostMetricPoint | None = None
    points: list[HostMetricPoint] = Field(default_factory=list)


class TopologyNodeOut(BaseModel):
    id: str
    kind: str  # application | host | middleware
    label: str
    tier: int  # 0=app, 1=host, 2=middleware
    health_status: str  # healthy | warning | critical | offline
    env_tag: str | None = None
    host_id: uuid.UUID | None = None
    ci_id: str | None = None
    ip: str | None = None
    os_family: str | None = None
    os_distro: str | None = None
    has_credential: bool = False
    latest_metrics: dict[str, Any] | None = None
    active_alerts: list[dict[str, Any]] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


class TopologyEdgeOut(BaseModel):
    id: str
    source: str
    target: str
    label: str | None = None


class TopologyResponse(BaseModel):
    nodes: list[TopologyNodeOut]
    edges: list[TopologyEdgeOut]
    summary: dict[str, int]
    generated_at: datetime
