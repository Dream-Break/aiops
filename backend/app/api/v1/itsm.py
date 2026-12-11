import asyncio
import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import get_db, get_session_factory
from app.core.security import encrypt_secret, get_current_user, require_roles
from app.models.asset import EnvTag, Host
from app.models.execution import ExecutionStatus, ExecutionType, JobExecution, TriggerSource
from app.models.itsm import ITSMConnector, ITSMConnectorType, MockITSMTicket
from app.models.script import AccessMode, ScriptStatus, ScriptVersion
from app.models.user import User, UserRole
from app.models.workflow import WorkflowStatus, WorkflowTemplate
from app.schemas.itsm import (
    ChangeGateVerifyRequest,
    ChangeGateVerifyResponse,
    ITSMConnectorCreate,
    ITSMConnectorOut,
    ITSMConnectorUpdate,
    ITSMFlatTriggerRequest,
    ITSMWebhookTriggerRequest,
    MockTicketCreate,
    MockTicketOut,
    MockTicketUpdate,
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
from app.services.itsm_adapter import (
    ITSM_PRESET_TEMPLATES,
    validate_callback_url,
    verify_change_gate,
    verify_webhook_secret,
)
from app.services.mcp.registry import mcp_registry
from app.services.url_guard import validate_connector_url

router = APIRouter(tags=["itsm"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _to_connector_out(c: ITSMConnector) -> ITSMConnectorOut:
    return ITSMConnectorOut(
        id=c.id,
        name=c.name,
        connector_type=c.connector_type,
        base_url=c.base_url,
        has_auth_config=bool(c.auth_config_ciphertext),
        has_webhook_secret=bool(c.webhook_secret_ciphertext),
        field_mapping=c.field_mapping or {},
        is_default=c.is_default,
        enabled=c.enabled,
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


@router.get("/itsm/presets")
async def get_itsm_presets(_: User = Depends(get_current_user)) -> dict:
    return ITSM_PRESET_TEMPLATES


@router.get("/itsm/connectors", response_model=list[ITSMConnectorOut])
async def list_connectors(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ITSMConnectorOut]:
    rows = (
        await db.execute(select(ITSMConnector).order_by(ITSMConnector.is_default.desc(), ITSMConnector.created_at.desc()))
    ).scalars().all()
    return [_to_connector_out(c) for c in rows]


@router.post("/itsm/connectors", response_model=ITSMConnectorOut, status_code=status.HTTP_201_CREATED)
async def create_connector(
    payload: ITSMConnectorCreate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> ITSMConnectorOut:
    dup = (await db.execute(select(ITSMConnector).where(ITSMConnector.name == payload.name.strip()))).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="ITSM 适配器名称已存在")

    if payload.connector_type != ITSMConnectorType.MOCK_ITSM:
        ok_url, reason = validate_connector_url(payload.base_url, require_dns_check=False)
        if not ok_url:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason or "ITSM Base URL 未通过 SSRF 校验")

    if payload.is_default:
        await db.execute(update(ITSMConnector).values(is_default=False))

    auth_cipher, auth_nonce = (None, None)
    if payload.auth_config:
        auth_cipher, auth_nonce = encrypt_secret(json.dumps(payload.auth_config, ensure_ascii=False))

    wh_cipher, wh_nonce = (None, None)
    if payload.webhook_secret and payload.webhook_secret.strip():
        wh_cipher, wh_nonce = encrypt_secret(payload.webhook_secret.strip())

    mapping = payload.field_mapping or ITSM_PRESET_TEMPLATES.get(payload.connector_type.value, {})
    conn = ITSMConnector(
        name=payload.name.strip(),
        connector_type=payload.connector_type.value,
        base_url=payload.base_url.strip(),
        auth_config_ciphertext=auth_cipher,
        auth_config_nonce=auth_nonce,
        webhook_secret_ciphertext=wh_cipher,
        webhook_secret_nonce=wh_nonce,
        field_mapping=mapping,
        is_default=payload.is_default,
        enabled=payload.enabled,
        created_by=current_user.id,
    )
    db.add(conn)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="ITSM_CONNECTOR_CREATE",
        resource_type="itsm_connector",
        resource_id=str(conn.id),
        risk_level="MEDIUM",
        detail={"name": conn.name, "connector_type": conn.connector_type},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(conn)
    return _to_connector_out(conn)


@router.patch("/itsm/connectors/{connector_id}", response_model=ITSMConnectorOut)
async def update_connector(
    connector_id: uuid.UUID,
    payload: ITSMConnectorUpdate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> ITSMConnectorOut:
    conn = (await db.execute(select(ITSMConnector).where(ITSMConnector.id == connector_id))).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ITSM 适配器不存在")

    if payload.name is not None:
        new_name = payload.name.strip()
        if new_name != conn.name:
            dup = (await db.execute(select(ITSMConnector).where(ITSMConnector.name == new_name))).scalar_one_or_none()
            if dup is not None:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="ITSM 适配器名称已存在")
        conn.name = new_name
    if payload.connector_type is not None:
        conn.connector_type = payload.connector_type.value
    if payload.base_url is not None:
        if conn.connector_type != ITSMConnectorType.MOCK_ITSM.value:
            ok_url, reason = validate_connector_url(payload.base_url, require_dns_check=False)
            if not ok_url:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason or "ITSM Base URL 未通过 SSRF 校验")
        conn.base_url = payload.base_url.strip()
    if payload.field_mapping is not None:
        conn.field_mapping = payload.field_mapping
    if payload.enabled is not None:
        conn.enabled = payload.enabled
    if payload.is_default is True:
        await db.execute(update(ITSMConnector).where(ITSMConnector.id != conn.id).values(is_default=False))
        conn.is_default = True
    elif payload.is_default is False:
        conn.is_default = False

    if payload.auth_config is not None:
        conn.auth_config_ciphertext, conn.auth_config_nonce = encrypt_secret(
            json.dumps(payload.auth_config, ensure_ascii=False)
        )
    if payload.webhook_secret and payload.webhook_secret.strip():
        conn.webhook_secret_ciphertext, conn.webhook_secret_nonce = encrypt_secret(payload.webhook_secret.strip())

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="ITSM_CONNECTOR_UPDATE",
        resource_type="itsm_connector",
        resource_id=str(conn.id),
        risk_level="MEDIUM",
        detail={"name": conn.name},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(conn)
    return _to_connector_out(conn)


@router.delete("/itsm/connectors/{connector_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connector(
    connector_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    conn = (await db.execute(select(ITSMConnector).where(ITSMConnector.id == connector_id))).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ITSM 适配器不存在")
    name = conn.name
    await db.delete(conn)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="ITSM_CONNECTOR_DELETE",
        resource_type="itsm_connector",
        resource_id=str(connector_id),
        risk_level="MEDIUM",
        detail={"name": name},
        client_ip=_client_ip(request),
    )
    await db.commit()


# ==================== Mock ITSM Tickets Console ====================
@router.get("/itsm/mock-tickets", response_model=list[MockTicketOut])
async def list_mock_tickets(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MockTicketOut]:
    rows = (await db.execute(select(MockITSMTicket).order_by(MockITSMTicket.created_at.desc()))).scalars().all()
    return [MockTicketOut.model_validate(r) for r in rows]


@router.post("/itsm/mock-tickets", response_model=MockTicketOut, status_code=status.HTTP_201_CREATED)
async def create_mock_ticket(
    payload: MockTicketCreate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> MockTicketOut:
    dup = (
        await db.execute(select(MockITSMTicket).where(MockITSMTicket.ticket_no == payload.ticket_no.strip()))
    ).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="变更单号已存在")

    tk = MockITSMTicket(
        ticket_no=payload.ticket_no.strip(),
        ticket_type=payload.ticket_type.value,
        title=payload.title.strip(),
        status=payload.status.strip(),
        window_start=payload.window_start,
        window_end=payload.window_end,
        related_ci_ids=payload.related_ci_ids,
        worklogs=[],
        created_by=current_user.id,
    )
    db.add(tk)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="MOCK_ITSM_TICKET_CREATE",
        resource_type="mock_itsm_ticket",
        resource_id=tk.ticket_no,
        risk_level="HIGH" if tk.status in ("SCHEDULED_FOR_IMPLEMENTATION", "IMPLEMENTATION_IN_PROGRESS") else "MEDIUM",
        detail={"ticket_no": tk.ticket_no, "status": tk.status, "related_ci_ids": tk.related_ci_ids},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(tk)
    return MockTicketOut.model_validate(tk)


@router.patch("/itsm/mock-tickets/{ticket_id}", response_model=MockTicketOut)
async def update_mock_ticket(
    ticket_id: uuid.UUID,
    payload: MockTicketUpdate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> MockTicketOut:
    tk = (await db.execute(select(MockITSMTicket).where(MockITSMTicket.id == ticket_id))).scalar_one_or_none()
    if tk is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="演练工单不存在")

    old_status = tk.status
    if payload.title is not None:
        tk.title = payload.title.strip()
    if payload.status is not None:
        tk.status = payload.status.strip()
    if payload.window_start is not None:
        tk.window_start = payload.window_start
    if payload.window_end is not None:
        tk.window_end = payload.window_end
    if payload.related_ci_ids is not None:
        tk.related_ci_ids = payload.related_ci_ids

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="MOCK_ITSM_TICKET_UPDATE",
        resource_type="mock_itsm_ticket",
        resource_id=tk.ticket_no,
        risk_level="HIGH" if tk.status != old_status else "MEDIUM",
        detail={
            "ticket_no": tk.ticket_no,
            "old_status": old_status,
            "new_status": tk.status,
            "related_ci_ids": tk.related_ci_ids,
        },
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(tk)
    return MockTicketOut.model_validate(tk)


@router.delete("/itsm/mock-tickets/{ticket_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mock_ticket(
    ticket_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    tk = (await db.execute(select(MockITSMTicket).where(MockITSMTicket.id == ticket_id))).scalar_one_or_none()
    if tk is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="演练工单不存在")
    ticket_no = tk.ticket_no
    await db.delete(tk)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="MOCK_ITSM_TICKET_DELETE",
        resource_type="mock_itsm_ticket",
        resource_id=ticket_no,
        risk_level="MEDIUM",
        detail={"ticket_no": ticket_no},
        client_ip=_client_ip(request),
    )
    await db.commit()


# ==================== Contract B: Live Change Gate Verification ====================
@router.post("/itsm/verify-change-gate", response_model=ChangeGateVerifyResponse)
async def api_verify_change_gate(
    payload: ChangeGateVerifyRequest,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ChangeGateVerifyResponse:
    res = await verify_change_gate(
        db,
        connector_id=payload.connector_id,
        ticket_no=payload.ticket_no,
        target_ci_ids=payload.target_ci_ids,
    )
    return ChangeGateVerifyResponse(**res)


# ==================== Contract A: Inbound ITSM Webhook Trigger ====================
@router.post("/integrations/itsm/{connector_id}/trigger", status_code=status.HTTP_202_ACCEPTED)
async def itsm_webhook_trigger(
    connector_id: uuid.UUID,
    payload: ITSMWebhookTriggerRequest,
    request: Request,
    x_itsm_token: str | None = Header(default=None, alias="X-ITSM-Token"),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict:
    """Contract A: Inbound ITSM Webhook triggers a PUBLISHED workflow with Change Gate protection."""
    connector = (
        await db.execute(
            select(ITSMConnector).where(ITSMConnector.id == connector_id, ITSMConnector.enabled.is_(True))
        )
    ).scalar_one_or_none()
    if connector is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ITSM 适配器不存在或未启用")

    if not verify_webhook_secret(connector, x_itsm_token):
        await record_audit(
            db,
            actor_id=None,
            actor_name=payload.requested_by,
            action="ITSM_WEBHOOK_AUTH_FAILED",
            resource_type="itsm_connector",
            resource_id=str(connector_id),
            risk_level="HIGH",
            detail={"ticket_id": payload.external_ticket_id},
            client_ip=_client_ip(request),
        )
        await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="ITSM Webhook 签名令牌无效")

    if payload.callback_url and payload.callback_url.strip():
        ok_cb, cb_reason = validate_callback_url(payload.callback_url.strip(), connector)
        if not ok_cb:
            await record_audit(
                db,
                actor_id=None,
                actor_name=payload.requested_by,
                action="ITSM_CALLBACK_SSRF_BLOCKED",
                resource_type="itsm_connector",
                resource_id=str(connector_id),
                risk_level="HIGH",
                detail={"ticket_id": payload.external_ticket_id, "callback_url": payload.callback_url, "reason": cb_reason},
                client_ip=_client_ip(request),
            )
            await db.commit()
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=cb_reason)

    # Resolve workflow by UUID or unique name
    wf: WorkflowTemplate | None = None
    try:
        wf_uuid = uuid.UUID(payload.target_workflow_id)
        wf = (await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.id == wf_uuid))).scalar_one_or_none()
    except ValueError:
        wf = (
            await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.name == payload.target_workflow_id))
        ).scalar_one_or_none()

    if wf is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标编排模板不存在")

    # Hard security boundary (Doc 01 §3): ITSM Webhook may ONLY trigger PUBLISHED workflows
    if wf.status != WorkflowStatus.PUBLISHED.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"安全边界拒绝：ITSM Webhook 仅允许触发已定稿（PUBLISHED）编排模板，当前状态为 [{wf.status}]",
        )

    nodes, _, _ = validate_dag_definition(wf.dag_definition or {})
    # Resolve target hosts from targets.ci_ids
    override_hosts: list[Host] = []
    if payload.targets.ci_ids:
        override_hosts = list(
            (await db.execute(select(Host).where(Host.ci_id.in_(payload.targets.ci_ids)))).scalars().all()
        )
        found_cis = {h.ci_id for h in override_hosts}
        missing = [ci for ci in payload.targets.ci_ids if ci not in found_cis]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"目标 CI 主机未在资产库注册：{', '.join(missing)}",
            )

    # Check if any node touches PRD or write_change (including WRITE MCP_ACTION_NODEs)
    all_host_ids: set[uuid.UUID] = {h.id for h in override_hosts}
    has_write_node = False
    has_prd_mcp_node = False
    for n in nodes:
        if n["type"] == "SCRIPT_NODE":
            data = n.get("data") or {}
            ver_id = data.get("script_version_id")
            if not ver_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="编排脚本节点未绑定脚本版本")
            ver = (await db.execute(select(ScriptVersion).where(ScriptVersion.id == uuid.UUID(str(ver_id))))).scalar_one_or_none()
            if ver is None or ver.status != ScriptStatus.PUBLISHED.value:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="安全边界拒绝：Webhook 触发的编排内所有脚本节点必须引用 PUBLISHED 定稿版本",
                )
            await db.refresh(ver, ["asset"])
            if ver.asset and ver.asset.access_mode == AccessMode.WRITE_CHANGE.value:
                has_write_node = True
            for hid in data.get("host_ids") or []:
                all_host_ids.add(uuid.UUID(str(hid)))
        elif n["type"] == "MCP_ACTION_NODE":
            data = n.get("data") or {}
            cid_raw = data.get("connector_id")
            tname = str(data.get("tool_name") or "").strip()
            if not cid_raw or not tname:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="编排 MCP 节点未绑定连接器或工具")
            _, tool_meta = await mcp_registry.resolve_tool_permission(
                db, connector_id=uuid.UUID(str(cid_raw)), tool_name=tname
            )
            if str(tool_meta.get("permission_level") or "READ").upper() == "WRITE":
                has_write_node = True
            if str(data.get("target_env") or "").upper() == EnvTag.PRD.value:
                has_prd_mcp_node = True

    all_hosts = list((await db.execute(select(Host).where(Host.id.in_(all_host_ids)))).scalars().all()) if all_host_ids else []
    target_env = highest_env_tag([h.env_tag for h in all_hosts] + ([EnvTag.PRD.value] if has_prd_mcp_node else []))
    prd_cis = [h.ci_id for h in all_hosts if h.env_tag == EnvTag.PRD.value]
    is_prd_exec = bool(prd_cis) or target_env == EnvTag.PRD.value

    gate_snapshot = None
    if is_prd_exec and has_write_node:
        gate = await verify_change_gate(
            db,
            connector_id=connector.id,
            ticket_no=payload.external_ticket_id,
            target_ci_ids=prd_cis,
        )
        gate_snapshot = gate
        if not gate["passed"]:
            await record_audit(
                db,
                actor_id=None,
                actor_name=payload.requested_by,
                action="EXECUTION_CHANGE_GATE_BLOCKED",
                resource_type="workflow_template",
                resource_id=str(wf.id),
                env_tag="PRD",
                risk_level="HIGH",
                detail={"ticket_id": payload.external_ticket_id, "gate": gate},
                client_ip=_client_ip(request),
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"生产变更门禁拒绝：{gate['reject_reason']}",
            )

    sanitized_inputs, _ = sanitize_input_params(payload.inputs)
    override_ids = [h.id for h in override_hosts] if override_hosts else None
    initial_meta = {
        "_meta": {
            "override_host_ids": [str(h) for h in (override_ids or [])],
            "skipped_edges": [],
            "canary_nodes": {},
            "launcher_id": "",
            "launcher_username": payload.requested_by,
            "launcher_role": "itsm_webhook",
        }
    }
    execution = JobExecution(
        exec_type=ExecutionType.WORKFLOW_DAG.value,
        workflow_template_id=wf.id,
        trigger_source=TriggerSource.ITSM_WEBHOOK.value,
        target_env=target_env,
        itsm_connector_id=connector.id,
        itsm_ticket_id=payload.external_ticket_id,
        change_gate_snapshot=gate_snapshot,
        callback_url=payload.callback_url.strip() if payload.callback_url else None,
        input_params=sanitized_inputs,
        confirm_high_risk=False,
        timeout_sec=180,
        status=ExecutionStatus.PENDING.value,
        node_states=initial_meta,
    )
    db.add(execution)
    await db.flush()

    await record_audit(
        db,
        actor_id=None,
        actor_name=payload.requested_by,
        action="ITSM_WEBHOOK_TRIGGER",
        resource_type="job_execution",
        resource_id=str(execution.id),
        env_tag=target_env,
        risk_level="HIGH" if target_env == "PRD" else "MEDIUM",
        detail={
            "connector": connector.name,
            "ticket_id": payload.external_ticket_id,
            "workflow_name": wf.name,
            "target_env": target_env,
        },
        client_ip=_client_ip(request),
    )
    await db.commit()
    await store_execution_raw_inputs(str(execution.id), payload.inputs)

    # Launch DAG execution asynchronously
    task = asyncio.create_task(
        run_workflow_dag_execution(
            execution_id=execution.id,
            operator_ctx=UserContext(user_id="", username=payload.requested_by, role="itsm_webhook"),
            raw_inputs=payload.inputs,
            override_host_ids=override_ids,
            session_factory=session_factory,
        )
    )
    register_running_task(str(execution.id), task)

    return {
        "execution_id": str(execution.id),
        "workflow_name": wf.name,
        "status": execution.status,
        "target_env": target_env,
        "change_gate_snapshot": gate_snapshot,
    }


def _extract_itsm_bearer_or_token(
    x_itsm_token: str | None,
    authorization: str | None,
) -> str | None:
    if x_itsm_token and x_itsm_token.strip():
        return x_itsm_token.strip()
    if authorization and authorization.strip().lower().startswith("bearer "):
        return authorization.strip()[7:].strip()
    return None


def _parse_flat_hosts(raw_hosts: str | list[str]) -> list[str]:
    if isinstance(raw_hosts, list):
        return [str(h).strip() for h in raw_hosts if str(h).strip()]
    if isinstance(raw_hosts, str):
        normalized = raw_hosts.replace(";", ",").replace("\n", ",")
        return [h.strip() for h in normalized.split(",") if h.strip()]
    return []


def _parse_flat_params(raw_params: str | dict[str, Any] | None) -> dict[str, Any]:
    if raw_params is None:
        return {}
    if isinstance(raw_params, dict):
        return raw_params
    if isinstance(raw_params, str):
        text = raw_params.strip()
        if not text:
            return {}
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        out: dict[str, Any] = {}
        for pair in text.replace(";", ",").split(","):
            if "=" in pair:
                k, v = pair.split("=", 1)
                if k.strip():
                    out[k.strip()] = v.strip()
        return out
    return {}


@router.post("/integrations/itsm/{connector_id}/simple-trigger", status_code=status.HTTP_202_ACCEPTED)
async def itsm_simple_flat_trigger(
    connector_id: uuid.UUID,
    payload: ITSMFlatTriggerRequest,
    request: Request,
    x_itsm_token: str | None = Header(default=None, alias="X-ITSM-Token"),
    authorization: str | None = Header(default=None, alias="Authorization"),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict:
    """Flat 0-nesting trigger for BMC Helix AR Filter / Ivanti Quick Action with zero security relaxation."""
    connector = (
        await db.execute(
            select(ITSMConnector).where(ITSMConnector.id == connector_id, ITSMConnector.enabled.is_(True))
        )
    ).scalar_one_or_none()
    if connector is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ITSM 适配器不存在或未启用")

    token_val = _extract_itsm_bearer_or_token(x_itsm_token, authorization)
    if not verify_webhook_secret(connector, token_val):
        await record_audit(
            db,
            actor_id=None,
            actor_name=payload.requester,
            action="ITSM_WEBHOOK_AUTH_FAILED",
            resource_type="itsm_connector",
            resource_id=str(connector_id),
            risk_level="HIGH",
            detail={"ticket_id": payload.ticket_no, "endpoint": "simple-trigger"},
            client_ip=_client_ip(request),
        )
        await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="ITSM 鉴权令牌无效")

    wf: WorkflowTemplate | None = None
    try:
        wf_uuid = uuid.UUID(payload.workflow.strip())
        wf = (await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.id == wf_uuid))).scalar_one_or_none()
    except ValueError:
        wf = (
            await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.name == payload.workflow.strip()))
        ).scalar_one_or_none()
    if wf is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标编排模板不存在")

    if wf.status != WorkflowStatus.PUBLISHED.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"安全边界拒绝：ITSM 极简触发仅允许执行已定稿（PUBLISHED）编排模板，当前状态为 [{wf.status}]",
        )

    nodes, _, _ = validate_dag_definition(wf.dag_definition or {})
    host_tokens = _parse_flat_hosts(payload.hosts)
    override_hosts: list[Host] = []
    if host_tokens:
        matched = list(
            (
                await db.execute(
                    select(Host).where(or_(Host.ci_id.in_(host_tokens), Host.hostname.in_(host_tokens)))
                )
            )
            .scalars()
            .all()
        )
        matched_map: dict[str, Host] = {}
        for h in matched:
            matched_map[h.ci_id] = h
            matched_map[h.hostname] = h
        missing = [tok for tok in host_tokens if tok not in matched_map]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"目标主机未在资产库注册：{', '.join(missing)}",
            )
        seen_ids: set[uuid.UUID] = set()
        for tok in host_tokens:
            h = matched_map[tok]
            if h.id not in seen_ids:
                seen_ids.add(h.id)
                override_hosts.append(h)

    all_host_ids: set[uuid.UUID] = {h.id for h in override_hosts}
    has_write_node = False
    has_prd_mcp_node = False
    for n in nodes:
        if n["type"] == "SCRIPT_NODE":
            data = n.get("data") or {}
            ver_id = data.get("script_version_id")
            if not ver_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="编排脚本节点未绑定脚本版本")
            ver = (await db.execute(select(ScriptVersion).where(ScriptVersion.id == uuid.UUID(str(ver_id))))).scalar_one_or_none()
            if ver is None or ver.status != ScriptStatus.PUBLISHED.value:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="安全边界拒绝：编排内所有脚本节点必须引用 PUBLISHED 定稿版本",
                )
            await db.refresh(ver, ["asset"])
            if ver.asset and ver.asset.access_mode == AccessMode.WRITE_CHANGE.value:
                has_write_node = True
            for hid in data.get("host_ids") or []:
                all_host_ids.add(uuid.UUID(str(hid)))
        elif n["type"] == "MCP_ACTION_NODE":
            data = n.get("data") or {}
            cid_raw = data.get("connector_id")
            tname = str(data.get("tool_name") or "").strip()
            if not cid_raw or not tname:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="编排 MCP 节点未绑定连接器或工具")
            _, tool_meta = await mcp_registry.resolve_tool_permission(
                db, connector_id=uuid.UUID(str(cid_raw)), tool_name=tname
            )
            if str(tool_meta.get("permission_level") or "READ").upper() == "WRITE":
                has_write_node = True
            if str(data.get("target_env") or "").upper() == EnvTag.PRD.value:
                has_prd_mcp_node = True

    all_hosts = list((await db.execute(select(Host).where(Host.id.in_(all_host_ids)))).scalars().all()) if all_host_ids else []
    target_env = highest_env_tag([h.env_tag for h in all_hosts] + ([EnvTag.PRD.value] if has_prd_mcp_node else []))
    prd_cis = [h.ci_id for h in all_hosts if h.env_tag == EnvTag.PRD.value]
    is_prd_exec = bool(prd_cis) or target_env == EnvTag.PRD.value

    gate_snapshot = None
    if is_prd_exec and has_write_node:
        gate = await verify_change_gate(
            db,
            connector_id=connector.id,
            ticket_no=payload.ticket_no.strip(),
            target_ci_ids=prd_cis,
        )
        gate_snapshot = gate
        if not gate["passed"]:
            await record_audit(
                db,
                actor_id=None,
                actor_name=payload.requester,
                action="EXECUTION_CHANGE_GATE_BLOCKED",
                resource_type="workflow_template",
                resource_id=str(wf.id),
                env_tag="PRD",
                risk_level="HIGH",
                detail={"ticket_id": payload.ticket_no, "gate": gate, "endpoint": "simple-trigger"},
                client_ip=_client_ip(request),
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"生产变更门禁拒绝：{gate['reject_reason']}",
            )

    parsed_inputs = _parse_flat_params(payload.params)
    sanitized_inputs, _ = sanitize_input_params(parsed_inputs)
    override_ids = [h.id for h in override_hosts] if override_hosts else None
    initial_meta = {
        "_meta": {
            "override_host_ids": [str(h) for h in (override_ids or [])],
            "skipped_edges": [],
            "canary_nodes": {},
            "launcher_id": "",
            "launcher_username": payload.requester,
            "launcher_role": "itsm_webhook",
        }
    }
    execution = JobExecution(
        exec_type=ExecutionType.WORKFLOW_DAG.value,
        workflow_template_id=wf.id,
        trigger_source=TriggerSource.ITSM_WEBHOOK.value,
        target_env=target_env,
        itsm_connector_id=connector.id,
        itsm_ticket_id=payload.ticket_no.strip(),
        change_gate_snapshot=gate_snapshot,
        input_params=sanitized_inputs,
        confirm_high_risk=False,
        timeout_sec=180,
        status=ExecutionStatus.PENDING.value,
        node_states=initial_meta,
    )
    db.add(execution)
    await db.flush()

    await record_audit(
        db,
        actor_id=None,
        actor_name=payload.requester,
        action="ITSM_SIMPLE_TRIGGER",
        resource_type="job_execution",
        resource_id=str(execution.id),
        env_tag=target_env,
        risk_level="HIGH" if target_env == "PRD" else "MEDIUM",
        detail={
            "connector": connector.name,
            "connector_type": connector.connector_type,
            "ticket_id": payload.ticket_no,
            "workflow_name": wf.name,
            "target_env": target_env,
            "host_count": len(all_hosts),
        },
        client_ip=_client_ip(request),
    )
    await db.commit()
    await store_execution_raw_inputs(str(execution.id), parsed_inputs)

    task = asyncio.create_task(
        run_workflow_dag_execution(
            execution_id=execution.id,
            operator_ctx=UserContext(user_id="", username=payload.requester, role="itsm_webhook"),
            raw_inputs=parsed_inputs,
            override_host_ids=override_ids,
            session_factory=session_factory,
        )
    )
    register_running_task(str(execution.id), task)

    return {
        "execution_id": str(execution.id),
        "workflow_name": wf.name,
        "status": execution.status,
        "target_env": target_env,
        "change_gate_snapshot": gate_snapshot,
    }
