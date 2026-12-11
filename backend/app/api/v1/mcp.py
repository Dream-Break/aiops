import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import encrypt_secret, get_current_user, require_roles
from app.models.asset_bridge import AssetSyncPipeline
from app.models.mcp import MCPConnector
from app.models.user import User, UserRole
from app.schemas.mcp import (
    MCPConnectorCreateRequest,
    MCPConnectorOut,
    MCPConnectorTestOut,
    MCPConnectorUpdateRequest,
    MCPToolInvokeRequest,
    MCPToolInvokeResponse,
    MCPToolSchemaOut,
)
from app.services.audit_service import record_audit
from app.services.mcp.registry import mcp_registry
from app.services.url_guard import validate_connector_url, validate_external_ui_url

router = APIRouter(prefix="/mcp", tags=["mcp"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _to_connector_out(conn: MCPConnector) -> MCPConnectorOut:
    return MCPConnectorOut(
        id=conn.id,
        name=conn.name,
        category=conn.category,
        connector_type=conn.connector_type,
        connection_mode=conn.connection_mode,
        base_url=conn.base_url,
        external_ui_url=conn.external_ui_url,
        has_auth_config=bool(conn.auth_config_ciphertext and conn.auth_config_nonce),
        has_webhook_secret=bool(conn.webhook_secret_ciphertext and conn.webhook_secret_nonce),
        extra_config=conn.extra_config or {},
        enabled=conn.enabled,
        last_health_status=conn.last_health_status,
        last_health_message=conn.last_health_message,
        last_checked_at=conn.last_checked_at,
        created_by=conn.created_by,
        created_at=conn.created_at,
        updated_at=conn.updated_at,
    )


@router.get("/connectors", response_model=list[MCPConnectorOut])
async def list_mcp_connectors(
    category: str | None = Query(default=None),
    connector_type: str | None = Query(default=None),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MCPConnectorOut]:
    stmt = select(MCPConnector).order_by(MCPConnector.created_at.asc())
    if category:
        stmt = stmt.where(MCPConnector.category == category)
    if connector_type:
        stmt = stmt.where(MCPConnector.connector_type == connector_type)
    rows = list((await db.execute(stmt)).scalars().all())
    return [_to_connector_out(r) for r in rows]


@router.post("/connectors", response_model=MCPConnectorOut, status_code=status.HTTP_201_CREATED)
async def create_mcp_connector(
    payload: MCPConnectorCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> MCPConnectorOut:
    dup = (await db.execute(select(MCPConnector).where(MCPConnector.name == payload.name.strip()))).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="MCP 连接器名称已存在")

    ok_url, reason = validate_connector_url(payload.base_url)
    if not ok_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason)

    ok_ui, ui_reason = validate_external_ui_url(payload.external_ui_url)
    if not ok_ui:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ui_reason)

    auth_cipher, auth_nonce = (None, None)
    if payload.auth_config:
        auth_cipher, auth_nonce = encrypt_secret(json.dumps(payload.auth_config, ensure_ascii=False))

    wh_cipher, wh_nonce = (None, None)
    if payload.webhook_secret and payload.webhook_secret.strip():
        wh_cipher, wh_nonce = encrypt_secret(payload.webhook_secret.strip())

    conn = MCPConnector(
        name=payload.name.strip(),
        category=payload.category.value,
        connector_type=payload.connector_type.value,
        connection_mode=payload.connection_mode.value,
        base_url=payload.base_url.strip(),
        external_ui_url=payload.external_ui_url.strip() if payload.external_ui_url else None,
        auth_config_ciphertext=auth_cipher,
        auth_config_nonce=auth_nonce,
        webhook_secret_ciphertext=wh_cipher,
        webhook_secret_nonce=wh_nonce,
        extra_config=payload.extra_config or {},
        enabled=payload.enabled,
        created_by=current_user.id,
    )
    db.add(conn)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="MCP_CONNECTOR_CREATE",
        resource_type="mcp_connector",
        resource_id=str(conn.id),
        risk_level="MEDIUM",
        detail={
            "name": conn.name,
            "category": conn.category,
            "connector_type": conn.connector_type,
            "connection_mode": conn.connection_mode,
        },
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(conn)
    return _to_connector_out(conn)


