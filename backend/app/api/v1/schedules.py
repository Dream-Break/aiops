import uuid
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.database import get_db, get_session_factory
from app.core.security import get_current_user, require_roles
from app.models.asset import Host
from app.models.schedule import InspectionReport, ScheduledJob
from app.models.script import ScriptVersion
from app.models.user import User, UserRole
from app.models.workflow import WorkflowTemplate
from app.schemas.schedule import (
    InspectionReportOut,
    ScheduledJobCreateRequest,
    ScheduledJobOut,
    ScheduledJobUpdateRequest,
)
from app.services.audit_service import record_audit
from app.services.execution_guard import highest_env_tag, sanitize_input_params
from app.services.scheduler_service import (
    parse_and_next_cron,
    render_inspection_report_html,
    trigger_scheduled_job_now,
    validate_schedule_target,
)

router = APIRouter(tags=["schedules"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def _serialize_jobs(db: AsyncSession, jobs: list[ScheduledJob]) -> list[ScheduledJobOut]:
    if not jobs:
        return []
    sv_ids = {j.script_version_id for j in jobs if j.script_version_id}
    wf_ids = {j.workflow_template_id for j in jobs if j.workflow_template_id}
    all_hids: set[uuid.UUID] = set()
    for j in jobs:
        for hid in j.host_ids or []:
            try:
                all_hids.add(uuid.UUID(str(hid)))
            except ValueError:
                pass

    sv_map: dict[uuid.UUID, tuple[str, str]] = {}
    if sv_ids:
        for sv in (
            await db.execute(
                select(ScriptVersion).options(selectinload(ScriptVersion.asset)).where(ScriptVersion.id.in_(sv_ids))
            )
        ).scalars():
            sv_map[sv.id] = (sv.asset.name if sv.asset else "", sv.version)

    wf_map: dict[uuid.UUID, str] = {}
    if wf_ids:
        for wid, wname in (
            await db.execute(select(WorkflowTemplate.id, WorkflowTemplate.name).where(WorkflowTemplate.id.in_(wf_ids)))
        ).all():
            wf_map[wid] = wname

    h_map: dict[str, Host] = {}
    if all_hids:
        for h in (await db.execute(select(Host).where(Host.id.in_(all_hids)))).scalars():
            h_map[str(h.id)] = h

    out: list[ScheduledJobOut] = []
    for j in jobs:
        sname, sver = sv_map.get(j.script_version_id, (None, None)) if j.script_version_id else (None, None)
        h_ids_str = [str(x) for x in (j.host_ids or [])]
        matched_hosts = [h_map[x] for x in h_ids_str if x in h_map]
        out.append(
            ScheduledJobOut(
                id=j.id,
                name=j.name,
                description=j.description,
                job_type=j.job_type,
                script_version_id=j.script_version_id,
                script_name=sname,
                script_version_label=sver,
                workflow_template_id=j.workflow_template_id,
                workflow_name=wf_map.get(j.workflow_template_id) if j.workflow_template_id else None,
                host_ids=h_ids_str,
                host_names=[h.hostname for h in matched_hosts],
                target_env=highest_env_tag([h.env_tag for h in matched_hosts]),
                input_params=j.input_params or {},
                cron_expr=j.cron_expr,
                is_inspection=j.is_inspection,
                enabled=j.enabled,
                last_run_at=j.last_run_at,
                next_run_at=j.next_run_at,
                last_execution_id=j.last_execution_id,
                created_by=j.created_by,
                created_at=j.created_at,
                updated_at=j.updated_at,
            )
        )
    return out


@router.get("/schedules", response_model=list[ScheduledJobOut])
async def list_schedules(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ScheduledJobOut]:
    rows = list((await db.execute(select(ScheduledJob).order_by(ScheduledJob.created_at.desc()))).scalars().all())
    return await _serialize_jobs(db, rows)


@router.post("/schedules", response_model=ScheduledJobOut, status_code=status.HTTP_201_CREATED)
async def create_schedule(
    payload: ScheduledJobCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> ScheduledJobOut:
    dup = (await db.execute(select(ScheduledJob).where(ScheduledJob.name == payload.name.strip()))).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"定时任务名称 '{payload.name}' 已存在")

    next_run = parse_and_next_cron(payload.cron_expr)
    ip = _client_ip(request)
    hosts, target_env, _, _ = await validate_schedule_target(
        db,
        job_type=payload.job_type.value,
        script_version_id=payload.script_version_id,
        workflow_template_id=payload.workflow_template_id,
        host_ids=payload.host_ids,
        actor=current_user,
        client_ip=ip,
    )
    sanitized_params, _ = sanitize_input_params(payload.input_params)
    job = ScheduledJob(
        name=payload.name.strip(),
        description=payload.description,
        job_type=payload.job_type.value,
        script_version_id=payload.script_version_id,
        workflow_template_id=payload.workflow_template_id,
        host_ids=[str(h.id) for h in hosts],
        input_params=sanitized_params,
        cron_expr=" ".join(payload.cron_expr.strip().split()),
        is_inspection=payload.is_inspection,
        enabled=payload.enabled,
        next_run_at=next_run if payload.enabled else None,
        created_by=current_user.id,
    )
    db.add(job)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCHEDULE_JOB_CREATE",
        resource_type="scheduled_job",
        resource_id=str(job.id),
        env_tag=target_env,
        risk_level="LOW",
        detail={"name": job.name, "cron": job.cron_expr, "job_type": job.job_type},
        client_ip=ip,
    )
    await db.commit()
    await db.refresh(job)
    return (await _serialize_jobs(db, [job]))[0]


@router.patch("/schedules/{schedule_id}", response_model=ScheduledJobOut)
async def update_schedule(
    schedule_id: uuid.UUID,
    payload: ScheduledJobUpdateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> ScheduledJobOut:
    job = (await db.execute(select(ScheduledJob).where(ScheduledJob.id == schedule_id))).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="定时任务不存在")

    ip = _client_ip(request)
    new_host_ids = (
        payload.host_ids if payload.host_ids is not None else [uuid.UUID(str(x)) for x in (job.host_ids or [])]
    )
    hosts, target_env, _, _ = await validate_schedule_target(
        db,
        job_type=job.job_type,
        script_version_id=job.script_version_id,
        workflow_template_id=job.workflow_template_id,
        host_ids=new_host_ids,
        actor=current_user,
        client_ip=ip,
    )
    if payload.description is not None:
        job.description = payload.description
    if payload.host_ids is not None:
        job.host_ids = [str(h.id) for h in hosts]
    if payload.input_params is not None:
        sanitized_params, _ = sanitize_input_params(payload.input_params)
        job.input_params = sanitized_params
    if payload.cron_expr is not None:
        job.cron_expr = " ".join(payload.cron_expr.strip().split())
        job.next_run_at = parse_and_next_cron(job.cron_expr)
    if payload.is_inspection is not None:
        job.is_inspection = payload.is_inspection
    if payload.enabled is not None:
        job.enabled = payload.enabled
        job.next_run_at = parse_and_next_cron(job.cron_expr) if payload.enabled else None

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCHEDULE_JOB_UPDATE",
        resource_type="scheduled_job",
        resource_id=str(job.id),
        env_tag=target_env,
        risk_level="LOW",
        detail={"name": job.name, "enabled": job.enabled, "cron": job.cron_expr},
        client_ip=ip,
    )
    await db.commit()
    await db.refresh(job)
    return (await _serialize_jobs(db, [job]))[0]


