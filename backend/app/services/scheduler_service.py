import asyncio
import html
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from croniter import croniter
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.models.asset import EnvTag, Host
from app.models.execution import (
    ExecutionHostTask,
    ExecutionStatus,
    ExecutionType,
    JobExecution,
    TriggerSource,
)
from app.models.schedule import InspectionReport, ScheduledJob, ScheduledJobType
from app.models.script import AccessMode, ScriptStatus, ScriptVersion
from app.models.user import User
from app.models.workflow import WorkflowStatus, WorkflowTemplate
from app.services.audit_service import record_audit
from app.services.chatops_service import notify_event_async
from app.services.dag_engine import validate_dag_definition
from app.services.execution_guard import (
    highest_env_tag,
    render_script_with_params,
    sanitize_input_params,
    scan_rendered_script,
)
from app.services.execution_runner import (
    register_running_task,
    run_single_script_execution,
    run_workflow_dag_execution,
)
from app.services.executor import RenderedScript, UserContext
from app.services.mcp.registry import mcp_registry
from app.services.script_lifecycle import verify_version_integrity

logger = logging.getLogger("aiops.scheduler")


def parse_and_next_cron(cron_expr: str, base_time: datetime | None = None) -> datetime:
    expr = " ".join((cron_expr or "").strip().split())
    if len(expr.split(" ")) != 5 or not croniter.is_valid(expr):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cron 表达式无效，仅支持标准 5 段格式（分 时 日 月 周，如 0 8 * * *）",
        )
    now = base_time or datetime.now(timezone.utc)
    nxt = croniter(expr, now).get_next(datetime)
    return nxt if nxt.tzinfo else nxt.replace(tzinfo=timezone.utc)


async def validate_schedule_target(
    db: AsyncSession,
    *,
    job_type: str,
    script_version_id: uuid.UUID | None,
    workflow_template_id: uuid.UUID | None,
    host_ids: list[uuid.UUID],
    actor: User | None = None,
    client_ip: str | None = None,
) -> tuple[list[Host], str, ScriptVersion | None, WorkflowTemplate | None]:
    """Enforce Redline 3:

    1. Only PUBLISHED scripts or PUBLISHED workflows may be scheduled.
    2. If target hosts include PRD, ONLY read_only scripts or pure read-only workflows are permitted.
    """
    unique_ids = list(dict.fromkeys(host_ids))
    if not unique_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请至少选择 1 台目标主机")
    hosts = list((await db.execute(select(Host).where(Host.id.in_(unique_ids)))).scalars().all())
    if len(hosts) != len(unique_ids):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="部分目标主机不存在")

    target_env = highest_env_tag([h.env_tag for h in hosts])
    has_prd = any(h.env_tag == EnvTag.PRD.value for h in hosts)

    if job_type == ScheduledJobType.SCRIPT.value:
        if script_version_id is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="脚本类型定时任务必须选择脚本版本")
        ver = (
            await db.execute(
                select(ScriptVersion)
                .options(selectinload(ScriptVersion.asset))
                .where(ScriptVersion.id == script_version_id)
            )
        ).scalar_one_or_none()
        if ver is None or ver.asset is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="指定的脚本版本不存在")
        if ver.status != ScriptStatus.PUBLISHED.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"定时任务门禁拦截：仅允许绑定已定稿（PUBLISHED）脚本版本，当前状态为 [{ver.status}]",
            )
        if has_prd and ver.asset.access_mode != AccessMode.READ_ONLY.value:
            if actor is not None:
                await record_audit(
                    db,
                    actor_id=actor.id,
                    actor_name=actor.username,
                    action="SCHEDULE_PRD_WRITE_BLOCKED",
                    resource_type="script_version",
                    resource_id=str(ver.id),
                    env_tag="PRD",
                    risk_level="HIGH",
                    detail={
                        "asset_name": ver.asset.name,
                        "version": ver.version,
                        "access_mode": ver.asset.access_mode,
                        "reason": "prd_schedule_requires_read_only",
                    },
                    client_ip=client_ip,
                )
                await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"安全红线拦截：目标主机包含 PRD 生产环境，定时任务严禁绑定写变更脚本 [{ver.asset.name}]！"
                    "PRD 定时任务仅允许绑定 read_only 只读巡检脚本。"
                ),
            )
        return hosts, target_env, ver, None

    if job_type == ScheduledJobType.WORKFLOW.value:
        if workflow_template_id is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="编排类型定时任务必须选择 DAG 编排")
        wf = (
            await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.id == workflow_template_id))
        ).scalar_one_or_none()
        if wf is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="指定的 DAG 编排不存在")
        if wf.status != WorkflowStatus.PUBLISHED.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"定时任务门禁拦截：仅允许绑定已定稿（PUBLISHED）DAG 编排，当前状态为 [{wf.status}]",
            )
        nodes, _, _ = validate_dag_definition(wf.dag_definition or {})
        write_reasons: list[str] = []
        embedded_host_ids: set[uuid.UUID] = set()
        for n in nodes:
            ntype = n.get("type")
            ndata = n.get("data") or {}
            if ntype == "APPROVAL_NODE":
                write_reasons.append(f"包含人工审批节点 {n['id']}")
            elif ntype == "SCRIPT_NODE":
                for raw_hid in ndata.get("host_ids") or []:
                    try:
                        embedded_host_ids.add(uuid.UUID(str(raw_hid)))
                    except Exception:
                        pass
                sv_id = ndata.get("script_version_id")
                if sv_id:
                    sv = (
                        await db.execute(
                            select(ScriptVersion)
                            .options(selectinload(ScriptVersion.asset))
                            .where(ScriptVersion.id == uuid.UUID(str(sv_id)))
                        )
                    ).scalar_one_or_none()
                    if sv is None or sv.status != ScriptStatus.PUBLISHED.value:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"编排节点 {n['id']} 引用的脚本未定稿",
                        )
                    if sv.asset and sv.asset.access_mode != AccessMode.READ_ONLY.value:
                        write_reasons.append(f"脚本节点 {n['id']} 为 write_change")
            elif ntype == "MCP_ACTION_NODE":
                cid_raw = ndata.get("connector_id")
                tname = str(ndata.get("tool_name") or "").strip()
                if cid_raw and tname:
                    _, tmeta = await mcp_registry.resolve_tool_permission(
                        db, connector_id=uuid.UUID(str(cid_raw)), tool_name=tname
                    )
                    if str(tmeta.get("permission_level") or "READ").upper() == "WRITE":
                        write_reasons.append(f"MCP 节点 {n['id']} ({tname}) 为 WRITE 权限")
                if str(ndata.get("target_env") or "").upper() == EnvTag.PRD.value:
                    has_prd = True

        if embedded_host_ids:
            extra_hosts = list((await db.execute(select(Host).where(Host.id.in_(embedded_host_ids)))).scalars().all())
            if any(h.env_tag == EnvTag.PRD.value for h in extra_hosts):
                has_prd = True
            target_env = highest_env_tag([h.env_tag for h in hosts + extra_hosts])

        if has_prd and write_reasons:
            if actor is not None:
                await record_audit(
                    db,
                    actor_id=actor.id,
                    actor_name=actor.username,
                    action="SCHEDULE_PRD_WRITE_BLOCKED",
                    resource_type="workflow_template",
                    resource_id=str(wf.id),
                    env_tag="PRD",
                    risk_level="HIGH",
                    detail={"workflow_name": wf.name, "reasons": write_reasons},
                    client_ip=client_ip,
                )
                await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"安全红线拦截：目标主机包含 PRD 生产环境，定时任务严禁绑定含写操作/审批卡点的编排"
                    f"（{'; '.join(write_reasons)}）"
                ),
            )
        return hosts, target_env, None, wf

    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="不支持的定时任务类型")


async def generate_inspection_report(
    db: AsyncSession,
    *,
    scheduled_job: ScheduledJob,
    execution: JobExecution,
    actor_id: uuid.UUID | None = None,
) -> InspectionReport:
    tasks = list(execution.host_tasks or [])
    total = len(tasks)
    healthy = sum(1 for t in tasks if t.status == ExecutionStatus.SUCCESS.value and t.exit_code == 0)
    unhealthy = max(0, total - healthy)
    score = int(round((healthy / total) * 100)) if total > 0 else (100 if execution.status == ExecutionStatus.SUCCESS.value else 0)

    host_items: list[dict[str, Any]] = []
    md_lines: list[str] = [
        f"# 系统健康巡检报告：{scheduled_job.name}",
        "",
        f"- **执行时间**：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC",
        f"- **目标最高环境**：`{execution.target_env}`",
        f"- **健康评分**：**{score} / 100**（通过 {healthy} / 总计 {total} 台，异常 {unhealthy} 台）",
        f"- **关联执行 ID**：`{execution.id}`",
        "",
        "## 逐机巡检明细",
        "| 主机名 | 环境 | 状态 | 退出码 | 关键输出摘要 |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for t in tasks:
        summary_raw = (t.error_message or t.stderr_log or t.stdout_log or "").strip()
        excerpt = " | ".join(line.strip() for line in summary_raw.splitlines()[:4] if line.strip())[:240]
        host_items.append(
            {
                "host_id": str(t.host_id),
                "hostname": t.host_hostname,
                "env_tag": t.host_env_tag,
                "status": t.status,
                "exit_code": t.exit_code,
                "excerpt": excerpt or "正常执行完成",
            }
        )
        safe_cell = (excerpt or "OK").replace("|", "\\|")
        md_lines.append(
            f"| `{t.host_hostname}` | `{t.host_env_tag}` | **{t.status}** | `{t.exit_code}` | {safe_cell} |"
        )

    report = InspectionReport(
        scheduled_job_id=scheduled_job.id,
        execution_id=execution.id,
        title=f"巡检报告 · {scheduled_job.name}",
        target_env=execution.target_env,
        total_hosts=total,
        healthy_hosts=healthy,
        unhealthy_hosts=unhealthy,
        health_score=score,
        summary_markdown="\n".join(md_lines),
        host_items=host_items,
        created_by=actor_id,
    )
    db.add(report)
    await db.flush()
    return report


def render_inspection_report_html(report: InspectionReport) -> str:
    rows_html = []
    for item in report.host_items or []:
        ok = item.get("status") == "SUCCESS" and item.get("exit_code") == 0
        badge_bg = "#dcfce7" if ok else "#fee2e2"
        badge_fg = "#166534" if ok else "#991b1b"
        rows_html.append(
            "<tr>"
            f"<td><code>{html.escape(str(item.get('hostname', '-')))}</code></td>"
            f"<td><span class='tag'>{html.escape(str(item.get('env_tag', '-')))}</span></td>"
            f"<td><span class='badge' style='background:{badge_bg};color:{badge_fg}'>{html.escape(str(item.get('status', '-')))}</span></td>"
            f"<td><code>{html.escape(str(item.get('exit_code', '-')))}</code></td>"
            f"<td>{html.escape(str(item.get('excerpt', '')))}</td>"
            "</tr>"
        )
    score_color = "#16a34a" if report.health_score >= 90 else ("#d97706" if report.health_score >= 60 else "#dc2626")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>{html.escape(report.title)}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; background:#f4f6f9; color:#0f172a; margin:0; padding:32px; }}
    .container {{ max-width:980px; margin:0 auto; background:#fff; border:1px solid #e2e8f0; border-radius:12px; padding:28px 32px; box-shadow:0 4px 16px rgba(15,23,42,.06); }}
    .header {{ display:flex; justify-content:space-between; align-items:center; border-bottom:1px solid #e2e8f0; padding-bottom:16px; margin-bottom:20px; }}
    .score {{ font-size:34px; font-weight:800; color:{score_color}; }}
    .kpi {{ display:grid; grid-template-columns:repeat(4,1fr); gap:12px; margin-bottom:22px; }}
    .kpi-card {{ background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:12px 14px; }}
    .kpi-label {{ font-size:12px; color:#64748b; }}
    .kpi-val {{ font-size:22px; font-weight:700; margin-top:4px; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th, td {{ border-bottom:1px solid #e2e8f0; padding:10px 12px; text-align:left; vertical-align:top; }}
    th {{ background:#f8fafc; color:#334155; font-weight:600; }}
    .badge {{ padding:2px 8px; border-radius:6px; font-weight:600; font-size:11.5px; }}
    .tag {{ padding:2px 8px; border-radius:6px; background:#eff6ff; color:#1d4ed8; font-weight:600; font-size:11.5px; }}
    code {{ background:#f1f5f9; padding:1px 5px; border-radius:4px; font-family:Consolas, monospace; }}
    .footer {{ margin-top:24px; font-size:12px; color:#64748b; text-align:right; }}
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <div>
        <h1 style="margin:0;font-size:20px;">{html.escape(report.title)}</h1>
        <div style="color:#64748b;font-size:12.5px;margin-top:6px;">
          生成时间：{report.created_at.strftime('%Y-%m-%d %H:%M:%S')} UTC · 目标环境：{html.escape(report.target_env)}
        </div>
      </div>
      <div style="text-align:right;">
        <div style="font-size:12px;color:#64748b;">健康综合评分</div>
        <div class="score">{report.health_score}</div>
      </div>
    </div>
    <div class="kpi">
      <div class="kpi-card"><div class="kpi-label">巡检主机总数</div><div class="kpi-val">{report.total_hosts}</div></div>
      <div class="kpi-card"><div class="kpi-label">健康通过主机</div><div class="kpi-val" style="color:#16a34a">{report.healthy_hosts}</div></div>
      <div class="kpi-card"><div class="kpi-label">异常主机数</div><div class="kpi-val" style="color:#dc2626">{report.unhealthy_hosts}</div></div>
      <div class="kpi-card"><div class="kpi-label">关联执行 ID</div><div class="kpi-val" style="font-size:13px;font-family:monospace">{html.escape(str(report.execution_id or '-'))}</div></div>
    </div>
    <table>
      <thead><tr><th>主机名</th><th>环境</th><th>状态</th><th>退出码</th><th>输出摘要</th></tr></thead>
      <tbody>{''.join(rows_html) if rows_html else '<tr><td colspan="5">暂无主机任务明细</td></tr>'}</tbody>
    </table>
    <div class="footer">AI Ops Hub V2.0 商业版 · 受控定时巡检自动生成</div>
  </div>
</body>
</html>"""


async def trigger_scheduled_job_now(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    job_id: uuid.UUID,
    actor: User | None = None,
    client_ip: str | None = None,
    wait_for_completion: bool = True,
) -> tuple[JobExecution, InspectionReport | None]:
    """Trigger a scheduled job immediately (re-verifying PUBLISHED & PRD read-only rules)."""
    async with session_factory() as db:
        job = (await db.execute(select(ScheduledJob).where(ScheduledJob.id == job_id))).scalar_one_or_none()
        if job is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="定时任务不存在")

        host_uuids = [uuid.UUID(str(h)) for h in (job.host_ids or [])]
        hosts, target_env, ver, wf = await validate_schedule_target(
            db,
            job_type=job.job_type,
            script_version_id=job.script_version_id,
            workflow_template_id=job.workflow_template_id,
            host_ids=host_uuids,
            actor=actor,
            client_ip=client_ip,
        )

        actor_id = actor.id if actor else job.created_by
        actor_name = actor.username if actor else "scheduler"
        actor_role = actor.role if actor else "operator"
        sanitized_params, secret_values = sanitize_input_params(job.input_params or {})

        if job.job_type == ScheduledJobType.SCRIPT.value:
            assert ver is not None and ver.asset is not None
            verify_version_integrity(ver)
            rendered_text, rendered_sha, sanitized_params, secret_values = render_script_with_params(
                content=ver.content,
                language=ver.asset.language,
                params_schema=ver.params_schema,
                raw_params=job.input_params or {},
            )
            post_scan = scan_rendered_script(rendered_text, ver.asset.language)
            if post_scan["has_block"] or post_scan["has_confirm"]:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="定时任务脚本渲染后命中 BLOCK/CONFIRM 高危指令，无人值守触发已中止",
                )
            execution = JobExecution(
                exec_type=ExecutionType.SCRIPT_SINGLE.value,
                script_version_id=ver.id,
                trigger_source=TriggerSource.SCHEDULE.value,
                target_env=target_env,
                input_params=sanitized_params,
                confirm_high_risk=False,
                timeout_sec=120,
                status=ExecutionStatus.PENDING.value,
                started_by=actor_id,
            )
            db.add(execution)
            await db.flush()
            for h in hosts:
                db.add(
                    ExecutionHostTask(
                        execution_id=execution.id,
                        node_id="main",
                        host_id=h.id,
                        host_ci_id=h.ci_id,
                        host_hostname=h.hostname,
                        host_env_tag=h.env_tag,
                        rendered_script_sha256=rendered_sha,
                        status=ExecutionStatus.PENDING.value,
                    )
                )
            rendered_obj = RenderedScript(language=ver.asset.language, content=rendered_text, sha256=rendered_sha)
        else:
            assert wf is not None
            execution = JobExecution(
                exec_type=ExecutionType.WORKFLOW_DAG.value,
                workflow_template_id=wf.id,
                trigger_source=TriggerSource.SCHEDULE.value,
                target_env=target_env,
                input_params=sanitized_params,
                confirm_high_risk=False,
                timeout_sec=180,
                status=ExecutionStatus.PENDING.value,
                node_states={
                    "_meta": {
                        "override_host_ids": [str(h.id) for h in hosts],
                        "skipped_edges": [],
                        "canary_nodes": {},
                        "launcher_id": str(actor_id or ""),
                        "launcher_username": actor_name,
                        "launcher_role": actor_role,
                    }
                },
                started_by=actor_id,
            )
            db.add(execution)
            await db.flush()
            rendered_obj = None

        now = datetime.now(timezone.utc)
        job.last_run_at = now
        job.last_execution_id = execution.id
        job.next_run_at = parse_and_next_cron(job.cron_expr, now)

        await record_audit(
            db,
            actor_id=actor_id,
            actor_name=actor_name,
            action="SCHEDULE_JOB_TRIGGERED",
            resource_type="scheduled_job",
            resource_id=str(job.id),
            env_tag=target_env,
            risk_level="LOW",
            detail={"job_name": job.name, "execution_id": str(execution.id)},
            client_ip=client_ip,
        )
        await db.commit()
        exec_id = execution.id
        is_inspection = job.is_inspection

    op_ctx = UserContext(user_id=str(actor_id or ""), username=actor_name, role=actor_role)
    if job.job_type == ScheduledJobType.SCRIPT.value:
        assert rendered_obj is not None
        coro = run_single_script_execution(
            execution_id=exec_id,
            rendered_script=rendered_obj,
            secret_values=secret_values,
            operator_ctx=op_ctx,
            session_factory=session_factory,
        )
    else:
        coro = run_workflow_dag_execution(
            execution_id=exec_id,
            operator_ctx=op_ctx,
            raw_inputs=job.input_params or {},
            override_host_ids=host_uuids,
            session_factory=session_factory,
        )

    async def _run_and_report() -> InspectionReport | None:
        await coro
        if not is_inspection:
            return None
        async with session_factory() as rdb:
            ex_row = (
                await rdb.execute(
                    select(JobExecution)
                    .options(selectinload(JobExecution.host_tasks))
                    .where(JobExecution.id == exec_id)
                )
            ).scalar_one()
            sj_row = (await rdb.execute(select(ScheduledJob).where(ScheduledJob.id == job_id))).scalar_one()
            rep = await generate_inspection_report(rdb, scheduled_job=sj_row, execution=ex_row, actor_id=actor_id)
            await rdb.commit()
            await rdb.refresh(rep)
            notify_event_async(
                session_factory,
                event_type="INSPECTION_REPORT",
                title=f"{rep.title}（评分 {rep.health_score}/100）",
                lines=[
                    f"目标环境：{rep.target_env}",
                    f"主机健康统计：通过 {rep.healthy_hosts} / 总计 {rep.total_hosts} 台（异常 {rep.unhealthy_hosts} 台）",
                ],
                link_path="/schedules",
                severity="SUCCESS" if rep.unhealthy_hosts == 0 else "WARNING",
            )
            return rep

    if wait_for_completion:
        rep = await _run_and_report()
        async with session_factory() as fdb:
            ex_final = (
                await fdb.execute(
                    select(JobExecution)
                    .options(selectinload(JobExecution.host_tasks))
                    .where(JobExecution.id == exec_id)
                )
            ).scalar_one()
        return ex_final, rep

    bg = asyncio.create_task(_run_and_report())
    register_running_task(str(exec_id), bg)
    async with session_factory() as fdb:
        ex_init = (
            await fdb.execute(
                select(JobExecution).options(selectinload(JobExecution.host_tasks)).where(JobExecution.id == exec_id)
            )
        ).scalar_one()
    return ex_init, None


async def poll_due_scheduled_jobs(session_factory: async_sessionmaker[AsyncSession]) -> int:
    now = datetime.now(timezone.utc)
    async with session_factory() as db:
        due_ids = list(
            (
                await db.execute(
                    select(ScheduledJob.id).where(
                        ScheduledJob.enabled.is_(True),
                        ScheduledJob.next_run_at.is_not(None),
                        ScheduledJob.next_run_at <= now,
                    )
                )
            )
            .scalars()
            .all()
        )
    triggered = 0
    for jid in due_ids:
        try:
            await trigger_scheduled_job_now(session_factory, job_id=jid, wait_for_completion=False)
            triggered += 1
        except Exception as exc:
            logger.warning("Scheduled job %s trigger skipped (%s)", jid, type(exc).__name__)
    return triggered


async def scheduler_loop(session_factory: async_sessionmaker[AsyncSession]) -> None:
    logger.info("Scheduled inspection loop started (poll=%ss)", settings.SCHEDULER_POLL_INTERVAL_SEC)
    await asyncio.sleep(5)
    while True:
        try:
            await poll_due_scheduled_jobs(session_factory)
        except asyncio.CancelledError:
            logger.info("Scheduler loop stopping.")
            raise
        except Exception as exc:
            logger.warning("Scheduler loop error: %s", type(exc).__name__)
        await asyncio.sleep(max(10, settings.SCHEDULER_POLL_INTERVAL_SEC))
