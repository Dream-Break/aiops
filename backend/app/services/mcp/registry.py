import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.security import decrypt_secret
from app.models.mcp import ConnectionMode, MCPConnector, MCPConnectorType, MCPHealthStatus
from app.models.user import UserRole
from app.services.audit_service import record_audit
from app.services.mcp.adapters import BUILTIN_TOOL_CATALOG, execute_builtin_tool, test_builtin_connector
from app.services.mcp.custom_mcp import (
    discover_custom_mcp_tools,
    invoke_custom_mcp_tool,
    resolve_custom_tool_permission,
)


def _decrypt_auth_config(connector: MCPConnector) -> dict[str, Any]:
    if not connector.auth_config_ciphertext or not connector.auth_config_nonce:
        return {}
    try:
        raw = decrypt_secret(connector.auth_config_ciphertext, connector.auth_config_nonce)
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


class MCPToolRegistry:
    """Unified MCP tool registry & RBAC-enforced execution gateway."""

    async def list_tools(
        self,
        db: AsyncSession,
        *,
        category: str | None = None,
        permission_level: str | None = None,
        connector_id: uuid.UUID | None = None,
        enabled_only: bool = True,
    ) -> list[dict[str, Any]]:
        stmt = select(MCPConnector).order_by(MCPConnector.created_at.asc())
        if enabled_only:
            stmt = stmt.where(MCPConnector.enabled.is_(True))
        if category:
            stmt = stmt.where(MCPConnector.category == category)
        if connector_id:
            stmt = stmt.where(MCPConnector.id == connector_id)

        connectors = list((await db.execute(stmt)).scalars().all())
        tools: list[dict[str, Any]] = []

        for conn in connectors:
            if conn.connector_type == MCPConnectorType.CUSTOM_MCP_HTTP.value:
                cached = (conn.extra_config or {}).get("discovered_tools")
                if isinstance(cached, list) and cached:
                    raw_defs = [
                        {
                            "name": str(t["name"]),
                            "description": str(t.get("description") or "外部自定义 MCP Tool"),
                            "permission_level": resolve_custom_tool_permission(conn, str(t["name"])),
                            "input_schema": t.get("input_schema") or {"type": "object"},
                        }
                        for t in cached
                        if isinstance(t, dict) and t.get("name")
                    ]
                else:
                    auth_cfg = _decrypt_auth_config(conn)
                    try:
                        raw_defs = await discover_custom_mcp_tools(conn, auth_cfg)
                    except Exception:
                        raw_defs = []
            else:
                raw_defs = BUILTIN_TOOL_CATALOG.get(conn.connector_type, [])

            for td in raw_defs:
                perm = str(td.get("permission_level") or "READ").upper()
                if permission_level and perm != permission_level.upper():
                    continue
                tools.append(
                    {
                        "tool_id": f"{conn.connector_type}.{td['name']}",
                        "connector_id": str(conn.id),
                        "connector_name": conn.name,
                        "connector_type": conn.connector_type,
                        "category": conn.category,
                        "connection_mode": conn.connection_mode,
                        "name": td["name"],
                        "description": td["description"],
                        "permission_level": perm,
                        "input_schema": td.get("input_schema") or {"type": "object"},
                    }
                )
        return tools

    async def resolve_tool_permission(
        self,
        db: AsyncSession,
        *,
        connector_id: uuid.UUID,
        tool_name: str,
    ) -> tuple[MCPConnector, dict[str, Any]]:
        conn = (await db.execute(select(MCPConnector).where(MCPConnector.id == connector_id))).scalar_one_or_none()
        if conn is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标 MCP 连接器不存在")
        if not conn.enabled:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"MCP 连接器 [{conn.name}] 已停用")

        if conn.connector_type == MCPConnectorType.CUSTOM_MCP_HTTP.value:
            extra = conn.extra_config or {}
            perm_map = extra.get("tool_permissions") or {}
            if extra.get("require_explicit_authorization") and tool_name not in perm_map:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"自定义 MCP 工具 [{tool_name}] 尚未获得 admin 显式读写权限授权",
                )
            discovered = extra.get("discovered_tools") or []
            matched = next((t for t in discovered if isinstance(t, dict) and t.get("name") == tool_name), None)
            perm = resolve_custom_tool_permission(conn, tool_name)
            tool_meta = {
                "name": tool_name,
                "description": (matched or {}).get("description") or "外部自定义 MCP Tool",
                "permission_level": perm,
                "input_schema": (matched or {}).get("input_schema") or {"type": "object"},
            }
            return conn, tool_meta

        catalog = BUILTIN_TOOL_CATALOG.get(conn.connector_type, [])
        matched = next((t for t in catalog if t["name"] == tool_name), None)
        if matched is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"连接器 [{conn.name}] ({conn.connector_type}) 未定义工具 [{tool_name}]",
            )
        return conn, matched

    async def test_connector(self, db: AsyncSession, connector: MCPConnector) -> dict[str, Any]:
        t0 = time.perf_counter()
        auth_cfg = _decrypt_auth_config(connector)
        discovered_count: int | None = None

        if connector.connector_type == MCPConnectorType.CUSTOM_MCP_HTTP.value:
            try:
                tools = await discover_custom_mcp_tools(connector, auth_cfg)
                extra = dict(connector.extra_config or {})
                extra["discovered_tools"] = tools
                connector.extra_config = extra
                flag_modified(connector, "extra_config")
                discovered_count = len(tools)
                ok = True
                msg = (
                    f"Demo Mock MCP 连通正常，已发现 {len(tools)} 个工具"
                    if connector.connection_mode == ConnectionMode.DEMO_MOCK.value
                    else f"Custom MCP 实时连通成功，已发现 {len(tools)} 个工具"
                )
            except Exception as exc:
                ok = False
                msg = f"Custom MCP 探测失败（{type(exc).__name__}）"
        else:
            ok, msg = await test_builtin_connector(connector, auth_cfg)
            discovered_count = len(BUILTIN_TOOL_CATALOG.get(connector.connector_type, []))

        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        connector.last_health_status = MCPHealthStatus.OK.value if ok else MCPHealthStatus.ERROR.value
        connector.last_health_message = msg[:500]
        connector.last_checked_at = datetime.now(timezone.utc)
        await db.flush()

        return {
            "connector_id": connector.id,
            "name": connector.name,
            "connection_mode": connector.connection_mode,
            "ok": ok,
            "status": connector.last_health_status,
            "latency_ms": latency_ms,
            "discovered_tools_count": discovered_count,
            "message": msg,
            "checked_at": connector.last_checked_at,
        }

    async def invoke_tool(
        self,
        db: AsyncSession,
        *,
        connector_id: uuid.UUID,
        tool_name: str,
        arguments: dict[str, Any] | None,
        actor_id: uuid.UUID | None,
        actor_name: str,
        actor_role: str,
        client_ip: str | None = None,
        source: str = "api",
        audit_read: bool = True,
        commit_audit: bool = True,
    ) -> dict[str, Any]:
        conn, tool_meta = await self.resolve_tool_permission(
            db, connector_id=connector_id, tool_name=tool_name
        )
        perm = str(tool_meta["permission_level"]).upper()

        # RBAC boundary: READ -> all 4 roles; WRITE -> admin / operator (plus gate-verified workflow_dag webhook)
        allowed_write_roles = {UserRole.ADMIN.value, UserRole.OPERATOR.value}
        if source == "workflow_dag":
            allowed_write_roles.add("itsm_webhook")
        if perm == "WRITE" and actor_role not in allowed_write_roles:
            await record_audit(
                db,
                actor_id=actor_id,
                actor_name=actor_name,
                action="MCP_TOOL_RBAC_DENIED",
                resource_type="mcp_connector",
                resource_id=str(conn.id),
                risk_level="HIGH",
                detail={"connector": conn.name, "tool": tool_name, "permission_level": perm, "role": actor_role},
                client_ip=client_ip,
            )
            if commit_audit:
                await db.commit()
            else:
                await db.flush()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"权限不足：角色 [{actor_role}] 无权调用 WRITE 级 MCP 工具 [{tool_name}]",
            )

        auth_cfg = _decrypt_auth_config(conn)
        args = arguments or {}
        t0 = time.perf_counter()
        try:
            if conn.connector_type == MCPConnectorType.CUSTOM_MCP_HTTP.value:
                result = await invoke_custom_mcp_tool(conn, auth_cfg, tool_name, args)
            else:
                result = await execute_builtin_tool(conn, auth_cfg, tool_name, args)
        except HTTPException:
            raise
        except ValueError as exc:
            await record_audit(
                db,
                actor_id=actor_id,
                actor_name=actor_name,
                action="MCP_TOOL_INPUT_BLOCKED",
                resource_type="mcp_connector",
                resource_id=str(conn.id),
                risk_level="HIGH",
                detail={
                    "connector": conn.name,
                    "tool": tool_name,
                    "permission_level": perm,
                    "source": source,
                    "reason": str(exc)[:300],
                },
                client_ip=client_ip,
            )
            if commit_audit:
                await db.commit()
            else:
                await db.flush()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"参数安全校验拦截：{exc}",
            ) from exc
        except Exception as exc:
            await record_audit(
                db,
                actor_id=actor_id,
                actor_name=actor_name,
                action="MCP_TOOL_INVOKE_ERROR",
                resource_type="mcp_connector",
                resource_id=str(conn.id),
                risk_level="MEDIUM" if perm == "WRITE" else "LOW",
                detail={
                    "connector": conn.name,
                    "tool": tool_name,
                    "permission_level": perm,
                    "source": source,
                    "error_type": type(exc).__name__,
                },
                client_ip=client_ip,
            )
            if commit_audit:
                await db.commit()
            else:
                await db.flush()
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"MCP 工具调用失败（{type(exc).__name__}）",
            ) from exc

        duration_ms = max(1, int((time.perf_counter() - t0) * 1000))
        if perm == "WRITE" or audit_read:
            await record_audit(
                db,
                actor_id=actor_id,
                actor_name=actor_name,
                action="MCP_TOOL_INVOKE",
                resource_type="mcp_connector",
                resource_id=str(conn.id),
                risk_level="MEDIUM" if perm == "WRITE" else "LOW",
                detail={
                    "connector": conn.name,
                    "connector_type": conn.connector_type,
                    "connection_mode": conn.connection_mode,
                    "tool": tool_name,
                    "permission_level": perm,
                    "source": source,
                    "duration_ms": duration_ms,
                },
                client_ip=client_ip,
            )
            if commit_audit:
                await db.commit()
            else:
                await db.flush()

        return {
            "tool_id": f"{conn.connector_type}.{tool_name}",
            "connector_id": str(conn.id),
            "connector_name": conn.name,
            "connector_type": conn.connector_type,
            "connection_mode": conn.connection_mode,
            "permission_level": perm,
            "ok": True,
            "duration_ms": duration_ms,
            "result": result,
        }


mcp_registry = MCPToolRegistry()
