import re
import time
import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.agent import AIAgent
from app.models.asset import Host, OsFamily
from app.models.audit import AuditLog
from app.models.execution import ExecutionStatus, JobExecution
from app.models.mcp import MCPConnector, UnifiedAlert
from app.models.script import AccessMode, ScriptAsset, ScriptStatus, ScriptVersion
from app.models.user import User, UserRole
from app.models.workflow import WorkflowStatus, WorkflowTemplate
from app.services.audit_service import _sanitize_detail, record_audit
from app.services.execution_guard import redact_secrets, render_script_with_params, scan_rendered_script
from app.services.executor import LocalVaultProvider, RenderedScript, SSHExecutor, TargetHost, UserContext, WinRMExecutor
from app.services.mcp.registry import mcp_registry
from app.services.script_lifecycle import verify_version_integrity

MAX_AGENT_STEPS = 6

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{6,}")
_PRIVKEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|secret|api_key|access_token|private_key|ssh_key|token)\s*([:=])\s*(['\"]?)([^\s'\",;}{]{3,})\3"
)
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b")


def sanitize_for_llm(data: Any, extra_secrets: list[str] | None = None) -> Any:
    """Scrub secrets from arbitrary strings, dicts, or lists before LLM prompts or DB persistence."""
    if isinstance(data, str):
        text = redact_secrets(data, extra_secrets or [])
        text = _PRIVKEY_RE.sub("***PRIVATE_KEY_REDACTED***", text)
        text = _BEARER_RE.sub("Bearer ***REDACTED***", text)
        text = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}***REDACTED***", text)
        text = _SK_TOKEN_RE.sub("***REDACTED***", text)
        return text
    if isinstance(data, dict):
        sanitized = _sanitize_detail(data)
        return {k: sanitize_for_llm(v, extra_secrets) for k, v in sanitized.items()}
    if isinstance(data, list):
        return [sanitize_for_llm(item, extra_secrets) for item in data]
    return data


BUILTIN_PLATFORM_TOOLS: list[dict[str, Any]] = [
    {
        "tool_id": "platform.search_hosts",
        "connector_id": "platform",
        "connector_name": "AI Ops CMDB 主机库",
        "connector_type": "platform",
        "category": "cmdb",
        "connection_mode": "live",
        "name": "search_hosts",
        "description": "检索平台纳管主机列表、环境标签(DEV/UAT/PRD)、在线状态与业务标签（只读，不含凭证）",
        "permission_level": "READ",
        "input_schema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string"},
                "env_tag": {"type": "string", "enum": ["DEV", "TEST", "UAT", "PRD"]},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "tool_id": "platform.list_unified_alerts",
        "connector_id": "platform",
        "connector_name": "AI Ops 统一告警中心",
        "connector_type": "platform",
        "category": "monitoring",
        "connection_mode": "live",
        "name": "list_unified_alerts",
        "description": "查询统一告警事件列表（支持按严重等级、状态或主机名过滤）",
        "permission_level": "READ",
        "input_schema": {
            "type": "object",
            "properties": {
                "hostname": {"type": "string"},
                "severity": {"type": "string", "enum": ["CRITICAL", "HIGH", "WARNING", "INFO"]},
                "status": {"type": "string", "enum": ["FIRING", "ACKED", "RESOLVED"]},
                "limit": {"type": "integer", "default": 15},
            },
        },
    },
    {
        "tool_id": "platform.list_published_scripts",
        "connector_id": "platform",
        "connector_name": "AI Ops 脚本治理库",
        "connector_type": "platform",
        "category": "automation",
        "connection_mode": "live",
        "name": "list_published_scripts",
        "description": "查询已完成评审与非生产实测的已定稿(PUBLISHED)脚本清单，用于只读诊断或推荐处置卡片",
        "permission_level": "READ",
        "input_schema": {
            "type": "object",
            "properties": {
                "access_mode": {"type": "string", "enum": ["read_only", "write_change"]},
                "keyword": {"type": "string"},
            },
        },
    },
    {
        "tool_id": "platform.list_published_workflows",
        "connector_id": "platform",
        "connector_name": "AI Ops 编排模板库",
        "connector_type": "platform",
        "category": "automation",
        "connection_mode": "live",
        "name": "list_published_workflows",
        "description": "查询已定稿(PUBLISHED)的 DAG 编排模板清单，用于向操作员推荐受控修复编排卡片",
        "permission_level": "READ",
        "input_schema": {"type": "object", "properties": {"keyword": {"type": "string"}}},
    },
    {
        "tool_id": "platform.get_recent_executions",
        "connector_id": "platform",
        "connector_name": "AI Ops 作业执行历史",
        "connector_type": "platform",
        "category": "execution",
        "connection_mode": "live",
        "name": "get_recent_executions",
        "description": "查询近期作业执行状态与脱敏失败摘要",
        "permission_level": "READ",
        "input_schema": {
            "type": "object",
            "properties": {"status": {"type": "string"}, "limit": {"type": "integer", "default": 10}},
        },
    },
    {
        "tool_id": "platform.list_audit_logs",
        "connector_id": "platform",
        "connector_name": "AI Ops 全量审计中心",
        "connector_type": "platform",
        "category": "audit",
        "connection_mode": "live",
        "name": "list_audit_logs",
        "description": "只读查询近期安全拦截、变更门禁与账号合规审计事件（已脱敏）",
        "permission_level": "READ",
        "input_schema": {
            "type": "object",
            "properties": {
                "risk_level": {"type": "string", "enum": ["LOW", "MEDIUM", "HIGH", "CRITICAL"]},
                "limit": {"type": "integer", "default": 15},
            },
        },
    },
]

READONLY_DIAG_TOOL_DEF: dict[str, Any] = {
    "tool_id": "platform.run_readonly_diagnostic_script",
    "connector_id": "platform",
    "connector_name": "AI Ops 受控只读执行通道",
    "connector_type": "platform",
    "category": "execution",
    "connection_mode": "live",
    "name": "run_readonly_diagnostic_script",
    "description": "在指定主机上运行已定稿(PUBLISHED)且标记为只读(read_only)的诊断脚本（三重安全硬锁校验）",
    "permission_level": "READ",
    "input_schema": {
        "type": "object",
        "properties": {
            "script_version_id": {"type": "string"},
            "host_ids": {"type": "array", "items": {"type": "string"}},
            "input_params": {"type": "object"},
        },
        "required": ["script_version_id", "host_ids"],
    },
}


class ReadOnlyToolDispatcher:
    """Physical read-only isolation boundary for the M3 Agent Copilot.

    WRITE MCP tools and write_change scripts are NEVER exposed or executable here.
    """

    async def list_readonly_tools(
        self,
        db: AsyncSession,
        *,
        actor_role: str,
        agent: AIAgent | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        all_mcp_tools = await mcp_registry.list_tools(db, enabled_only=True)
        readonly_mcp = [t for t in all_mcp_tools if str(t.get("permission_level") or "").upper() == "READ"]
        excluded_write_count = len(all_mcp_tools) - len(readonly_mcp)

        catalog: list[dict[str, Any]] = [
            t
            for t in BUILTIN_PLATFORM_TOOLS
            if not (t["tool_id"] == "platform.list_audit_logs" and actor_role == UserRole.OPERATOR.value)
        ]
        allow_script_exec = actor_role in (UserRole.ADMIN.value, UserRole.OPERATOR.value) and (
            agent is None or bool(agent.allow_readonly_script_exec)
        )
        if allow_script_exec:
            catalog.append(READONLY_DIAG_TOOL_DEF)
        catalog.extend(readonly_mcp)

        if agent is not None and agent.allowed_tool_categories:
            allowed_cats = {str(c).lower() for c in agent.allowed_tool_categories}
            catalog = [
                t
                for t in catalog
                if str(t.get("category") or "").lower() in allowed_cats
                or (t["tool_id"] == "platform.run_readonly_diagnostic_script" and allow_script_exec)
            ]
        return catalog, excluded_write_count

    async def _enforce_agent_category(
        self,
        db: AsyncSession,
        *,
        tool_id: str,
        category: str,
        actor: User,
        client_ip: str | None,
        agent: AIAgent | None,
    ) -> None:
        if agent is None or not agent.allowed_tool_categories:
            return
        if tool_id == "platform.run_readonly_diagnostic_script" and agent.allow_readonly_script_exec:
            return
        allowed_cats = {str(c).lower() for c in agent.allowed_tool_categories}
        if str(category or "").lower() not in allowed_cats:
            await record_audit(
                db,
                actor_id=actor.id,
                actor_name=actor.username,
                action="AI_COPILOT_RBAC_DENIED",
                resource_type="ai_agent",
                resource_id=str(agent.id),
                risk_level="HIGH",
                detail={"agent_slug": agent.slug, "tool_id": tool_id, "category": category, "reason": "category_not_allowed"},
                client_ip=client_ip,
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"智能体策略拦截：[{agent.name}] 无权调用分类为 [{category}] 的工具 [{tool_id}]",
            )

    async def dispatch(
        self,
        db: AsyncSession,
        *,
        tool_id: str,
        arguments: dict[str, Any] | None,
        actor: User,
        connector_id: uuid.UUID | None = None,
        client_ip: str | None = None,
        agent: AIAgent | None = None,
    ) -> dict[str, Any]:
        args = arguments or {}
        t0 = time.perf_counter()

        builtin_meta = next((t for t in BUILTIN_PLATFORM_TOOLS if t["tool_id"] == tool_id), None)
        if builtin_meta is not None:
            await self._enforce_agent_category(
                db,
                tool_id=tool_id,
                category=str(builtin_meta.get("category") or ""),
                actor=actor,
                client_ip=client_ip,
                agent=agent,
            )

        # 1. Built-in platform read-only tools
        if tool_id == "platform.search_hosts":
            stmt = select(Host).order_by(Host.updated_at.desc())
            kw = str(args.get("keyword") or "").strip()
            env_tag = str(args.get("env_tag") or "").strip().upper()
            if kw:
                like = f"%{kw}%"
                stmt = stmt.where(or_(Host.hostname.ilike(like), Host.ci_id.ilike(like), Host.ip.ilike(like)))
            if env_tag in ("DEV", "TEST", "UAT", "PRD"):
                stmt = stmt.where(Host.env_tag == env_tag)
            limit = max(1, min(50, int(args.get("limit") or 20)))
            hosts = list((await db.execute(stmt.limit(limit))).scalars().all())
            out = {
                "total": len(hosts),
                "hosts": [
                    {
                        "id": str(h.id),
                        "ci_id": h.ci_id,
                        "hostname": h.hostname,
                        "ip": h.ip,
                        "port": h.port,
                        "os_family": h.os_family,
                        "os_distro": h.os_distro,
                        "env_tag": h.env_tag,
                        "status": h.status,
                        "tags": h.tags or {},
                    }
                    for h in hosts
                ],
            }
            return self._wrap_ok(tool_id, t0, out)

        if tool_id == "platform.list_unified_alerts":
            stmt = select(UnifiedAlert).order_by(UnifiedAlert.fired_at.desc())
            hn = str(args.get("hostname") or "").strip()
            sev = str(args.get("severity") or "").strip().upper()
            st = str(args.get("status") or "").strip().upper()
            if hn:
                like = f"%{hn}%"
                stmt = stmt.where(or_(UnifiedAlert.hostname.ilike(like), UnifiedAlert.host_ci_id.ilike(like)))
            if sev in ("CRITICAL", "HIGH", "WARNING", "INFO"):
                stmt = stmt.where(UnifiedAlert.severity == sev)
            if st in ("FIRING", "ACKED", "RESOLVED"):
                stmt = stmt.where(UnifiedAlert.status == st)
            limit = max(1, min(50, int(args.get("limit") or 15)))
            rows = list((await db.execute(stmt.limit(limit))).scalars().all())
            out = {
                "total": len(rows),
                "alerts": [
                    {
                        "id": str(a.id),
                        "title": a.title,
                        "severity": a.severity,
                        "status": a.status,
                        "source_type": a.source_type,
                        "hostname": a.hostname,
                        "host_ci_id": a.host_ci_id,
                        "env_tag": a.env_tag,
                        "metric_summary": a.metric_summary or {},
                        "fired_at": a.fired_at.isoformat(),
                    }
                    for a in rows
                ],
            }
            return self._wrap_ok(tool_id, t0, out)

        if tool_id == "platform.list_published_scripts":
            stmt = (
                select(ScriptVersion)
                .join(ScriptAsset, ScriptVersion.asset_id == ScriptAsset.id)
                .options(selectinload(ScriptVersion.asset))
                .where(ScriptVersion.status == ScriptStatus.PUBLISHED.value)
                .order_by(ScriptVersion.published_at.desc())
            )
            am = str(args.get("access_mode") or "").strip()
            kw = str(args.get("keyword") or "").strip()
            if am in (AccessMode.READ_ONLY.value, AccessMode.WRITE_CHANGE.value):
                stmt = stmt.where(ScriptAsset.access_mode == am)
            if kw:
                like = f"%{kw}%"
                stmt = stmt.where(or_(ScriptAsset.name.ilike(like), ScriptAsset.description.ilike(like)))
            versions = list((await db.execute(stmt.limit(30))).scalars().all())
            out = {
                "total": len(versions),
                "scripts": [
                    {
                        "asset_id": str(v.asset_id),
                        "version_id": str(v.id),
                        "name": v.asset.name if v.asset else "",
                        "description": v.asset.description if v.asset else "",
                        "version": v.version,
                        "category": v.asset.category if v.asset else "",
                        "language": v.asset.language if v.asset else "",
                        "os_family": v.asset.os_family if v.asset else "",
                        "access_mode": v.asset.access_mode if v.asset else "",
                    }
                    for v in versions
                ],
            }
            return self._wrap_ok(tool_id, t0, out)

        if tool_id == "platform.list_published_workflows":
            stmt = (
                select(WorkflowTemplate)
                .where(WorkflowTemplate.status == WorkflowStatus.PUBLISHED.value)
                .order_by(WorkflowTemplate.published_at.desc())
            )
            kw = str(args.get("keyword") or "").strip()
            if kw:
                like = f"%{kw}%"
                stmt = stmt.where(or_(WorkflowTemplate.name.ilike(like), WorkflowTemplate.description.ilike(like)))
            wfs = list((await db.execute(stmt.limit(20))).scalars().all())
            out = {
                "total": len(wfs),
                "workflows": [
                    {
                        "workflow_id": str(w.id),
                        "name": w.name,
                        "description": w.description,
                        "version": w.version,
                        "node_count": len((w.dag_definition or {}).get("nodes") or []),
                    }
                    for w in wfs
                ],
            }
            return self._wrap_ok(tool_id, t0, out)

        if tool_id == "platform.get_recent_executions":
            stmt = select(JobExecution).options(selectinload(JobExecution.host_tasks)).order_by(
                JobExecution.created_at.desc()
            )
            st = str(args.get("status") or "").strip().upper()
            if st in {s.value for s in ExecutionStatus}:
                stmt = stmt.where(JobExecution.status == st)
            limit = max(1, min(20, int(args.get("limit") or 10)))
            rows = list((await db.execute(stmt.limit(limit))).scalars().all())
            out = {
                "total": len(rows),
                "executions": [
                    {
                        "id": str(e.id),
                        "exec_type": e.exec_type,
                        "status": e.status,
                        "target_env": e.target_env,
                        "itsm_ticket_id": e.itsm_ticket_id,
                        "created_at": e.created_at.isoformat(),
                        "host_task_count": len(e.host_tasks or []),
                        "failed_hosts": [
                            {
                                "hostname": t.host_hostname,
                                "exit_code": t.exit_code,
                                "error": sanitize_for_llm((t.error_message or t.stderr_log or "")[:300]),
                            }
                            for t in (e.host_tasks or [])
                            if t.status in (ExecutionStatus.FAILED.value, ExecutionStatus.BLOCKED.value)
                        ],
                    }
                    for e in rows
                ],
            }
            return self._wrap_ok(tool_id, t0, out)

        if tool_id == "platform.list_audit_logs":
            if actor.role not in (UserRole.ADMIN.value, UserRole.AUDITOR.value, UserRole.REVIEWER.value):
                await record_audit(
                    db,
                    actor_id=actor.id,
                    actor_name=actor.username,
                    action="AI_COPILOT_RBAC_DENIED",
                    resource_type="audit_log",
                    risk_level="HIGH",
                    detail={"tool_id": tool_id, "role": actor.role},
                    client_ip=client_ip,
                )
                await db.commit()
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"权限不足：角色 [{actor.role}] 无权通过 AI 助手查阅全量审计日志",
                )
            stmt = select(AuditLog).order_by(AuditLog.created_at.desc())
            rl = str(args.get("risk_level") or "").strip().upper()
            if rl in ("LOW", "MEDIUM", "HIGH", "CRITICAL"):
                stmt = stmt.where(AuditLog.risk_level == rl)
            limit = max(1, min(30, int(args.get("limit") or 15)))
            rows = list((await db.execute(stmt.limit(limit))).scalars().all())
            out = {
                "total": len(rows),
                "audit_logs": [
                    {
                        "id": str(a.id),
                        "actor_name": a.actor_name,
                        "action": a.action,
                        "resource_type": a.resource_type,
                        "env_tag": a.env_tag,
                        "risk_level": a.risk_level,
                        "detail": sanitize_for_llm(a.detail or {}),
                        "created_at": a.created_at.isoformat(),
                    }
                    for a in rows
                ],
            }
            return self._wrap_ok(tool_id, t0, out)

        if tool_id == "platform.run_readonly_diagnostic_script":
            if agent is not None and not agent.allow_readonly_script_exec:
                await record_audit(
                    db,
                    actor_id=actor.id,
                    actor_name=actor.username,
                    action="AI_COPILOT_RBAC_DENIED",
                    resource_type="ai_agent",
                    resource_id=str(agent.id),
                    risk_level="HIGH",
                    detail={"agent_slug": agent.slug, "reason": "agent_forbids_script_exec"},
                    client_ip=client_ip,
                )
                await db.commit()
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"智能体策略拦截：[{agent.name}] 已禁用只读诊断脚本执行权限",
                )
            return await self._run_readonly_diag_script(db, args=args, actor=actor, client_ip=client_ip, t0=t0)

        # 2. M2 MCP Read-Only Tools (WRITE tools physically rejected)
        return await self._dispatch_mcp_readonly(
            db,
            tool_id=tool_id,
            connector_id=connector_id,
            args=args,
            actor=actor,
            client_ip=client_ip,
            t0=t0,
            agent=agent,
        )

    async def _run_readonly_diag_script(
        self,
        db: AsyncSession,
        *,
        args: dict[str, Any],
        actor: User,
        client_ip: str | None,
        t0: float,
    ) -> dict[str, Any]:
        # Hard Lock 1: Role check (only admin/operator may invoke live SSH/WinRM readonly diag)
        if actor.role not in (UserRole.ADMIN.value, UserRole.OPERATOR.value):
            await record_audit(
                db,
                actor_id=actor.id,
                actor_name=actor.username,
                action="AI_COPILOT_RBAC_DENIED",
                resource_type="ai_copilot",
                risk_level="HIGH",
                detail={"tool_id": "platform.run_readonly_diagnostic_script", "role": actor.role},
                client_ip=client_ip,
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"权限不足：角色 [{actor.role}] 无权通过 AI 助手触发主机只读诊断脚本",
            )

        ver_raw = str(args.get("script_version_id") or "").strip()
        host_ids_raw = args.get("host_ids") or []
        if not ver_raw or not host_ids_raw:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="缺少 script_version_id 或 host_ids")

        try:
            ver_uuid = uuid.UUID(ver_raw)
            host_uuids = [uuid.UUID(str(h)) for h in host_ids_raw[:5]]
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="UUID 格式非法") from exc

        ver = (
            await db.execute(
                select(ScriptVersion).options(selectinload(ScriptVersion.asset)).where(ScriptVersion.id == ver_uuid)
            )
        ).scalar_one_or_none()
        if ver is None or ver.asset is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标诊断脚本版本不存在")

        # Hard Lock 2: Must be PUBLISHED + read_only
        if ver.status != ScriptStatus.PUBLISHED.value or ver.asset.access_mode != AccessMode.READ_ONLY.value:
            await record_audit(
                db,
                actor_id=actor.id,
                actor_name=actor.username,
                action="AI_COPILOT_WRITE_BLOCKED",
                resource_type="script_version",
                resource_id=str(ver.id),
                risk_level="CRITICAL",
                detail={
                    "reason": "non_published_or_write_script",
                    "status": ver.status,
                    "access_mode": ver.asset.access_mode,
                    "asset_name": ver.asset.name,
                },
                client_ip=client_ip,
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"物理只读隔离拦截：脚本 {ver.asset.name} ({ver.version}) 状态为 [{ver.status}] / "
                    f"模式为 [{ver.asset.access_mode}]，仅允许执行已定稿(PUBLISHED)的只读(read_only)诊断脚本！"
                ),
            )

        # Hard Lock 3: Integrity + render + secondary command guard
        verify_version_integrity(ver)
        rendered_text, rendered_sha, _, secret_vals = render_script_with_params(
            content=ver.content,
            language=ver.asset.language,
            params_schema=ver.params_schema,
            raw_params=args.get("input_params") if isinstance(args.get("input_params"), dict) else {},
        )
        post_scan = scan_rendered_script(rendered_text, ver.asset.language)
        if post_scan["has_block"] or post_scan["has_confirm"]:
            await record_audit(
                db,
                actor_id=actor.id,
                actor_name=actor.username,
                action="AI_COPILOT_WRITE_BLOCKED",
                resource_type="script_version",
                resource_id=str(ver.id),
                risk_level="CRITICAL",
                detail={"reason": "command_guard_hit", "findings": post_scan["findings"]},
                client_ip=client_ip,
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="安全护栏拦截：只读诊断脚本渲染后命中高危或需确认指令，已阻断 AI 直通执行",
            )

        hosts = list((await db.execute(select(Host).where(Host.id.in_(host_uuids)))).scalars().all())
        if not hosts:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标主机不存在")

        vault = LocalVaultProvider(db)
        op_ctx = UserContext(user_id=str(actor.id), username=actor.username, role=actor.role)
        rendered_obj = RenderedScript(language=ver.asset.language, content=rendered_text, sha256=rendered_sha)

        async def _noop_stream(_: Any) -> None:
            return None

        results: list[dict[str, Any]] = []
        for h in hosts:
            target = TargetHost(
                host_id=str(h.id),
                ci_id=h.ci_id,
                hostname=h.hostname,
                ip=h.ip,
                port=h.port,
                os_family=h.os_family,
                env_tag=h.env_tag,
            )
            if h.credential_id is None:
                results.append({"hostname": h.hostname, "env_tag": h.env_tag, "ok": False, "error": "主机未绑定凭证"})
                continue
            cred = await vault.resolve(str(h.credential_id), target, op_ctx)
            executor = WinRMExecutor() if h.os_family == OsFamily.WINDOWS.value else SSHExecutor()
            res = await executor.execute_script(
                target=target,
                cred=cred,
                script=rendered_obj,
                timeout_sec=30,
                stream_callback=_noop_stream,
            )
            results.append(
                {
                    "hostname": h.hostname,
                    "env_tag": h.env_tag,
                    "ok": res.exit_code == 0,
                    "exit_code": res.exit_code,
                    "stdout": sanitize_for_llm((res.stdout or "")[-2000:], secret_vals),
                    "stderr": sanitize_for_llm((res.stderr or "")[-1000:], secret_vals),
                }
            )

        await record_audit(
            db,
            actor_id=actor.id,
            actor_name=actor.username,
            action="AI_COPILOT_READONLY_DIAG",
            resource_type="script_version",
            resource_id=str(ver.id),
            risk_level="LOW",
            detail={
                "asset_name": ver.asset.name,
                "version": ver.version,
                "hosts": [h.hostname for h in hosts],
            },
            client_ip=client_ip,
        )
        await db.commit()
        return self._wrap_ok("platform.run_readonly_diagnostic_script", t0, {"results": results})

    async def _dispatch_mcp_readonly(
        self,
        db: AsyncSession,
        *,
        tool_id: str,
        connector_id: uuid.UUID | None,
        args: dict[str, Any],
        actor: User,
        client_ip: str | None,
        t0: float,
        agent: AIAgent | None = None,
    ) -> dict[str, Any]:
        if "." in tool_id:
            ctype, tool_name = tool_id.split(".", 1)
        else:
            ctype, tool_name = "", tool_id

        conn: MCPConnector | None = None
        if connector_id is not None:
            conn, tool_meta = await mcp_registry.resolve_tool_permission(
                db, connector_id=connector_id, tool_name=tool_name
            )
        else:
            stmt = select(MCPConnector).where(MCPConnector.enabled.is_(True))
            if ctype:
                stmt = stmt.where(MCPConnector.connector_type == ctype)
            candidates = list((await db.execute(stmt.order_by(MCPConnector.created_at.asc()))).scalars().all())
            if not candidates:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"未找到可用且已启用的 MCP 连接器（tool_id={tool_id}）",
                )
            candidates.sort(key=lambda c: (0 if str(c.connection_mode or "").lower() == "live" else 1, c.created_at))
            conn = candidates[0]
            conn, tool_meta = await mcp_registry.resolve_tool_permission(
                db, connector_id=conn.id, tool_name=tool_name
            )

        await self._enforce_agent_category(
            db,
            tool_id=f"{conn.connector_type}.{tool_name}",
            category=str(conn.category or ""),
            actor=actor,
            client_ip=client_ip,
            agent=agent,
        )

        # PHYSICAL READ-ONLY BOUNDARY: unconditionally reject any non-READ MCP tool!
        if str(tool_meta.get("permission_level") or "").upper() != "READ":
            await record_audit(
                db,
                actor_id=actor.id,
                actor_name=actor.username,
                action="AI_COPILOT_WRITE_BLOCKED",
                resource_type="mcp_connector",
                resource_id=str(conn.id),
                risk_level="CRITICAL",
                detail={
                    "tool_id": tool_id,
                    "connector": conn.name,
                    "tool_name": tool_name,
                    "permission_level": tool_meta.get("permission_level"),
                },
                client_ip=client_ip,
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"物理只读隔离拦截：工具 [{conn.connector_type}.{tool_name}] 属于 WRITE 写操作，"
                    "AI 对话助手严禁直接调用写工具，请通过安全行动卡片由人工确认并走变更门禁！"
                ),
            )

        res = await mcp_registry.invoke_tool(
            db,
            connector_id=conn.id,
            tool_name=tool_name,
            arguments=args,
            actor_id=actor.id,
            actor_name=actor.username,
            actor_role=actor.role,
            client_ip=client_ip,
            source="ai_copilot",
            audit_read=True,
        )
        cleaned_result = sanitize_for_llm(res.get("result") or {})
        return self._wrap_ok(
            f"{conn.connector_type}.{tool_name}",
            t0,
            cleaned_result,
            connector_name=conn.name,
        )

    @staticmethod
    def _wrap_ok(
        tool_id: str,
        t0: float,
        result: Any,
        *,
        connector_name: str | None = None,
    ) -> dict[str, Any]:
        duration_ms = max(1, int((time.perf_counter() - t0) * 1000))
        sanitized = sanitize_for_llm(result)
        return {
            "tool_id": tool_id,
            "connector_name": connector_name,
            "ok": True,
            "duration_ms": duration_ms,
            "result": sanitized,
        }


readonly_dispatcher = ReadOnlyToolDispatcher()