@router.patch("/connectors/{connector_id}", response_model=MCPConnectorOut)
async def update_mcp_connector(
    connector_id: uuid.UUID,
    payload: MCPConnectorUpdateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> MCPConnectorOut:
    conn = (await db.execute(select(MCPConnector).where(MCPConnector.id == connector_id))).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP 连接器不存在")

    if payload.name is not None and payload.name.strip() != conn.name:
        dup = (await db.execute(select(MCPConnector).where(MCPConnector.name == payload.name.strip()))).scalar_one_or_none()
        if dup is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="MCP 连接器名称已被占用")
        conn.name = payload.name.strip()

    if payload.base_url is not None:
        ok_url, reason = validate_connector_url(payload.base_url)
        if not ok_url:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason)
        conn.base_url = payload.base_url.strip()

    if payload.external_ui_url is not None:
        ok_ui, ui_reason = validate_external_ui_url(payload.external_ui_url)
        if not ok_ui:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=ui_reason)
        conn.external_ui_url = payload.external_ui_url.strip() or None

    if payload.category is not None:
        conn.category = payload.category.value
    if payload.connector_type is not None:
        conn.connector_type = payload.connector_type.value
    if payload.connection_mode is not None:
        conn.connection_mode = payload.connection_mode.value
    if payload.extra_config is not None:
        conn.extra_config = payload.extra_config
    if payload.enabled is not None:
        conn.enabled = payload.enabled

    if payload.clear_auth_config:
        conn.auth_config_ciphertext = None
        conn.auth_config_nonce = None
    elif payload.auth_config is not None:
        conn.auth_config_ciphertext, conn.auth_config_nonce = encrypt_secret(
            json.dumps(payload.auth_config, ensure_ascii=False)
        )

    if payload.clear_webhook_secret:
        conn.webhook_secret_ciphertext = None
        conn.webhook_secret_nonce = None
    elif payload.webhook_secret is not None and payload.webhook_secret.strip():
        conn.webhook_secret_ciphertext, conn.webhook_secret_nonce = encrypt_secret(payload.webhook_secret.strip())

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="MCP_CONNECTOR_UPDATE",
        resource_type="mcp_connector",
        resource_id=str(conn.id),
        risk_level="MEDIUM",
        detail={"name": conn.name, "connection_mode": conn.connection_mode},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(conn)
    return _to_connector_out(conn)


@router.delete("/connectors/{connector_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mcp_connector(
    connector_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    conn = (await db.execute(select(MCPConnector).where(MCPConnector.id == connector_id))).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP 连接器不存在")

    ref_count = int(
        (
            await db.execute(
                select(func.count(AssetSyncPipeline.id)).where(AssetSyncPipeline.source_connector_id == connector_id)
            )
        ).scalar_one()
    )
    if ref_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"该连接器正被 {ref_count} 个资产同步管道引用，请先解绑或删除关联管道",
        )

    name = conn.name
    await db.delete(conn)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="MCP_CONNECTOR_DELETE",
        resource_type="mcp_connector",
        resource_id=str(connector_id),
        risk_level="MEDIUM",
        detail={"name": name},
        client_ip=_client_ip(request),
    )
    await db.commit()


@router.post("/connectors/{connector_id}/test", response_model=MCPConnectorTestOut)
async def test_mcp_connector(
    connector_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> MCPConnectorTestOut:
    conn = (await db.execute(select(MCPConnector).where(MCPConnector.id == connector_id))).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP 连接器不存在")

    res = await mcp_registry.test_connector(db, conn)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="MCP_CONNECTOR_TEST",
        resource_type="mcp_connector",
        resource_id=str(conn.id),
        risk_level="LOW",
        detail={"name": conn.name, "ok": res["ok"], "status": res["status"]},
        client_ip=_client_ip(request),
    )
    await db.commit()
    return MCPConnectorTestOut(**res)


@router.get("/tools", response_model=list[MCPToolSchemaOut])
async def list_mcp_tools(
    category: str | None = Query(default=None),
    permission_level: str | None = Query(default=None),
    connector_id: uuid.UUID | None = Query(default=None),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MCPToolSchemaOut]:
    items = await mcp_registry.list_tools(
        db,
        category=category,
        permission_level=permission_level,
        connector_id=connector_id,
        enabled_only=True,
    )
    return [MCPToolSchemaOut(**t) for t in items]


@router.post("/tools/invoke", response_model=MCPToolInvokeResponse)
async def invoke_mcp_tool(
    payload: MCPToolInvokeRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MCPToolInvokeResponse:
    res = await mcp_registry.invoke_tool(
        db,
        connector_id=payload.connector_id,
        tool_name=payload.tool_name,
        arguments=payload.arguments,
        actor_id=current_user.id,
        actor_name=current_user.username,
        actor_role=current_user.role,
        client_ip=_client_ip(request),
        source="mcp_console",
    )
    return MCPToolInvokeResponse(**res)