@router.post("/schedules/{schedule_id}/toggle", response_model=ScheduledJobOut)
async def toggle_schedule(
    schedule_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> ScheduledJobOut:
    job = (await db.execute(select(ScheduledJob).where(ScheduledJob.id == schedule_id))).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="定时任务不存在")
    new_enabled = not job.enabled
    ip = _client_ip(request)
    if new_enabled:
        await validate_schedule_target(
            db,
            job_type=job.job_type,
            script_version_id=job.script_version_id,
            workflow_template_id=job.workflow_template_id,
            host_ids=[uuid.UUID(str(h)) for h in (job.host_ids or [])],
            actor=current_user,
            client_ip=ip,
        )
    job.enabled = new_enabled
    job.next_run_at = parse_and_next_cron(job.cron_expr) if job.enabled else None
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCHEDULE_JOB_TOGGLED",
        resource_type="scheduled_job",
        resource_id=str(job.id),
        risk_level="LOW",
        detail={"name": job.name, "enabled": job.enabled},
        client_ip=ip,
    )
    await db.commit()
    await db.refresh(job)
    return (await _serialize_jobs(db, [job]))[0]


@router.delete("/schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_schedule(
    schedule_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> None:
    job = (await db.execute(select(ScheduledJob).where(ScheduledJob.id == schedule_id))).scalar_one_or_none()
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="定时任务不存在")
    jname = job.name
    await db.delete(job)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCHEDULE_JOB_DELETE",
        resource_type="scheduled_job",
        resource_id=str(schedule_id),
        risk_level="MEDIUM",
        detail={"name": jname},
        client_ip=_client_ip(request),
    )
    await db.commit()


@router.post("/schedules/{schedule_id}/trigger")
async def trigger_schedule_once(
    schedule_id: uuid.UUID,
    request: Request,
    wait: bool = Query(default=True),
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict:
    execution, report = await trigger_scheduled_job_now(
        session_factory,
        job_id=schedule_id,
        actor=current_user,
        client_ip=_client_ip(request),
        wait_for_completion=wait,
    )
    return {
        "execution_id": str(execution.id),
        "status": execution.status,
        "report": InspectionReportOut.model_validate(report).model_dump(mode="json") if report else None,
    }


@router.get("/inspection-reports", response_model=list[InspectionReportOut])
async def list_inspection_reports(
    limit: int = Query(default=30, ge=1, le=100),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[InspectionReportOut]:
    rows = (
        await db.execute(select(InspectionReport).order_by(InspectionReport.created_at.desc()).limit(limit))
    ).scalars().all()
    return [InspectionReportOut.model_validate(r) for r in rows]


@router.get("/inspection-reports/{report_id}", response_model=InspectionReportOut)
async def get_inspection_report(
    report_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> InspectionReportOut:
    row = (await db.execute(select(InspectionReport).where(InspectionReport.id == report_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="巡检报告不存在")
    return InspectionReportOut.model_validate(row)


@router.get("/inspection-reports/{report_id}/export")
async def export_inspection_report(
    report_id: uuid.UUID,
    format: str = Query(default="md", pattern="^(md|html)$"),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    row = (await db.execute(select(InspectionReport).where(InspectionReport.id == report_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="巡检报告不存在")

    ts = datetime.now(timezone.utc).strftime("%Y%m%d")
    if format == "html":
        content = render_inspection_report_html(row)
        media_type = "text/html; charset=utf-8"
        filename = quote(f"inspection-report-{ts}.html")
    else:
        content = row.summary_markdown
        media_type = "text/markdown; charset=utf-8"
        filename = quote(f"inspection-report-{ts}.md")

    return Response(
        content=content.encode("utf-8"),
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )
