import asyncio
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.database import get_db, get_session_factory
from app.core.security import get_current_user, require_roles
from app.models.asset import EnvTag, Host
from app.models.execution import ExecutionStatus, ExecutionType, JobExecution, TriggerSource
from app.models.schedule import ScheduledJob
from app.models.script import AccessMode, ScriptStatus, ScriptVersion
from app.models.user import User, UserRole
from app.models.workflow import WorkflowStatus, WorkflowTemplate
from app.schemas.execution import ExecutionOut
from app.schemas.workflow import (
    WorkflowCreateRequest,
    WorkflowExecuteRequest,
    WorkflowOut,
    WorkflowUpdateRequest,
)
from app.services.audit_service import record_audit
from app.services.dag_engine import validate_dag_definition
from app.services.execution_guard import highest_env_tag, sanitize_input_params
from app.services.execution_runner import (
    register_running_task,
    run_workflow_dag_execution,
    store_execution_raw_inputs,
)
from app.services.executor import UserContext
from app.services.itsm_adapter import verify_change_gate
from app.services.mcp.registry import mcp_registry
from app.services.workflow_templates import WORKFLOW_TEMPLATES

router = APIRouter(prefix="/workflows", tags=["workflows"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


@router.get("", response_model=list[WorkflowOut])
async def list_workflows(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[WorkflowOut]:
    rows = (await db.execute(select(WorkflowTemplate).order_by(WorkflowTemplate.updated_at.desc()))).scalars().all()
    return [WorkflowOut.model_validate(r) for r in rows]


@router.get("/templates")
async def list_workflow_templates(_: User = Depends(get_current_user)) -> list[dict]:
    return WORKFLOW_TEMPLATES


@router.post("/templates/{template_key}/clone", response_model=WorkflowOut, status_code=status.HTTP_201_CREATED)
async def clone_workflow_template(
    template_key: str,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> WorkflowOut:
    tpl = next((t for t in WORKFLOW_TEMPLATES if t["key"] == template_key), None)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="官方编排模板不存在")

    base_name = tpl["name"]
    target_name = base_name
    idx = 1
    while (await db.execute(select(WorkflowTemplate.id).where(WorkflowTemplate.name == target_name))).scalar_one_or_none() is not None:
        idx += 1
        target_name = f"{base_name}-{idx}"[:128]

    wf = WorkflowTemplate(
        name=target_name,
        description=tpl["description"],
        version="v1.0.0",
        status=WorkflowStatus.DRAFT.value,
        dag_definition=tpl["dag_definition"],
        created_by=current_user.id,
    )
    db.add(wf)
    await db.flush()
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="WORKFLOW_TEMPLATE_CLONED",
        resource_type="workflow_template",
        resource_id=str(wf.id),
        risk_level="LOW",
        detail={"template_key": template_key, "cloned_name": target_name},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(wf)
    return WorkflowOut.model_validate(wf)


@router.get("/{workflow_id}", response_model=WorkflowOut)
async def get_workflow(
    workflow_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> WorkflowOut:
    wf = (await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.id == workflow_id))).scalar_one_or_none()
    if wf is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="DAG 编排模板不存在")
    return WorkflowOut.model_validate(wf)


@router.post("", response_model=WorkflowOut, status_code=status.HTTP_201_CREATED)
async def create_workflow(
    payload: WorkflowCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> WorkflowOut:
    dup = (await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.name == payload.name.strip()))).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="编排模板名称已存在")

    if payload.dag_definition.get("nodes"):
        validate_dag_definition(payload.dag_definition)

    wf = WorkflowTemplate(
        name=payload.name.strip(),
        description=payload.description,
        version="v1.0.0",
        status=WorkflowStatus.DRAFT.value,
        dag_definition=payload.dag_definition,
        created_by=current_user.id,
    )
    db.add(wf)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="WORKFLOW_CREATE",
        resource_type="workflow_template",
        resource_id=str(wf.id),
        risk_level="LOW",
        detail={"name": wf.name},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(wf)
    return WorkflowOut.model_validate(wf)


@router.put("/{workflow_id}", response_model=WorkflowOut)
async def update_workflow(
    workflow_id: uuid.UUID,
    payload: WorkflowUpdateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> WorkflowOut:
    wf = (await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.id == workflow_id))).scalar_one_or_none()
    if wf is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="DAG 编排模板不存在")

    if wf.status == WorkflowStatus.PUBLISHED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="不可变保护：已定稿（PUBLISHED）的 DAG 编排模板禁止修改",
        )

    if payload.description is not None:
        wf.description = payload.description
    if payload.dag_definition is not None:
        if payload.dag_definition.get("nodes"):
            validate_dag_definition(payload.dag_definition)
        wf.dag_definition = payload.dag_definition
        # Any DAG topology edit resets verification status back to DRAFT
        wf.status = WorkflowStatus.DRAFT.value
        wf.non_prod_evidence_run_id = None

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="WORKFLOW_UPDATE",
        resource_type="workflow_template",
        resource_id=str(wf.id),
        risk_level="LOW",
        detail={"name": wf.name},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(wf)
    return WorkflowOut.model_validate(wf)


@router.delete("/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workflow(
    workflow_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    wf = (await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.id == workflow_id))).scalar_one_or_none()
    if wf is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="DAG 编排模板不存在")
    if wf.status == WorkflowStatus.PUBLISHED.value:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="已定稿编排模板禁止删除")
    has_exec = (
        await db.execute(select(JobExecution.id).where(JobExecution.workflow_template_id == workflow_id).limit(1))
    ).scalar_one_or_none()
    has_sched = (
        await db.execute(select(ScheduledJob.id).where(ScheduledJob.workflow_template_id == workflow_id).limit(1))
    ).scalar_one_or_none()
    if has_exec is not None or has_sched is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="该编排已被执行记录或定时任务引用，不可直接删除",
        )
    name = wf.name
    await db.delete(wf)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="WORKFLOW_DELETE",
        resource_type="workflow_template",
        resource_id=str(workflow_id),
        risk_level="MEDIUM",
        detail={"name": name},
        client_ip=_client_ip(request),
    )
    await db.commit()


@router.post("/{workflow_id}/publish", response_model=WorkflowOut)
async def publish_workflow(
    workflow_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> WorkflowOut:
    """Publish DAG workflow: requires NON_PROD_VERIFIED evidence + ALL SCRIPT_NODEs PUBLISHED."""
    wf = (await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.id == workflow_id))).scalar_one_or_none()
    if wf is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="DAG 编排模板不存在")

    if wf.status != WorkflowStatus.NON_PROD_VERIFIED.value or wf.non_prod_evidence_run_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="编排定稿门禁拦截：请先在非生产主机完成至少 1 次完整 DAG 试跑成功（NON_PROD_VERIFIED）",
        )

    evidence = (
        await db.execute(
            select(JobExecution)
            .options(selectinload(JobExecution.host_tasks))
            .where(JobExecution.id == wf.non_prod_evidence_run_id)
        )
    ).scalar_one_or_none()
    if evidence is None or evidence.status != ExecutionStatus.SUCCESS.value:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="非生产实测快照无效或未成功")

    nodes, _, _ = validate_dag_definition(wf.dag_definition or {})
    has_script_node = any(n["type"] == "SCRIPT_NODE" for n in nodes)
    has_mcp_node = any(n["type"] == "MCP_ACTION_NODE" for n in nodes)

    if has_script_node:
        if not evidence.host_tasks:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="编排定稿拦截：非生产实测快照必须包含至少 1 条实际主机执行记录，禁止空任务编排直接定稿",
            )
        for task in evidence.host_tasks:
            if task.host_env_tag == EnvTag.PRD.value:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="非生产实测快照不可包含 PRD 主机")
            if task.exit_code != 0 or task.status != ExecutionStatus.SUCCESS.value:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"编排定稿拦截：非生产实测主机 {task.host_hostname} 退出码为 {task.exit_code}，未全部成功",
                )
    elif has_mcp_node:
        if evidence.target_env == EnvTag.PRD.value:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="非生产实测快照不可包含 PRD 环境")
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="编排定稿拦截：非生产实测快照必须包含至少 1 条实际主机或 MCP 节点执行记录，禁止空任务编排直接定稿",
        )

    for n in nodes:
        if n["type"] == "SCRIPT_NODE":
            ver_id = (n.get("data") or {}).get("script_version_id")
            if not ver_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"脚本节点 {n['id']} 未绑定脚本版本")
            ver = (await db.execute(select(ScriptVersion).where(ScriptVersion.id == uuid.UUID(str(ver_id))))).scalar_one_or_none()
            if ver is None or ver.status != ScriptStatus.PUBLISHED.value:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"编排定稿拦截：节点 {n['id']} 引用的脚本版本尚未定稿（必须为 PUBLISHED）",
                )
        elif n["type"] == "MCP_ACTION_NODE":
            data = n.get("data") or {}
            cid_raw = data.get("connector_id")
            tname = str(data.get("tool_name") or "").strip()
            if not cid_raw or not tname:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"MCP 节点 {n['id']} 未绑定连接器或工具")
            await mcp_registry.resolve_tool_permission(db, connector_id=uuid.UUID(str(cid_raw)), tool_name=tname)

    wf.status = WorkflowStatus.PUBLISHED.value
    wf.published_by = current_user.id
    wf.published_at = datetime.now(timezone.utc)

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="WORKFLOW_PUBLISHED",
        resource_type="workflow_template",
        resource_id=str(wf.id),
        risk_level="MEDIUM",
        detail={"name": wf.name, "non_prod_evidence_run_id": str(wf.non_prod_evidence_run_id)},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(wf)
    return WorkflowOut.model_validate(wf)


@router.post("/{workflow_id}/execute", response_model=ExecutionOut, status_code=status.HTTP_201_CREATED)
async def execute_workflow(
    workflow_id: uuid.UUID,
    payload: WorkflowExecuteRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> ExecutionOut:
    wf = (await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.id == workflow_id))).scalar_one_or_none()
    if wf is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="DAG 编排模板不存在")

    nodes, _, _ = validate_dag_definition(wf.dag_definition or {})

    # Gather all hosts & verify script/MCP node states
    all_host_ids: set[uuid.UUID] = set(payload.override_host_ids or [])
    has_script_node = False
    has_write_node = False
    has_prd_mcp_node = False
    non_published_script_nodes: list[str] = []

    for n in nodes:
        if n["type"] == "SCRIPT_NODE":
            has_script_node = True
            data = n.get("data") or {}
            ver_id = data.get("script_version_id")
            if not ver_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"脚本节点 {n['id']} 未绑定脚本版本")
            ver = (
                await db.execute(
                    select(ScriptVersion)
                    .options(selectinload(ScriptVersion.asset))
                    .where(ScriptVersion.id == uuid.UUID(str(ver_id)))
                )
            ).scalar_one_or_none()
            if ver is None or ver.asset is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"节点 {n['id']} 引用的脚本版本不存在")
            if ver.status in (ScriptStatus.DRAFT.value, ScriptStatus.REVIEWING.value, ScriptStatus.DEPRECATED.value):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"节点 {n['id']} 引用的脚本状态为 [{ver.status}]，须先完成人工评审方可试跑",
                )
            if ver.status != ScriptStatus.PUBLISHED.value:
                non_published_script_nodes.append(n["id"])
            if ver.asset.access_mode == AccessMode.WRITE_CHANGE.value:
                has_write_node = True
            for hid in data.get("host_ids") or []:
                all_host_ids.add(uuid.UUID(str(hid)))
        elif n["type"] == "MCP_ACTION_NODE":
            data = n.get("data") or {}
            cid_raw = data.get("connector_id")
            tname = str(data.get("tool_name") or "").strip()
            if not cid_raw or not tname:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"MCP 节点 {n['id']} 未绑定连接器或工具")
            _, tool_meta = await mcp_registry.resolve_tool_permission(
                db, connector_id=uuid.UUID(str(cid_raw)), tool_name=tname
            )
            if str(tool_meta.get("permission_level") or "READ").upper() == "WRITE":
                has_write_node = True
            if str(data.get("target_env") or "").upper() == EnvTag.PRD.value:
                has_prd_mcp_node = True

    if has_script_node and not all_host_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="编排执行至少需要指定 1 台目标主机")

    hosts = list((await db.execute(select(Host).where(Host.id.in_(all_host_ids)))).scalars().all()) if all_host_ids else []
    target_env = highest_env_tag([h.env_tag for h in hosts] + ([EnvTag.PRD.value] if has_prd_mcp_node else []))
    prd_hosts = [h for h in hosts if h.env_tag == EnvTag.PRD.value]
    is_prd_exec = bool(prd_hosts) or target_env == EnvTag.PRD.value

    if is_prd_exec:
        if wf.status != WorkflowStatus.PUBLISHED.value:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="环境硬隔离拦截：未定稿（DRAFT/NON_PROD_VERIFIED）的 DAG 编排严禁下发至 PRD 生产环境",
            )
        if non_published_script_nodes:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"环境硬隔离拦截：节点 {', '.join(non_published_script_nodes)} 引用的脚本尚未定稿，严禁在 PRD 执行",
            )

    gate_snapshot = None
    if is_prd_exec and has_write_node:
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
                resource_type="workflow_template",
                resource_id=str(wf.id),
                env_tag="PRD",
                risk_level="HIGH",
                detail={"workflow_name": wf.name, "ticket_id": payload.itsm_ticket_id, "gate": gate},
                client_ip=_client_ip(request),
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"生产变更门禁拦截：{gate['reject_reason']}",
            )

    sanitized_inputs, _ = sanitize_input_params(payload.inputs)
    initial_meta = {
        "_meta": {
            "override_host_ids": [str(h) for h in (payload.override_host_ids or [])],
            "skipped_edges": [],
            "canary_nodes": {},
            "launcher_id": str(current_user.id),
            "launcher_username": current_user.username,
            "launcher_role": current_user.role,
        }
    }
    execution = JobExecution(
        exec_type=ExecutionType.WORKFLOW_DAG.value,
        workflow_template_id=wf.id,
        trigger_source=TriggerSource.MANUAL.value,
        target_env=target_env,
        itsm_connector_id=payload.itsm_connector_id,
        itsm_ticket_id=payload.itsm_ticket_id,
        change_gate_snapshot=gate_snapshot,
        input_params=sanitized_inputs,
        confirm_high_risk=payload.confirm_high_risk,
        timeout_sec=payload.timeout_sec,
        status=ExecutionStatus.PENDING.value,
        node_states=initial_meta,
        started_by=current_user.id,
    )
    db.add(execution)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="WORKFLOW_EXECUTION_START",
        resource_type="job_execution",
        resource_id=str(execution.id),
        env_tag=target_env,
        risk_level="HIGH" if target_env == "PRD" else "LOW",
        detail={"workflow_name": wf.name, "target_env": target_env, "itsm_ticket_id": payload.itsm_ticket_id},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await store_execution_raw_inputs(str(execution.id), payload.inputs)

    from app.api.v1.executions import _serialize_executions

    refreshed = (
        await db.execute(
            select(JobExecution).options(selectinload(JobExecution.host_tasks)).where(JobExecution.id == execution.id)
        )
    ).scalar_one()

    bg_task = asyncio.create_task(
        run_workflow_dag_execution(
            execution_id=execution.id,
            operator_ctx=UserContext(
                user_id=str(current_user.id), username=current_user.username, role=current_user.role
            ),
            raw_inputs=payload.inputs,
            override_host_ids=payload.override_host_ids,
            session_factory=session_factory,
        )
    )
    register_running_task(str(execution.id), bg_task)

    return (await _serialize_executions(db, [refreshed]))[0]
