import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.core.security import get_current_user, require_roles
from app.models.asset import Host
from app.models.execution import JobExecution
from app.models.script import ScriptStatus, ScriptVersion
from app.models.user import User, UserRole
from app.schemas.copilot import (
    ExecutionFailureAnalysisOut,
    FailureAnalysisRequest,
    NLWorkflowGenerateRequest,
    NLWorkflowGenerateResponse,
)
from app.schemas.llm import (
    AIAuditScriptResponse,
    AIGenerateScriptRequest,
    AIGenerateScriptResponse,
)
from app.services.ai_service import (
    analyze_execution_failure,
    audit_script_version,
    generate_context_script,
    generate_nl_workflow,
)
from app.services.audit_service import record_audit
from app.services.script_lifecycle import verify_version_integrity

router = APIRouter(prefix="/ai", tags=["ai"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


@router.post("/generate-script", response_model=AIGenerateScriptResponse)
async def ai_generate_script(
    payload: AIGenerateScriptRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> AIGenerateScriptResponse:
    host: Host | None = None
    if payload.host_id is not None:
        host = (await db.execute(select(Host).where(Host.id == payload.host_id))).scalar_one_or_none()
        if host is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="指定的上下文主机不存在")

    os_family = host.os_family if host else payload.os_family.value
    result = await generate_context_script(
        db,
        requirement=payload.requirement.strip(),
        language=payload.language.value,
        os_family=os_family,
        access_mode=payload.access_mode.value,
        host=host,
    )

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="AI_GENERATE_SCRIPT",
        resource_type="script_asset",
        resource_id=result["name"],
        env_tag=host.env_tag if host else None,
        risk_level="LOW",
        detail={
            "mode": result["mode"],
            "model_name": result["model_name"],
            "host_ci_id": host.ci_id if host else None,
            "language": result["language"],
            "has_block": result["static_scan_result"]["has_block"],
        },
        client_ip=_client_ip(request),
    )
    await db.commit()
    return AIGenerateScriptResponse(**result)


@router.post("/audit-script/{version_id}", response_model=AIAuditScriptResponse)
async def ai_audit_script(
    version_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> AIAuditScriptResponse:
    version = (
        await db.execute(
            select(ScriptVersion).options(selectinload(ScriptVersion.asset)).where(ScriptVersion.id == version_id)
        )
    ).scalar_one_or_none()
    if version is None or version.asset is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="脚本版本不存在")

    if version.status != ScriptStatus.DRAFT.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"不可变审计保护：仅 DRAFT 草稿状态允许重新生成或覆写 AI 安全审计报告，当前版本状态为 [{version.status}]",
        )

    verify_version_integrity(version)

    static_scan, report = await audit_script_version(db, asset=version.asset, version=version)
    version.static_scan_result = static_scan
    version.ai_audit_report = report

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="AI_AUDIT_SCRIPT",
        resource_type="script_version",
        resource_id=str(version.id),
        risk_level="HIGH" if report["risk_level"] in ("HIGH", "CRITICAL") else "LOW",
        detail={
            "asset_name": version.asset.name,
            "version": version.version,
            "mode": report["mode"],
            "risk_level": report["risk_level"],
            "block_count": static_scan["block_count"],
            "confirm_count": static_scan["confirm_count"],
        },
        client_ip=_client_ip(request),
    )
    await db.commit()

    return AIAuditScriptResponse(
        version_id=version.id,
        version=version.version,
        content_sha256=version.content_sha256,
        static_scan_result=static_scan,
        ai_audit_report=report,
    )


@router.post("/generate-workflow", response_model=NLWorkflowGenerateResponse)
async def ai_generate_workflow(
    payload: NLWorkflowGenerateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> NLWorkflowGenerateResponse:
    """Assemble a DRAFT DAG strictly citing verified PUBLISHED scripts and enabled MCP tools."""
    res = await generate_nl_workflow(
        db,
        requirement=payload.requirement.strip(),
        preferred_host_ids=[str(h) for h in payload.preferred_host_ids],
        include_approval_gate=payload.include_approval_gate,
    )
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="AI_GENERATE_WORKFLOW",
        resource_type="workflow_template",
        resource_id=res["suggested_name"],
        risk_level="LOW",
        detail={
            "mode": res["mode"],
            "model_name": res["model_name"],
            "node_count": len(res["dag_definition"]["nodes"]),
            "script_refs": len(res["referenced_published_scripts"]),
            "mcp_refs": len(res["referenced_mcp_tools"]),
        },
        client_ip=_client_ip(request),
    )
    await db.commit()
    return NLWorkflowGenerateResponse(**res)


@router.post("/analyze-execution-failure/{execution_id}", response_model=ExecutionFailureAnalysisOut)
async def ai_analyze_execution_failure(
    execution_id: uuid.UUID,
    request: Request,
    payload: FailureAnalysisRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ExecutionFailureAnalysisOut:
    """Read-only AI failure log clustering & root-cause report (persisted to job_executions)."""
    ex = (
        await db.execute(
            select(JobExecution).options(selectinload(JobExecution.host_tasks)).where(JobExecution.id == execution_id)
        )
    ).scalar_one_or_none()
    if ex is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="执行记录不存在")

    force = bool(payload.force_refresh) if payload else False
    analysis = await analyze_execution_failure(db, execution=ex, force_refresh=force)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="AI_FAILURE_ANALYSIS",
        resource_type="job_execution",
        resource_id=str(ex.id),
        env_tag=ex.target_env,
        risk_level="LOW",
        detail={
            "mode": analysis["mode"],
            "cluster_count": len(analysis["failure_clusters"]),
            "force_refresh": force,
        },
        client_ip=_client_ip(request),
    )
    await db.commit()
    return ExecutionFailureAnalysisOut(**analysis)
