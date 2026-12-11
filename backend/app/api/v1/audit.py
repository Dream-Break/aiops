from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import require_roles
from app.models.audit import AuditLog
from app.models.user import User, UserRole
from app.schemas.audit import AuditLogListResponse, AuditLogOut, AuditStatsResponse

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("/stats", response_model=AuditStatsResponse)
async def get_audit_stats(
    _: User = Depends(require_roles(UserRole.ADMIN, UserRole.AUDITOR, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> AuditStatsResponse:
    total = int((await db.execute(select(func.count(AuditLog.id)))).scalar_one())
    high_risk = int(
        (
            await db.execute(
                select(func.count(AuditLog.id)).where(AuditLog.risk_level.in_(["HIGH", "CRITICAL"]))
            )
        ).scalar_one()
    )
    cmd_blocked = int(
        (
            await db.execute(
                select(func.count(AuditLog.id)).where(AuditLog.action == "COMMAND_BLOCKED")
            )
        ).scalar_one()
    )
    prd_guard = int(
        (
            await db.execute(
                select(func.count(AuditLog.id)).where(
                    or_(
                        AuditLog.env_tag == "PRD",
                        AuditLog.action.in_(["EXECUTION_PRD_BLOCKED", "HOST_UPDATE_BLOCKED", "HOST_DELETE_BLOCKED"]),
                    )
                )
            )
        ).scalar_one()
    )
    itsm_gate = int(
        (
            await db.execute(
                select(func.count(AuditLog.id)).where(
                    AuditLog.action.in_(
                        ["EXECUTION_CHANGE_GATE_BLOCKED", "ITSM_CHANGE_GATE_PASSED", "ITSM_WEBHOOK_TRIGGER"]
                    )
                )
            )
        ).scalar_one()
    )
    return AuditStatsResponse(
        total_logs=total,
        high_risk_count=high_risk,
        command_blocked_count=cmd_blocked,
        prd_guard_count=prd_guard,
        itsm_gate_count=itsm_gate,
    )


@router.get("/logs", response_model=AuditLogListResponse)
async def list_audit_logs(
    action: str | None = Query(default=None, max_length=64),
    resource_type: str | None = Query(default=None, max_length=64),
    env_tag: str | None = Query(default=None, max_length=16),
    risk_level: str | None = Query(default=None, max_length=16),
    actor_name: str | None = Query(default=None, max_length=64),
    q: str | None = Query(default=None, max_length=128),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _: User = Depends(require_roles(UserRole.ADMIN, UserRole.AUDITOR, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> AuditLogListResponse:
    stmt = select(AuditLog)
    count_stmt = select(func.count(AuditLog.id))
    filters = []
    if action:
        filters.append(AuditLog.action == action)
    if resource_type:
        filters.append(AuditLog.resource_type == resource_type)
    if env_tag:
        filters.append(AuditLog.env_tag == env_tag)
    if risk_level:
        filters.append(AuditLog.risk_level == risk_level)
    if actor_name:
        filters.append(AuditLog.actor_name.ilike(f"%{actor_name.strip()}%"))
    if q and q.strip():
        pat = f"%{q.strip()}%"
        filters.append(
            or_(
                AuditLog.action.ilike(pat),
                AuditLog.actor_name.ilike(pat),
                AuditLog.resource_type.ilike(pat),
                AuditLog.resource_id.ilike(pat),
            )
        )

    for flt in filters:
        stmt = stmt.where(flt)
        count_stmt = count_stmt.where(flt)

    total = int((await db.execute(count_stmt)).scalar_one())
    rows = (
        await db.execute(stmt.order_by(AuditLog.created_at.desc()).offset((page - 1) * page_size).limit(page_size))
    ).scalars().all()
    return AuditLogListResponse(
        items=[AuditLogOut.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )
