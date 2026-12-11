import asyncio
import copy
import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from app.core.database import get_db, get_session_factory
from app.core.redis import create_pubsub_redis
from app.core.security import get_current_user, require_roles
from app.models.asset import EnvTag, Host
from app.models.execution import (
    ExecutionHostTask,
    ExecutionStatus,
    ExecutionType,
    JobExecution,
    TriggerSource,
)
from app.models.script import AccessMode, ScriptStatus, ScriptVersion
from app.models.user import User, UserRole
from app.models.workflow import WorkflowTemplate
from app.schemas.execution import (
    ExecutionCreateRequest,
    ExecutionHostTaskOut,
    ExecutionListResponse,
    ExecutionOut,
    NodeApprovalRequest,
    WSTicketResponse,
)
from app.services.audit_service import record_audit
from app.services.chatops_service import notify_event_async
from app.services.execution_guard import (
    highest_env_tag,
    render_script_with_params,
    scan_rendered_script,
)
from app.services.execution_runner import (
    cancel_running_execution,
    consume_ws_ticket,
    issue_ws_ticket,
    load_execution_raw_inputs,
    publish_execution_event,
    register_running_task,
    run_single_script_execution,
    run_workflow_dag_execution,
    subscribe_local,
    unsubscribe_local,
)
from app.services.executor import RenderedScript, UserContext
from app.services.itsm_adapter import verify_change_gate
from app.services.script_lifecycle import verify_version_integrity

router = APIRouter(prefix="/executions", tags=["executions"])
ws_router = APIRouter(tags=["executions-ws"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def _serialize_executions(db: AsyncSession, executions: list[JobExecution]) -> list[ExecutionOut]:
    if not executions:
        return []
    sv_ids = {e.script_version_id for e in executions if e.script_version_id}
    wf_ids = {e.workflow_template_id for e in executions if e.workflow_template_id}
    u_ids = {e.started_by for e in executions if e.started_by}

    sv_map: dict[uuid.UUID, tuple[str, str]] = {}
    if sv_ids:
        sv_rows = (
            await db.execute(
                select(ScriptVersion).options(selectinload(ScriptVersion.asset)).where(ScriptVersion.id.in_(sv_ids))
            )
        ).scalars().all()
        for sv in sv_rows:
            sv_map[sv.id] = (sv.asset.name if sv.asset else "", sv.version)

    wf_map: dict[uuid.UUID, str] = {}
    if wf_ids:
        wf_rows = (
            await db.execute(select(WorkflowTemplate.id, WorkflowTemplate.name).where(WorkflowTemplate.id.in_(wf_ids)))
        ).all()
        wf_map = {wid: wname for wid, wname in wf_rows}

    u_map: dict[uuid.UUID, str] = {}
    if u_ids:
        u_rows = (await db.execute(select(User.id, User.display_name, User.username).where(User.id.in_(u_ids)))).all()
        u_map = {uid: f"{dname} ({uname})" for uid, dname, uname in u_rows}

    result: list[ExecutionOut] = []
    for e in executions:
        sname, sver = sv_map.get(e.script_version_id, (None, None)) if e.script_version_id else (None, None)
        result.append(
            ExecutionOut(
                id=e.id,
                exec_type=e.exec_type,
                script_version_id=e.script_version_id,
                script_name=sname,
                script_version_label=sver,
                workflow_template_id=e.workflow_template_id,
                workflow_name=wf_map.get(e.workflow_template_id) if e.workflow_template_id else None,
                trigger_source=e.trigger_source,
                target_env=e.target_env,
                itsm_connector_id=e.itsm_connector_id,
                itsm_ticket_id=e.itsm_ticket_id,
                change_gate_snapshot=e.change_gate_snapshot,
                input_params=e.input_params or {},
                confirm_high_risk=e.confirm_high_risk,
                timeout_sec=e.timeout_sec,
                status=e.status,
                node_states=e.node_states or {},
                ai_failure_analysis=e.ai_failure_analysis,
                started_by=e.started_by,
                started_by_name=u_map.get(e.started_by) if e.started_by else None,
                started_at=e.started_at,
                finished_at=e.finished_at,
                created_at=e.created_at,
                host_tasks=[ExecutionHostTaskOut.model_validate(t) for t in (e.host_tasks or [])],
            )
        )
    return result


@router.get("", response_model=ExecutionListResponse)
async def list_executions(
    status_filter: ExecutionStatus | None = Query(default=None, alias="status"),
    target_env: str | None = Query(default=None),
    exec_type: ExecutionType | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ExecutionListResponse:
    stmt = select(JobExecution).options(selectinload(JobExecution.host_tasks))
    count_stmt = select(func.count(JobExecution.id))

    if status_filter is not None:
        stmt = stmt.where(JobExecution.status == status_filter.value)
        count_stmt = count_stmt.where(JobExecution.status == status_filter.value)
    if target_env:
        stmt = stmt.where(JobExecution.target_env == target_env)
        count_stmt = count_stmt.where(JobExecution.target_env == target_env)
    if exec_type is not None:
        stmt = stmt.where(JobExecution.exec_type == exec_type.value)
        count_stmt = count_stmt.where(JobExecution.exec_type == exec_type.value)

    total = int((await db.execute(count_stmt)).scalar_one())
    rows = list(
        (
            await db.execute(
                stmt.order_by(JobExecution.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    return ExecutionListResponse(
        items=await _serialize_executions(db, rows),
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{execution_id}", response_model=ExecutionOut)
async def get_execution(
    execution_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ExecutionOut:
    ex = (
        await db.execute(
            select(JobExecution).options(selectinload(JobExecution.host_tasks)).where(JobExecution.id == execution_id)
        )
    ).scalar_one_or_none()
    if ex is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="执行记录不存在")
    return (await _serialize_executions(db, [ex]))[0]


@router.post("", response_model=ExecutionOut, status_code=status.HTTP_201_CREATED)
async def create_script_execution(
    payload: ExecutionCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> ExecutionOut:
    """Create and launch a controlled single-script execution with full env/ITSM/command_guard checks."""
    ver = (
        await db.execute(
            select(ScriptVersion)
            .options(selectinload(ScriptVersion.asset))
            .where(ScriptVersion.id == payload.script_version_id)
        )
    ).scalar_one_or_none()
    if ver is None or ver.asset is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标脚本版本不存在")

    asset = ver.asset
    verify_version_integrity(ver)

    # 1. Script lifecycle status guard
    if ver.status in (ScriptStatus.DRAFT.value, ScriptStatus.REVIEWING.value, ScriptStatus.DEPRECATED.value):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"状态机硬拦截：脚本版本 {ver.version} 状态为 [{ver.status}]，严禁下发执行（须先通过人工评审）",
        )

    # 2. Load target hosts & compute highest env
    unique_host_ids = list(dict.fromkeys(payload.host_ids))
    hosts = list((await db.execute(select(Host).where(Host.id.in_(unique_host_ids)))).scalars().all())
    if len(hosts) != len(unique_host_ids):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="部分目标主机不存在")

    target_env = highest_env_tag([h.env_tag for h in hosts])
    prd_hosts = [h for h in hosts if h.env_tag == EnvTag.PRD.value]

    # 3. Environment hard isolation (Plan A + Sprint 4 ITSM Change Window Gate)
    if prd_hosts and ver.status != ScriptStatus.PUBLISHED.value:
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="EXECUTION_PRD_BLOCKED",
            resource_type="script_version",
            resource_id=str(ver.id),
            env_tag="PRD",
            risk_level="HIGH",
            detail={
                "asset_name": asset.name,
                "version": ver.version,
                "status": ver.status,
                "prd_hosts": [h.hostname for h in prd_hosts],
                "reason": "non_published_script_forbidden_on_prd",
            },
            client_ip=_client_ip(request),
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"环境硬隔离拦截：脚本 {asset.name} ({ver.version}) 当前状态为 [{ver.status}]，"
                "未定稿脚本严禁下发至 PRD 生产主机！请先在 DEV/TEST/UAT 主机实测并定稿为 PUBLISHED。"
            ),
        )

    gate_snapshot = None
    if prd_hosts and asset.access_mode == AccessMode.WRITE_CHANGE.value:
        gate = await verify_change_gate(
            db,
            connector_id=payload.itsm_connector_id,
            ticket_no=payload.itsm_ticket_id,
            target_ci_ids=[h.ci_id for h in prd_hosts],
        )
        gate_snapshot = gate
        if not gate["passed"]:
            await record_audit(
                db,
                actor_id=current_user.id,
                actor_name=current_user.username,
                action="EXECUTION_CHANGE_GATE_BLOCKED",
                resource_type="script_version",
                resource_id=str(ver.id),
                env_tag="PRD",
                risk_level="HIGH",
                detail={
                    "asset_name": asset.name,
                    "version": ver.version,
                    "ticket_id": payload.itsm_ticket_id,
                    "gate": gate,
                },
                client_ip=_client_ip(request),
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"生产变更门禁拦截：{gate['reject_reason']}",
            )
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="ITSM_CHANGE_GATE_PASSED",
            resource_type="script_version",
            resource_id=str(ver.id),
            env_tag="PRD",
            risk_level="MEDIUM",
            detail={"asset_name": asset.name, "ticket_id": payload.itsm_ticket_id, "gate": gate},
            client_ip=_client_ip(request),
        )

    # 4. Safe param rendering & post-render secondary command_guard scan
    rendered_text, rendered_sha, sanitized_params, secret_values = render_script_with_params(
        content=ver.content,
        language=asset.language,
        params_schema=ver.params_schema,
        raw_params=payload.input_params,
    )
    post_scan = scan_rendered_script(rendered_text, asset.language)
    if post_scan["has_block"]:
        # Persist BLOCKED execution record + CRITICAL audit log; NEVER execute over SSH/WinRM
        blocked_exec = JobExecution(
            exec_type=ExecutionType.SCRIPT_SINGLE.value,
            script_version_id=ver.id,
            trigger_source=TriggerSource.MANUAL.value,
            target_env=target_env,
            itsm_connector_id=payload.itsm_connector_id,
            itsm_ticket_id=payload.itsm_ticket_id,
            change_gate_snapshot=gate_snapshot,
            input_params=sanitized_params,
            confirm_high_risk=payload.confirm_high_risk,
            timeout_sec=payload.timeout_sec,
            status=ExecutionStatus.BLOCKED.value,
            started_by=current_user.id,
            started_at=datetime.now(timezone.utc),
            finished_at=datetime.now(timezone.utc),
        )
        db.add(blocked_exec)
        await db.flush()
        for h in hosts:
            db.add(
                ExecutionHostTask(
                    execution_id=blocked_exec.id,
                    node_id="main",
                    host_id=h.id,
                    host_ci_id=h.ci_id,
                    host_hostname=h.hostname,
                    host_env_tag=h.env_tag,
                    rendered_script_sha256=rendered_sha,
                    status=ExecutionStatus.BLOCKED.value,
                    error_message="渲染后命中 BLOCK 级高危命令，执行引擎已熔断阻断",
                    finished_at=datetime.now(timezone.utc),
                )
            )
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="COMMAND_BLOCKED",
            resource_type="job_execution",
            resource_id=str(blocked_exec.id),
            env_tag=target_env,
            risk_level="CRITICAL",
            detail={
                "asset_name": asset.name,
                "version": ver.version,
                "block_count": post_scan["block_count"],
                "rule_ids": [f["rule_id"] for f in post_scan["findings"] if f["level"] == "BLOCK"],
            },
            client_ip=_client_ip(request),
        )
        await db.commit()
        notify_event_async(
            session_factory,
            event_type="COMMAND_BLOCKED",
            title=f"脚本 [{asset.name}] 渲染后命中高危命令被拦截",
            lines=[
                f"操作人：{current_user.username}",
                f"目标环境：{target_env}",
                f"命中 BLOCK 规则：{', '.join(f['rule_id'] for f in post_scan['findings'] if f['level'] == 'BLOCK')}",
            ],
            link_path=f"/executions?executionId={blocked_exec.id}",
            severity="CRITICAL",
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"渲染后高危命令硬拦截（COMMAND_BLOCKED）：最终渲染脚本命中 {post_scan['block_count']} 条 "
                f"BLOCK 级禁用指令，已阻断下发并留存阻断记录 {blocked_exec.id}"
            ),
        )

    if post_scan["has_confirm"] and not payload.confirm_high_risk:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"渲染后命中 {post_scan['confirm_count']} 条 CONFIRM 级高风险指令，"
                "请确认风险后勾选「高风险二次确认」再下发执行"
            ),
        )

    # 5. Create execution & host tasks, then start async streaming runner
    execution = JobExecution(
        exec_type=ExecutionType.SCRIPT_SINGLE.value,
        script_version_id=ver.id,
        trigger_source=TriggerSource.MANUAL.value,
        target_env=target_env,
        itsm_connector_id=payload.itsm_connector_id,
        itsm_ticket_id=payload.itsm_ticket_id,
        change_gate_snapshot=gate_snapshot,
        input_params=sanitized_params,
        confirm_high_risk=payload.confirm_high_risk,
        timeout_sec=payload.timeout_sec,
        status=ExecutionStatus.PENDING.value,
        started_by=current_user.id,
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

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="EXECUTION_START",
        resource_type="job_execution",
        resource_id=str(execution.id),
        env_tag=target_env,
        risk_level="HIGH" if target_env == "PRD" else "LOW",
        detail={
            "asset_name": asset.name,
            "version": ver.version,
            "host_count": len(hosts),
            "target_env": target_env,
            "itsm_ticket_id": payload.itsm_ticket_id,
        },
        client_ip=_client_ip(request),
    )
    await db.commit()

    refreshed = (
        await db.execute(
            select(JobExecution).options(selectinload(JobExecution.host_tasks)).where(JobExecution.id == execution.id)
        )
    ).scalar_one()

    rendered_obj = RenderedScript(language=asset.language, content=rendered_text, sha256=rendered_sha)
    bg_task = asyncio.create_task(
        run_single_script_execution(
            execution_id=execution.id,
            rendered_script=rendered_obj,
            secret_values=secret_values,
            operator_ctx=UserContext(
                user_id=str(current_user.id), username=current_user.username, role=current_user.role
            ),
            session_factory=session_factory,
        )
    )
    register_running_task(str(execution.id), bg_task)

    return (await _serialize_executions(db, [refreshed]))[0]


@router.post("/{execution_id}/cancel")
async def cancel_execution(
    execution_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    ex = (await db.execute(select(JobExecution).where(JobExecution.id == execution_id))).scalar_one_or_none()
    if ex is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="执行记录不存在")
    if ex.status in (ExecutionStatus.SUCCESS.value, ExecutionStatus.FAILED.value, ExecutionStatus.BLOCKED.value, ExecutionStatus.CANCELLED.value):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"作业已处于终态 [{ex.status}]，无法取消")

    cancelled_live = await cancel_running_execution(str(execution_id))
    if not cancelled_live:
        ex.status = ExecutionStatus.CANCELLED.value
        ex.finished_at = datetime.now(timezone.utc)
        await publish_execution_event(str(execution_id), {"type": "execution_finished", "status": "CANCELLED"})

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="EXECUTION_CANCEL",
        resource_type="job_execution",
        resource_id=str(execution_id),
        env_tag=ex.target_env,
        risk_level="MEDIUM",
        client_ip=_client_ip(request),
    )
    await db.commit()
    return {"execution_id": str(execution_id), "status": "CANCELLED"}


@router.post("/{execution_id}/nodes/{node_id}/approve", response_model=ExecutionOut)
async def approve_dag_node(
    execution_id: uuid.UUID,
    node_id: str,
    payload: NodeApprovalRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> ExecutionOut:
    """Approve or reject a suspended APPROVAL_NODE inside a WAITING_APPROVAL DAG execution."""
    ex = (
        await db.execute(
            select(JobExecution).options(selectinload(JobExecution.host_tasks)).where(JobExecution.id == execution_id)
        )
    ).scalar_one_or_none()
    if ex is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="执行记录不存在")
    if ex.status != ExecutionStatus.WAITING_APPROVAL.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"作业当前状态为 [{ex.status}]，未处于人工审批挂起状态",
        )

    states = copy.deepcopy(ex.node_states or {})
    node_st = states.get(node_id)
    if not node_st or node_st.get("status") != ExecutionStatus.WAITING_APPROVAL.value:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"节点 {node_id} 未处于待审批状态")

    now_iso = datetime.now(timezone.utc).isoformat()
    is_canary_gate = node_st.get("waiting_reason") == "canary_gate"
    if payload.decision == "approve":
        if is_canary_gate:
            meta = dict(states.get("_meta") or {})
            canary_nodes = dict(meta.get("canary_nodes") or {})
            c_state = dict(canary_nodes.get(node_id) or {})
            next_idx = int(c_state.get("current_batch_index", 0)) + 1
            c_state["current_batch_index"] = next_idx
            canary_nodes[node_id] = c_state
            meta["canary_nodes"] = canary_nodes
            states["_meta"] = meta
            if isinstance(node_st.get("canary"), dict):
                node_st["canary"]["current_batch_index"] = next_idx
            node_st["status"] = ExecutionStatus.PENDING.value
            node_st["waiting_reason"] = None
            node_st["approved_by"] = current_user.username
            node_st["comment"] = payload.comment or "灰度下一批放行"
            node_st["approved_at"] = now_iso
            action = "DAG_CANARY_BATCH_APPROVED"
        else:
            node_st["status"] = ExecutionStatus.SUCCESS.value
            node_st["approved_by"] = current_user.username
            node_st["comment"] = payload.comment or "审批通过"
            node_st["approved_at"] = now_iso
            action = "DAG_NODE_APPROVED"
        states[node_id] = node_st
        ex.node_states = states
        flag_modified(ex, "node_states")
        ex.status = ExecutionStatus.RUNNING.value
    else:
        node_st["status"] = ExecutionStatus.FAILED.value
        node_st["waiting_reason"] = None
        node_st["approved_by"] = current_user.username
        node_st["comment"] = payload.comment or ("灰度分批中止" if is_canary_gate else "人工审批驳回")
        node_st["approved_at"] = now_iso
        states[node_id] = node_st
        ex.node_states = states
        flag_modified(ex, "node_states")
        ex.status = ExecutionStatus.CANCELLED.value
        ex.finished_at = datetime.now(timezone.utc)
        action = "DAG_CANARY_BATCH_REJECTED" if is_canary_gate else "DAG_NODE_REJECTED"

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action=action,
        resource_type="job_execution",
        resource_id=str(execution_id),
        env_tag=ex.target_env,
        risk_level="MEDIUM",
        detail={"node_id": node_id, "decision": payload.decision, "comment": payload.comment},
        client_ip=_client_ip(request),
    )
    await db.commit()

    if payload.decision == "approve":
        meta = states.get("_meta") or {}
        meta_override = meta.get("override_host_ids") or []
        restored_override_ids = [uuid.UUID(str(h)) for h in meta_override] if meta_override else None
        launcher_id = str(meta.get("launcher_id") or "")
        launcher_username = str(meta.get("launcher_username") or current_user.username)
        launcher_role = str(meta.get("launcher_role") or current_user.role)
        restored_inputs = await load_execution_raw_inputs(str(ex.id))
        bg_task = asyncio.create_task(
            run_workflow_dag_execution(
                execution_id=ex.id,
                operator_ctx=UserContext(
                    user_id=launcher_id, username=launcher_username, role=launcher_role
                ),
                raw_inputs=restored_inputs if restored_inputs is not None else (ex.input_params or {}),
                override_host_ids=restored_override_ids,
                session_factory=session_factory,
            )
        )
        register_running_task(str(ex.id), bg_task)
    else:
        await publish_execution_event(
            str(ex.id),
            {"type": "execution_finished", "status": ExecutionStatus.CANCELLED.value, "node_states": states},
        )

    refreshed = (
        await db.execute(
            select(JobExecution).options(selectinload(JobExecution.host_tasks)).where(JobExecution.id == execution_id)
        )
    ).scalar_one()
    return (await _serialize_executions(db, [refreshed]))[0]


@router.post("/{execution_id}/ws-ticket", response_model=WSTicketResponse)
async def create_ws_ticket(
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WSTicketResponse:
    ex = (await db.execute(select(JobExecution.id).where(JobExecution.id == execution_id))).scalar_one_or_none()
    if ex is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="执行记录不存在")
    ticket = await issue_ws_ticket(str(execution_id), str(current_user.id))
    return WSTicketResponse(ticket=ticket, expires_in=60)


@ws_router.websocket("/ws/v1/executions/{execution_id}")
async def execution_log_websocket(
    websocket: WebSocket,
    execution_id: str,
    ticket: str = Query(default=""),
) -> None:
    ticket_data = await consume_ws_ticket(ticket, execution_id)
    if ticket_data is None:
        await websocket.close(code=4401, reason="Invalid or expired WS ticket")
        return

    await websocket.accept()
    try:
        exec_uuid = uuid.UUID(execution_id)
    except ValueError:
        await websocket.close(code=4400, reason="Invalid execution_id")
        return

    # 1. Replay current persisted snapshot first (seamless reconnect support)
    session_factory = get_session_factory()
    async with session_factory() as db:
        ex = (
            await db.execute(
                select(JobExecution).options(selectinload(JobExecution.host_tasks)).where(JobExecution.id == exec_uuid)
            )
        ).scalar_one_or_none()
        if ex is None:
            await websocket.close(code=4404, reason="Execution not found")
            return
        snapshot = {
            "type": "snapshot",
            "status": ex.status,
            "node_states": ex.node_states or {},
            "tasks": [
                {
                    "task_id": str(t.id),
                    "node_id": t.node_id,
                    "host_id": str(t.host_id),
                    "hostname": t.host_hostname,
                    "env_tag": t.host_env_tag,
                    "status": t.status,
                    "exit_code": t.exit_code,
                    "stdout_log": t.stdout_log,
                    "stderr_log": t.stderr_log,
                    "error_message": t.error_message,
                }
                for t in ex.host_tasks
            ],
        }
        already_terminal = ex.status in (
            ExecutionStatus.SUCCESS.value,
            ExecutionStatus.FAILED.value,
            ExecutionStatus.BLOCKED.value,
            ExecutionStatus.CANCELLED.value,
        )

    await websocket.send_text(json.dumps(snapshot, ensure_ascii=False))
    if already_terminal:
        await websocket.close(code=1000)
        return

    # 2. Stream live events via dedicated Pub/Sub Redis client (no read timeout), fallback to local queue
    local_q: asyncio.Queue | None = None
    pubsub = None
    pubsub_client = None
    redis_task: asyncio.Task | None = None
    try:
        try:
            pubsub_client = create_pubsub_redis()
            pubsub = pubsub_client.pubsub()
            await pubsub.subscribe(f"exec:events:{execution_id}")

            async def _redis_reader() -> None:
                assert pubsub is not None
                async for msg in pubsub.listen():
                    if msg.get("type") == "message":
                        data_str = msg.get("data")
                        if isinstance(data_str, bytes):
                            data_str = data_str.decode("utf-8", errors="replace")
                        await websocket.send_text(str(data_str))
                        try:
                            parsed = json.loads(str(data_str))
                            if parsed.get("type") == "execution_finished":
                                break
                        except Exception:
                            pass

            redis_task = asyncio.create_task(_redis_reader())
            await redis_task
        except WebSocketDisconnect:
            pass
        except Exception:
            # Fallback to local queue stream only when Redis isn't reachable (avoids duplicate replay)
            local_q = subscribe_local(execution_id)
            while True:
                data_str = await local_q.get()
                await websocket.send_text(data_str)
                try:
                    parsed = json.loads(data_str)
                    if parsed.get("type") == "execution_finished":
                        break
                except Exception:
                    pass
    except WebSocketDisconnect:
        pass
    finally:
        if redis_task and not redis_task.done():
            redis_task.cancel()
        if pubsub is not None:
            try:
                await pubsub.unsubscribe(f"exec:events:{execution_id}")
                await pubsub.aclose()
            except Exception:
                pass
        if pubsub_client is not None:
            try:
                await pubsub_client.aclose()
            except Exception:
                pass
        if local_q is not None:
            unsubscribe_local(execution_id, local_q)
