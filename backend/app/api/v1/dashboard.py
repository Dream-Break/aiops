from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.asset import Credential, EnvTag, Host, HostStatus
from app.models.asset_bridge import AssetSyncPipeline
from app.models.audit import AuditLog
from app.models.copilot import AIChatSession
from app.models.execution import ExecutionStatus, JobExecution
from app.models.mcp import AlertStatus, MCPConnector, UnifiedAlert
from app.models.script import ScriptAsset, ScriptStatus, ScriptVersion
from app.models.user import User, UserRole
from app.models.workflow import WorkflowTemplate
from app.schemas.asset import HostOut
from app.schemas.dashboard import (
    DashboardSummaryResponse,
    EnvDistributionItem,
    ExecutionTrendPoint,
    MilestoneStageItem,
)

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/summary", response_model=DashboardSummaryResponse)
async def get_dashboard_summary(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DashboardSummaryResponse:
    hosts = list(
        (await db.execute(select(Host).options(selectinload(Host.credential)).order_by(Host.created_at.desc())))
        .scalars()
        .all()
    )
    total_hosts = len(hosts)
    prd_hosts = sum(1 for h in hosts if h.env_tag == EnvTag.PRD.value)
    online_hosts = sum(1 for h in hosts if h.status == HostStatus.ONLINE.value)
    offline_hosts = sum(1 for h in hosts if h.status == HostStatus.OFFLINE.value)
    unknown_hosts = sum(1 for h in hosts if h.status == HostStatus.UNKNOWN.value)
    online_rate = round((online_hosts / total_hosts) * 100, 1) if total_hosts > 0 else 0.0

    env_order = [EnvTag.PRD.value, EnvTag.UAT.value, EnvTag.TEST.value, EnvTag.DEV.value]
    env_distribution: list[EnvDistributionItem] = []
    for env in env_order:
        env_hosts = [h for h in hosts if h.env_tag == env]
        env_distribution.append(
            EnvDistributionItem(
                env_tag=env,
                total=len(env_hosts),
                online=sum(1 for h in env_hosts if h.status == HostStatus.ONLINE.value),
                offline=sum(1 for h in env_hosts if h.status == HostStatus.OFFLINE.value),
                unknown=sum(1 for h in env_hosts if h.status == HostStatus.UNKNOWN.value),
            )
        )

    total_credentials = int((await db.execute(select(func.count(Credential.id)))).scalar_one())
    total_users = int((await db.execute(select(func.count(User.id)))).scalar_one())
    recent_audit_count = int((await db.execute(select(func.count(AuditLog.id)))).scalar_one())
    total_scripts = int((await db.execute(select(func.count(ScriptAsset.id)))).scalar_one())
    reviewing_scripts = int(
        (await db.execute(select(func.count(ScriptVersion.id)).where(ScriptVersion.status == ScriptStatus.REVIEWING.value)))
        .scalar_one()
    )
    published_scripts = int(
        (await db.execute(select(func.count(ScriptVersion.id)).where(ScriptVersion.status == ScriptStatus.PUBLISHED.value)))
        .scalar_one()
    )
    active_workflows = int((await db.execute(select(func.count(WorkflowTemplate.id)))).scalar_one())
    total_executions = int((await db.execute(select(func.count(JobExecution.id)))).scalar_one())
    blocked_commands = int(
        (await db.execute(select(func.count(AuditLog.id)).where(AuditLog.action == "COMMAND_BLOCKED"))).scalar_one()
    )
    mcp_connectors_count = int((await db.execute(select(func.count(MCPConnector.id)))).scalar_one())
    firing_alerts_count = int(
        (await db.execute(select(func.count(UnifiedAlert.id)).where(UnifiedAlert.status == AlertStatus.FIRING.value))).scalar_one()
    )
    asset_pipelines_count = int((await db.execute(select(func.count(AssetSyncPipeline.id)))).scalar_one())
    copilot_sessions_count = int((await db.execute(select(func.count(AIChatSession.id)))).scalar_one())
    ai_failure_analyses_count = int(
        (await db.execute(select(func.count(JobExecution.id)).where(JobExecution.ai_failure_analysis.is_not(None)))).scalar_one()
    )

    # 7-day execution trend based on real job_executions
    now_utc = datetime.now(timezone.utc)
    start_day = (now_utc - timedelta(days=6)).date()
    start_dt = datetime(start_day.year, start_day.month, start_day.day, tzinfo=timezone.utc)
    recent_execs = (
        await db.execute(
            select(JobExecution.created_at, JobExecution.status).where(JobExecution.created_at >= start_dt)
        )
    ).all()
    day_buckets: dict[str, dict[str, int]] = {}
    for offset in range(7):
        d_str = (start_day + timedelta(days=offset)).isoformat()
        day_buckets[d_str] = {"total": 0, "success": 0, "failed": 0}
    for created_at, exec_status in recent_execs:
        if created_at is None:
            continue
        d_key = created_at.astimezone(timezone.utc).date().isoformat() if created_at.tzinfo else created_at.date().isoformat()
        if d_key not in day_buckets:
            continue
        day_buckets[d_key]["total"] += 1
        if exec_status == ExecutionStatus.SUCCESS.value:
            day_buckets[d_key]["success"] += 1
        elif exec_status in (ExecutionStatus.FAILED.value, ExecutionStatus.BLOCKED.value):
            day_buckets[d_key]["failed"] += 1

    execution_trend_7d: list[ExecutionTrendPoint] = []
    for d_key, cnt in day_buckets.items():
        tot = cnt["total"]
        rate = round((cnt["success"] / tot) * 100, 1) if tot > 0 else 0.0
        execution_trend_7d.append(
            ExecutionTrendPoint(
                date=d_key,
                total=tot,
                success=cnt["success"],
                failed=cnt["failed"],
                success_rate=rate,
            )
        )

    # Security guardrails & alert distribution stats
    guard_actions = [
        "COMMAND_BLOCKED",
        "EXECUTION_CHANGE_GATE_BLOCKED",
        "FILE_DISTRIBUTE_CHANGE_GATE_BLOCKED",
        "EXECUTION_PRD_BLOCKED",
        "SCRIPT_SANDBOX_ENV_BLOCKED",
        "SCHEDULE_PRD_WRITE_BLOCKED",
        "FILE_FETCH_SENSITIVE_BLOCKED",
        "TERMINAL_HIGH_RISK_COMMAND",
    ]
    guard_rows = (
        await db.execute(
            select(AuditLog.action, func.count(AuditLog.id))
            .where(AuditLog.action.in_(guard_actions))
            .group_by(AuditLog.action)
        )
    ).all()
    guard_counts = {act: int(cnt) for act, cnt in guard_rows}
    security_guard_stats = {
        "blocked_commands": guard_counts.get("COMMAND_BLOCKED", 0),
        "change_gate_blocked": guard_counts.get("EXECUTION_CHANGE_GATE_BLOCKED", 0)
        + guard_counts.get("FILE_DISTRIBUTE_CHANGE_GATE_BLOCKED", 0),
        "prd_isolation_blocked": guard_counts.get("EXECUTION_PRD_BLOCKED", 0)
        + guard_counts.get("SCRIPT_SANDBOX_ENV_BLOCKED", 0)
        + guard_counts.get("SCHEDULE_PRD_WRITE_BLOCKED", 0),
        "sensitive_fetch_blocked": guard_counts.get("FILE_FETCH_SENSITIVE_BLOCKED", 0),
        "terminal_high_risk": guard_counts.get("TERMINAL_HIGH_RISK_COMMAND", 0),
        "firing_alerts": firing_alerts_count,
    }

    recent_activities: list[dict] = []
    if current_user.role in (UserRole.ADMIN.value, UserRole.AUDITOR.value, UserRole.REVIEWER.value):
        recent_audit_rows = list(
            (await db.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(10))).scalars().all()
        )
        recent_activities = [
            {
                "id": str(a.id),
                "actor_name": a.actor_name,
                "action": a.action,
                "resource_type": a.resource_type,
                "env_tag": a.env_tag,
                "risk_level": a.risk_level,
                "created_at": a.created_at.isoformat(),
            }
            for a in recent_audit_rows
        ]

    milestone_stages = [
        MilestoneStageItem(
            sprint="Sprint 1",
            title="底座与资产凭证库",
            status="ready",
            description="RBAC 权限隔离、AES-256-GCM 凭证库、主机资产环境标签与 AsyncSSH 连通性探测已就绪",
        ),
        MilestoneStageItem(
            sprint="Sprint 2",
            title="脚本治理与 AI 安全审计",
            status="ready",
            description="脚本不可变版本状态机、Monaco 编辑器、上下文脚本生成、高危静态扫描与 AI 审计已就绪",
        ),
        MilestoneStageItem(
            sprint="Sprint 3",
            title="受控执行引擎与非生产实测",
            status="ready",
            description="AsyncSSH/WinRM 流式执行、渲染后高危硬拦截、WebSocket 实时终端与非生产实测定稿已就绪",
        ),
        MilestoneStageItem(
            sprint="Sprint 4",
            title="DAG 编排与 ITSM 双向闭环",
            status="ready",
            description="React Flow 可视化编排、变更窗口门禁校验、Webhook 自动触发与全量审计中心已就绪",
        ),
        MilestoneStageItem(
            sprint="Sprint 5",
            title="MCP 底座与统一可观测门户",
            status="ready",
            description="6 大双模适配器、Custom MCP 接入、统一监控告警/日志检索/CI-CD 聚合门户已就绪",
        ),
        MilestoneStageItem(
            sprint="Sprint 6",
            title="资产同步桥梁与灰度回滚编排",
            status="ready",
            description="BMC Discovery/Zabbix 资产 ETL（PRD 防降级）、DAG 灰度分批、AUTO_ROLLBACK 与 MCP 节点已就绪",
        ),
        MilestoneStageItem(
            sprint="Sprint 7",
            title="AI 副驾驶与 V1.0 离线交付",
            status="ready",
            description="物理只读全局 AI 排障助手、NL 零幻觉组装 DAG、批量报错聚类归因与双架构离线交付包已就绪",
        ),
        MilestoneStageItem(
            sprint="V2.0-A",
            title="商业视觉与实战运维套件",
            status="ready",
            description="离线 ECharts 大屏/波形/拓扑、真实靶机采样、SSE 流式 AI 排障、WebSSH、SFTP、定时巡检与 25+ 模板已就绪",
        ),
    ]

    return DashboardSummaryResponse(
        total_hosts=total_hosts,
        prd_hosts=prd_hosts,
        online_hosts=online_hosts,
        offline_hosts=offline_hosts,
        unknown_hosts=unknown_hosts,
        online_rate=online_rate,
        total_credentials=total_credentials,
        total_users=total_users,
        recent_audit_count=recent_audit_count,
        env_distribution=env_distribution,
        recent_hosts=[HostOut.model_validate(h) for h in hosts[:8]],
        milestone_stages=milestone_stages,
        server_time=datetime.now(timezone.utc),
        platform_metrics_preview={
            "total_scripts": total_scripts,
            "reviewing_scripts": reviewing_scripts,
            "published_scripts": published_scripts,
            "active_workflows": active_workflows,
            "total_executions": total_executions,
            "blocked_high_risk_commands": blocked_commands,
            "mcp_connectors": mcp_connectors_count,
            "firing_alerts": firing_alerts_count,
            "asset_sync_pipelines": asset_pipelines_count,
            "ai_chat_sessions": copilot_sessions_count,
            "ai_failure_analyses": ai_failure_analyses_count,
        },
        execution_trend_7d=execution_trend_7d,
        security_guard_stats=security_guard_stats,
        recent_activities=recent_activities,
    )
