from datetime import datetime
from typing import Any

from pydantic import BaseModel

from app.schemas.asset import HostOut


class EnvDistributionItem(BaseModel):
    env_tag: str
    total: int
    online: int
    offline: int
    unknown: int


class MilestoneStageItem(BaseModel):
    sprint: str
    title: str
    status: str  # ready | planned
    description: str


class ExecutionTrendPoint(BaseModel):
    date: str
    total: int
    success: int
    failed: int
    success_rate: float


class DashboardSummaryResponse(BaseModel):
    total_hosts: int
    prd_hosts: int
    online_hosts: int
    offline_hosts: int
    unknown_hosts: int
    online_rate: float
    total_credentials: int
    total_users: int
    recent_audit_count: int
    env_distribution: list[EnvDistributionItem]
    recent_hosts: list[HostOut]
    milestone_stages: list[MilestoneStageItem]
    server_time: datetime
    platform_metrics_preview: dict[str, Any]
    execution_trend_7d: list[ExecutionTrendPoint] = []
    security_guard_stats: dict[str, int] = {}
    recent_activities: list[dict[str, Any]] = []
