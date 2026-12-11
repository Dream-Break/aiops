import hashlib
import hmac
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import get_db, get_session_factory
from app.core.security import decrypt_secret, get_current_user, require_roles
from app.models.asset import Host, HostStatus
from app.models.mcp import (
    AlertSeverity,
    AlertStatus,
    MCPConnector,
    MCPConnectorCategory,
    MCPConnectorType,
    UnifiedAlert,
)
from app.models.metric import HostMetricSample
from app.models.user import User, UserRole
from app.schemas.observability import (
    AlertAckRequest,
    AlertListResponse,
    CicdTriggerRequest,
    HostMetricPoint,
    HostMetricsSeriesResponse,
    LogSearchRequest,
    LogSearchResponse,
    MonitoringOverviewResponse,
    TopologyEdgeOut,
    TopologyNodeOut,
    TopologyResponse,
    UnifiedAlertOut,
)
from app.services.audit_service import record_audit
from app.services.chatops_service import notify_event_async
from app.services.mcp.registry import mcp_registry
from app.services.metric_sampler import sample_single_host

router = APIRouter(tags=["observability"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _verify_alert_webhook_auth(
    connector: MCPConnector,
    raw_body: bytes,
    x_alert_token: str | None,
    x_signature_256: str | None,
) -> bool:
    if not connector.webhook_secret_ciphertext or not connector.webhook_secret_nonce:
        return False
    secret = decrypt_secret(connector.webhook_secret_ciphertext, connector.webhook_secret_nonce)
    if x_alert_token and hmac.compare_digest(secret, x_alert_token.strip()):
        return True
    if x_signature_256 and x_signature_256.strip().lower().startswith("sha256="):
        sig_hex = x_signature_256.strip()[7:].lower()
        expected_hex = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest().lower()
        return hmac.compare_digest(expected_hex, sig_hex)
    return False


async def _serialize_alerts(db: AsyncSession, alerts: list[UnifiedAlert]) -> list[UnifiedAlertOut]:
    if not alerts:
        return []
    conn_ids = {a.connector_id for a in alerts if a.connector_id}
    ci_ids = {a.host_ci_id for a in alerts if a.host_ci_id}
    hostnames = {a.hostname for a in alerts if a.hostname}

    conn_map: dict[uuid.UUID, MCPConnector] = {}
    if conn_ids:
        c_rows = (await db.execute(select(MCPConnector).where(MCPConnector.id.in_(conn_ids)))).scalars().all()
        conn_map = {c.id: c for c in c_rows}

    host_by_ci: dict[str, Host] = {}
    host_by_name: dict[str, Host] = {}
    if ci_ids or hostnames:
        conds = []
        if ci_ids:
            conds.append(Host.ci_id.in_(ci_ids))
        if hostnames:
            conds.append(Host.hostname.in_(hostnames))
        h_rows = (await db.execute(select(Host).where(or_(*conds)))).scalars().all()
        for h in h_rows:
            host_by_ci[h.ci_id] = h
            host_by_name[h.hostname] = h

    result: list[UnifiedAlertOut] = []
    for a in alerts:
        conn = conn_map.get(a.connector_id) if a.connector_id else None
        matched = host_by_ci.get(a.host_ci_id or "") or host_by_name.get(a.hostname or "")
        result.append(
            UnifiedAlertOut(
                id=a.id,
                connector_id=a.connector_id,
                connector_name=conn.name if conn else None,
                connection_mode=conn.connection_mode if conn else None,
                source_type=a.source_type,
                external_alert_id=a.external_alert_id,
                fingerprint=a.fingerprint,
                title=a.title,
                severity=a.severity,
                status=a.status,
                host_ci_id=a.host_ci_id or (matched.ci_id if matched else None),
                matched_host_id=matched.id if matched else None,
                hostname=a.hostname or (matched.hostname if matched else None),
                env_tag=a.env_tag or (matched.env_tag if matched else None),
                metric_summary=a.metric_summary or {},
                linked_execution_id=a.linked_execution_id,
                linked_ticket_id=a.linked_ticket_id,
                fired_at=a.fired_at,
                resolved_at=a.resolved_at,
                acked_by=a.acked_by,
                acked_at=a.acked_at,
                created_at=a.created_at,
                updated_at=a.updated_at,
            )
        )
    return result


@router.get("/observability/monitoring/overview", response_model=MonitoringOverviewResponse)
async def get_monitoring_overview(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MonitoringOverviewResponse:
    mon_connectors = list(
        (
            await db.execute(
                select(MCPConnector)
                .where(
                    MCPConnector.enabled.is_(True),
                    MCPConnector.category == MCPConnectorCategory.MONITORING.value,
                )
                .order_by(MCPConnector.created_at.asc())
            )
        )
        .scalars()
        .all()
    )

    connector_summaries: list[dict[str, Any]] = []
    host_metrics: list[dict[str, Any]] = []
    prom_alerts: list[dict[str, Any]] = []

    for conn in mon_connectors:
        connector_summaries.append(
            {
                "id": str(conn.id),
                "name": conn.name,
                "connector_type": conn.connector_type,
                "connection_mode": conn.connection_mode,
                "external_ui_url": conn.external_ui_url,
                "last_health_status": conn.last_health_status,
            }
        )
        if conn.connector_type == MCPConnectorType.ZABBIX.value:
            try:
                hosts_res = await mcp_registry.invoke_tool(
                    db,
                    connector_id=conn.id,
                    tool_name="list_hosts",
                    arguments={"limit": 10},
                    actor_id=current_user.id,
                    actor_name=current_user.username,
                    actor_role=current_user.role,
                    source="monitoring_overview",
                    audit_read=False,
                )
                z_hosts = (hosts_res.get("result") or {}).get("hosts") or []
                for zh in z_hosts[:4]:
                    hn = zh.get("name") or zh.get("host")
                    if not hn:
                        continue
                    m_res = await mcp_registry.invoke_tool(
                        db,
                        connector_id=conn.id,
                        tool_name="get_host_metrics",
                        arguments={"hostname": hn},
                        actor_id=current_user.id,
                        actor_name=current_user.username,
                        actor_role=current_user.role,
                        source="monitoring_overview",
                        audit_read=False,
                    )
                    metrics = (m_res.get("result") or {}).get("metrics") or {}
                    host_metrics.append(
                        {
                            "connector_name": conn.name,
                            "connection_mode": conn.connection_mode,
                            "hostname": hn,
                            "metrics": metrics,
                        }
                    )
            except Exception:
                pass
        elif conn.connector_type == MCPConnectorType.PROMETHEUS.value:
            try:
                pa_res = await mcp_registry.invoke_tool(
                    db,
                    connector_id=conn.id,
                    tool_name="list_firing_alerts",
                    arguments={},
                    actor_id=current_user.id,
                    actor_name=current_user.username,
                    actor_role=current_user.role,
                    source="monitoring_overview",
                    audit_read=False,
                )
                raw_alerts = (pa_res.get("result") or {}).get("alerts") or ((pa_res.get("result") or {}).get("data") or {}).get("alerts") or []
                for pa in raw_alerts:
                    prom_alerts.append(
                        {
                            "connector_name": conn.name,
                            "connection_mode": conn.connection_mode,
                            **pa,
                        }
                    )
            except Exception:
                pass

    all_alerts = list(
        (await db.execute(select(UnifiedAlert).order_by(UnifiedAlert.fired_at.desc()).limit(50))).scalars().all()
    )
    firing_alerts = [a for a in all_alerts if a.status == AlertStatus.FIRING.value]
    summary = {
        "total_alerts": len(all_alerts),
        "firing_count": len(firing_alerts),
        "acked_count": sum(1 for a in all_alerts if a.status == AlertStatus.ACKED.value),
        "resolved_count": sum(1 for a in all_alerts if a.status == AlertStatus.RESOLVED.value),
        "critical_firing": sum(1 for a in firing_alerts if a.severity == AlertSeverity.CRITICAL.value),
        "high_firing": sum(1 for a in firing_alerts if a.severity == AlertSeverity.HIGH.value),
        "warning_firing": sum(1 for a in firing_alerts if a.severity == AlertSeverity.WARNING.value),
        "connector_count": len(mon_connectors),
    }

    return MonitoringOverviewResponse(
        summary=summary,
        connectors=connector_summaries,
        host_metrics=host_metrics,
        prometheus_alerts=prom_alerts,
        recent_alerts=await _serialize_alerts(db, all_alerts[:10]),
    )


@router.get("/observability/alerts", response_model=AlertListResponse)
async def list_unified_alerts(
    severity: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    env_tag: str | None = Query(default=None),
    source_type: str | None = Query(default=None),
    q: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AlertListResponse:
    stmt = select(UnifiedAlert)
    count_stmt = select(func.count(UnifiedAlert.id))
    filters = []
    if severity:
        filters.append(UnifiedAlert.severity == severity.upper())
    if status_filter:
        filters.append(UnifiedAlert.status == status_filter.upper())
    if env_tag:
        filters.append(UnifiedAlert.env_tag == env_tag.upper())
    if source_type:
        filters.append(UnifiedAlert.source_type == source_type.lower())
    if q and q.strip():
        kw = f"%{q.strip()}%"
        filters.append(
            or_(
                UnifiedAlert.title.ilike(kw),
                UnifiedAlert.hostname.ilike(kw),
                UnifiedAlert.host_ci_id.ilike(kw),
            )
        )
    for f in filters:
        stmt = stmt.where(f)
        count_stmt = count_stmt.where(f)

    total = int((await db.execute(count_stmt)).scalar_one())
    rows = list(
        (
            await db.execute(
                stmt.order_by(UnifiedAlert.fired_at.desc()).offset((page - 1) * page_size).limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    return AlertListResponse(
        items=await _serialize_alerts(db, rows),
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/observability/alerts/{alert_id}/ack", response_model=UnifiedAlertOut)
async def ack_unified_alert(
    alert_id: uuid.UUID,
    payload: AlertAckRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> UnifiedAlertOut:
    alert = (await db.execute(select(UnifiedAlert).where(UnifiedAlert.id == alert_id))).scalar_one_or_none()
    if alert is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="告警记录不存在")

    alert.status = AlertStatus.ACKED.value
    alert.acked_by = current_user.username
    alert.acked_at = datetime.now(timezone.utc)

    # Best-effort upstream Zabbix problem acknowledgement through MCPToolRegistry
    if alert.connector_id and alert.source_type == MCPConnectorType.ZABBIX.value and alert.external_alert_id:
        conn = (await db.execute(select(MCPConnector).where(MCPConnector.id == alert.connector_id))).scalar_one_or_none()
        if conn is not None and conn.enabled:
            try:
                await mcp_registry.invoke_tool(
                    db,
                    connector_id=conn.id,
                    tool_name="ack_problem",
                    arguments={"event_id": alert.external_alert_id, "message": payload.comment or "Acked"},
                    actor_id=current_user.id,
                    actor_name=current_user.username,
                    actor_role=current_user.role,
                    client_ip=_client_ip(request),
                    source="alert_ack",
                )
            except Exception:
                pass

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="ALERT_ACKED",
        resource_type="unified_alert",
        resource_id=str(alert.id),
        env_tag=alert.env_tag,
        risk_level="LOW",
        detail={"title": alert.title, "hostname": alert.hostname, "comment": payload.comment},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(alert)
    return (await _serialize_alerts(db, [alert]))[0]


@router.post("/integrations/alerts/webhook/{connector_id}", status_code=status.HTTP_202_ACCEPTED)
async def ingest_alert_webhook(
    connector_id: uuid.UUID,
    request: Request,
    x_alert_token: str | None = Header(default=None, alias="X-Alert-Token"),
    x_signature_256: str | None = Header(default=None, alias="X-Signature-256"),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict[str, Any]:
    conn = (
        await db.execute(
            select(MCPConnector).where(MCPConnector.id == connector_id, MCPConnector.enabled.is_(True))
        )
    ).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="监控连接器不存在或未启用")

    raw_bytes = await request.body()
    if not _verify_alert_webhook_auth(conn, raw_bytes, x_alert_token, x_signature_256):
        await record_audit(
            db,
            actor_id=None,
            actor_name="alert-webhook",
            action="ALERT_WEBHOOK_AUTH_FAILED",
            resource_type="mcp_connector",
            resource_id=str(connector_id),
            risk_level="HIGH",
            detail={"connector": conn.name},
            client_ip=_client_ip(request),
        )
        await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="告警 Webhook 鉴权签名无效")

    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Webhook 请求体必须为合法 JSON") from exc

    # Normalize Alertmanager (`alerts: [...]`), Zabbix, or generic webhook payloads
    raw_items: list[dict[str, Any]]
    if isinstance(body, dict) and isinstance(body.get("alerts"), list):
        raw_items = [item for item in body["alerts"] if isinstance(item, dict)]
    elif isinstance(body, list):
        raw_items = [item for item in body if isinstance(item, dict)]
    elif isinstance(body, dict):
        raw_items = [body]
    else:
        raw_items = []

    if not raw_items:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="未解析到有效告警事件条目")

    ingested_ids: list[str] = []
    dedup_updated = 0
    created_new = 0

    for item in raw_items:
        labels = item.get("labels") if isinstance(item.get("labels"), dict) else {}
        annotations = item.get("annotations") if isinstance(item.get("annotations"), dict) else {}

        title = str(
            item.get("title")
            or annotations.get("summary")
            or labels.get("alertname")
            or item.get("event_name")
            or "External Monitoring Alert"
        )[:256]
        sev_raw = str(item.get("severity") or labels.get("severity") or "WARNING").upper()
        severity = sev_raw if sev_raw in {s.value for s in AlertSeverity} else AlertSeverity.WARNING.value
        status_raw = str(item.get("status") or "FIRING").upper()
        is_resolved = status_raw in ("RESOLVED", "OK", "RECOVERY")

        host_ci_id = item.get("ci_id") or item.get("host_ci_id") or labels.get("ci_id")
        hostname = item.get("hostname") or item.get("host") or labels.get("instance") or labels.get("host")
        if hostname and ":" in str(hostname):
            hostname = str(hostname).split(":", 1)[0]

        matched_host: Host | None = None
        if host_ci_id:
            matched_host = (
                await db.execute(select(Host).where(Host.ci_id == str(host_ci_id)))
            ).scalar_one_or_none()
        if matched_host is None and hostname:
            matched_host = (
                await db.execute(
                    select(Host).where(or_(Host.hostname == str(hostname), Host.ip == str(hostname))).limit(1)
                )
            ).scalar_one_or_none()

        resolved_ci = (matched_host.ci_id if matched_host else (str(host_ci_id) if host_ci_id else None))
        if resolved_ci is not None:
            resolved_ci = resolved_ci[:128]
        resolved_host = (matched_host.hostname if matched_host else (str(hostname) if hostname else None))
        if resolved_host is not None:
            resolved_host = resolved_host[:128]
        resolved_env = (
            matched_host.env_tag
            if matched_host
            else (str(item.get("env_tag") or labels.get("env") or "").upper()[:16] or None)
        )

        ext_id = (str(item.get("external_alert_id") or item.get("event_id") or item.get("eventid") or "")[:128]) or None
        raw_fp = str(
            item.get("fingerprint")
            or hashlib.sha256(
                f"{conn.id}|{title}|{resolved_ci or resolved_host or 'global'}".encode("utf-8")
            ).hexdigest()[:32]
        )[:128]
        title = title[:256]

        existing = (
            await db.execute(
                select(UnifiedAlert)
                .where(
                    UnifiedAlert.fingerprint == raw_fp,
                    UnifiedAlert.status != AlertStatus.RESOLVED.value,
                )
                .order_by(UnifiedAlert.fired_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        now = datetime.now(timezone.utc)
        if existing is not None:
            existing.title = title
            existing.severity = severity
            existing.host_ci_id = resolved_ci or existing.host_ci_id
            existing.hostname = resolved_host or existing.hostname
            existing.env_tag = resolved_env or existing.env_tag
            existing.metric_summary = item.get("metric_summary") or annotations or existing.metric_summary
            existing.raw_payload = item
            if is_resolved:
                existing.status = AlertStatus.RESOLVED.value
                existing.resolved_at = now
            dedup_updated += 1
            ingested_ids.append(str(existing.id))
        else:
            new_alert = UnifiedAlert(
                connector_id=conn.id,
                source_type=conn.connector_type,
                external_alert_id=ext_id,
                fingerprint=raw_fp,
                title=title,
                severity=severity,
                status=AlertStatus.RESOLVED.value if is_resolved else AlertStatus.FIRING.value,
                host_ci_id=resolved_ci,
                hostname=resolved_host,
                env_tag=resolved_env,
                metric_summary=item.get("metric_summary") or annotations or {},
                raw_payload=item,
                fired_at=now,
                resolved_at=now if is_resolved else None,
            )
            db.add(new_alert)
            await db.flush()
            created_new += 1
            ingested_ids.append(str(new_alert.id))

    await record_audit(
        db,
        actor_id=None,
        actor_name="alert-webhook",
        action="ALERT_WEBHOOK_INGESTED",
        resource_type="mcp_connector",
        resource_id=str(conn.id),
        risk_level="LOW",
        detail={
            "connector": conn.name,
            "created": created_new,
            "dedup_updated": dedup_updated,
            "alert_ids": ingested_ids,
        },
        client_ip=_client_ip(request),
    )
    await db.commit()
    high_items = [
        it
        for it in raw_items
        if str(it.get("severity") or (it.get("labels") or {}).get("severity") or "").upper() in ("CRITICAL", "HIGH")
        and str(it.get("status") or "FIRING").upper() not in ("RESOLVED", "OK", "RECOVERY")
    ]
    if high_items:
        first = high_items[0]
        first_title = str(
            first.get("title")
            or (first.get("annotations") or {}).get("summary")
            or (first.get("labels") or {}).get("alertname")
            or "监控紧急告警"
        )
        notify_event_async(
            session_factory,
            event_type="ALERT_CRITICAL",
            title=first_title,
            lines=[
                f"数据源：{conn.name} ({conn.connector_type})",
                f"命中紧急/严重告警数：{len(high_items)} 条",
                f"关联主机：{first.get('hostname') or first.get('host') or '未指定'}",
            ],
            link_path="/observability/monitoring",
            severity="CRITICAL",
        )
    return {
        "accepted": len(ingested_ids),
        "created": created_new,
        "dedup_updated": dedup_updated,
        "alert_ids": ingested_ids,
    }


@router.post("/observability/logs/search", response_model=LogSearchResponse)
async def search_observability_logs(
    payload: LogSearchRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> LogSearchResponse:
    stmt = select(MCPConnector).where(
        MCPConnector.enabled.is_(True),
        MCPConnector.connector_type == MCPConnectorType.ELASTICSEARCH.value,
    )
    if payload.connector_id is not None:
        stmt = stmt.where(MCPConnector.id == payload.connector_id)
    conn = (await db.execute(stmt.order_by(MCPConnector.created_at.asc()).limit(1))).scalar_one_or_none()
    if conn is None:
        return LogSearchResponse(
            total=0,
            hits=[],
            buckets=[],
            error_patterns=[],
        )

    search_res = await mcp_registry.invoke_tool(
        db,
        connector_id=conn.id,
        tool_name="search_logs",
        arguments={
            "index": payload.index or (conn.extra_config or {}).get("default_index") or "app-logs-*",
            "keyword": payload.keyword or "",
            "level": payload.level,
            "hostname": payload.hostname or "",
            "minutes": payload.minutes,
            "size": payload.size,
        },
        actor_id=current_user.id,
        actor_name=current_user.username,
        actor_role=current_user.role,
        source="logs_portal",
        audit_read=False,
    )
    pattern_res = await mcp_registry.invoke_tool(
        db,
        connector_id=conn.id,
        tool_name="aggregate_error_patterns",
        arguments={"index": payload.index or "app-logs-*", "minutes": payload.minutes},
        actor_id=current_user.id,
        actor_name=current_user.username,
        actor_role=current_user.role,
        source="logs_portal",
        audit_read=False,
    )
    s_data = search_res.get("result") or {}
    p_data = pattern_res.get("result") or {}
    return LogSearchResponse(
        connector_id=str(conn.id),
        connector_name=conn.name,
        connection_mode=conn.connection_mode,
        external_ui_url=conn.external_ui_url,
        total=int(s_data.get("total", len(s_data.get("hits") or []))),
        hits=list(s_data.get("hits") or []),
        buckets=list(s_data.get("buckets") or []),
        error_patterns=list(p_data.get("patterns") or []),
    )


@router.get("/observability/cicd/pipelines")
async def list_cicd_pipelines(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    conns = list(
        (
            await db.execute(
                select(MCPConnector)
                .where(
                    MCPConnector.enabled.is_(True),
                    MCPConnector.category == MCPConnectorCategory.CICD.value,
                )
                .order_by(MCPConnector.created_at.asc())
            )
        )
        .scalars()
        .all()
    )

    connectors_out: list[dict[str, Any]] = []
    pipelines_out: list[dict[str, Any]] = []
    targets_out: list[dict[str, Any]] = []

    for conn in conns:
        connectors_out.append(
            {
                "id": str(conn.id),
                "name": conn.name,
                "connector_type": conn.connector_type,
                "connection_mode": conn.connection_mode,
                "external_ui_url": conn.external_ui_url,
                "last_health_status": conn.last_health_status,
            }
        )
        if conn.connector_type == MCPConnectorType.GITLAB.value:
            try:
                proj_res = await mcp_registry.invoke_tool(
                    db,
                    connector_id=conn.id,
                    tool_name="list_projects",
                    arguments={},
                    actor_id=current_user.id,
                    actor_name=current_user.username,
                    actor_role=current_user.role,
                    source="cicd_portal",
                    audit_read=False,
                )
                for p in (proj_res.get("result") or {}).get("projects") or []:
                    targets_out.append(
                        {
                            "connector_id": str(conn.id),
                            "connector_name": conn.name,
                            "connector_type": conn.connector_type,
                            "target": str(p.get("id")),
                            "label": p.get("path_with_namespace") or str(p.get("id")),
                            "default_ref": p.get("default_branch") or "main",
                        }
                    )
                pl_res = await mcp_registry.invoke_tool(
                    db,
                    connector_id=conn.id,
                    tool_name="list_recent_pipelines",
                    arguments={"limit": 15},
                    actor_id=current_user.id,
                    actor_name=current_user.username,
                    actor_role=current_user.role,
                    source="cicd_portal",
                    audit_read=False,
                )
                raw_pl = (pl_res.get("result") or {}).get("pipelines") or (pl_res.get("result") or {}).get("data") or []
                for pl in raw_pl:
                    pipelines_out.append(
                        {
                            "uid": f"gl-{conn.id}-{pl.get('id')}",
                            "provider": "gitlab",
                            "connector_id": str(conn.id),
                            "connector_name": conn.name,
                            "connection_mode": conn.connection_mode,
                            "name": pl.get("project") or f"Pipeline #{pl.get('id')}",
                            "target": str(pl.get("project_id") or "1"),
                            "ref": pl.get("ref") or "main",
                            "run_id": str(pl.get("id")),
                            "status": str(pl.get("status") or "unknown").upper(),
                            "duration_sec": pl.get("duration_sec"),
                            "created_at": pl.get("created_at"),
                            "web_url": pl.get("web_url") or conn.external_ui_url,
                        }
                    )
            except Exception:
                pass

        elif conn.connector_type == MCPConnectorType.JENKINS.value:
            try:
                j_res = await mcp_registry.invoke_tool(
                    db,
                    connector_id=conn.id,
                    tool_name="list_jobs",
                    arguments={},
                    actor_id=current_user.id,
                    actor_name=current_user.username,
                    actor_role=current_user.role,
                    source="cicd_portal",
                    audit_read=False,
                )
                for jb in (j_res.get("result") or {}).get("jobs") or []:
                    jname = jb.get("name")
                    targets_out.append(
                        {
                            "connector_id": str(conn.id),
                            "connector_name": conn.name,
                            "connector_type": conn.connector_type,
                            "target": str(jname),
                            "label": str(jname),
                            "default_ref": None,
                        }
                    )
                    last_build = jb.get("lastBuild") if isinstance(jb.get("lastBuild"), dict) else {}
                    pipelines_out.append(
                        {
                            "uid": f"jk-{conn.id}-{jname}",
                            "provider": "jenkins",
                            "connector_id": str(conn.id),
                            "connector_name": conn.name,
                            "connection_mode": conn.connection_mode,
                            "name": str(jname),
                            "target": str(jname),
                            "ref": "job",
                            "run_id": str(jb.get("last_build") or last_build.get("number") or "-"),
                            "status": str(jb.get("status") or last_build.get("result") or "UNKNOWN").upper(),
                            "duration_sec": jb.get("duration_sec"),
                            "created_at": jb.get("timestamp"),
                            "web_url": jb.get("url") or conn.external_ui_url,
                        }
                    )
            except Exception:
                pass

    return {
        "connectors": connectors_out,
        "targets": targets_out,
        "pipelines": pipelines_out,
    }


@router.post("/observability/cicd/trigger")
async def trigger_cicd_pipeline(
    payload: CicdTriggerRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    conn = (await db.execute(select(MCPConnector).where(MCPConnector.id == payload.connector_id))).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="CI/CD 连接器不存在")

    if conn.connector_type == MCPConnectorType.GITLAB.value:
        tool_name = "trigger_pipeline"
        args = {"project_id": payload.target, "ref": payload.ref or "main", "variables": payload.parameters}
    elif conn.connector_type == MCPConnectorType.JENKINS.value:
        tool_name = "trigger_build"
        args = {"job_name": payload.target, "parameters": payload.parameters}
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="该连接器不是 GitLab 或 Jenkins CI/CD 适配器")

    res = await mcp_registry.invoke_tool(
        db,
        connector_id=conn.id,
        tool_name=tool_name,
        arguments=args,
        actor_id=current_user.id,
        actor_name=current_user.username,
        actor_role=current_user.role,
        client_ip=_client_ip(request),
        source="cicd_portal_trigger",
    )
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="CICD_PIPELINE_TRIGGERED",
        resource_type="mcp_connector",
        resource_id=str(conn.id),
        risk_level="MEDIUM",
        detail={"connector": conn.name, "tool": tool_name, "target": payload.target, "ref": payload.ref},
        client_ip=_client_ip(request),
    )
    await db.commit()
    return res


_WINDOW_MINUTES = {
    "15m": 15,
    "1h": 60,
    "6h": 360,
    "24h": 1440,
}


@router.get("/observability/hosts/{host_id}/metrics", response_model=HostMetricsSeriesResponse)
async def get_host_metrics_series(
    host_id: uuid.UUID,
    window: str = Query(default="1h", pattern="^(15m|1h|6h|24h)$"),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> HostMetricsSeriesResponse:
    host = (await db.execute(select(Host).where(Host.id == host_id))).scalar_one_or_none()
    if host is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="主机资产不存在")

    minutes = _WINDOW_MINUTES.get(window, 60)
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    rows = list(
        (
            await db.execute(
                select(HostMetricSample)
                .where(HostMetricSample.host_id == host_id, HostMetricSample.sampled_at >= cutoff)
                .order_by(HostMetricSample.sampled_at.asc())
                .limit(500)
            )
        )
        .scalars()
        .all()
    )
    points = [HostMetricPoint.model_validate(r) for r in rows]
    return HostMetricsSeriesResponse(
        host_id=host.id,
        hostname=host.hostname,
        env_tag=host.env_tag,
        os_family=host.os_family,
        status=host.status,
        window=window,
        latest=points[-1] if points else None,
        points=points,
    )


@router.post("/observability/hosts/{host_id}/sample-now")
async def trigger_host_sample_now(
    host_id: uuid.UUID,
    _: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict[str, Any]:
    host = (await db.execute(select(Host).where(Host.id == host_id))).scalar_one_or_none()
    if host is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="主机资产不存在")
    sample = await sample_single_host(session_factory, host_id)
    if sample is None:
        return {"sampled": False, "message": "主机当前不可达、非 Linux 或未绑定凭证，跳过本次采样"}
    return {"sampled": True, "point": HostMetricPoint.model_validate(sample).model_dump(mode="json")}


@router.get("/observability/topology", response_model=TopologyResponse)
async def get_asset_topology(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TopologyResponse:
    hosts = list((await db.execute(select(Host).order_by(Host.env_tag.desc(), Host.hostname.asc()))).scalars().all())
    firing_alerts = list(
        (
            await db.execute(
                select(UnifiedAlert)
                .where(UnifiedAlert.status == AlertStatus.FIRING.value)
                .order_by(UnifiedAlert.fired_at.desc())
            )
        )
        .scalars()
        .all()
    )

    # Latest sample per host
    latest_metrics_by_host: dict[uuid.UUID, HostMetricSample] = {}
    if hosts:
        host_ids = [h.id for h in hosts]
        recent_samples = list(
            (
                await db.execute(
                    select(HostMetricSample)
                    .where(HostMetricSample.host_id.in_(host_ids))
                    .order_by(HostMetricSample.sampled_at.desc())
                    .limit(max(50, len(host_ids) * 4))
                )
            )
            .scalars()
            .all()
        )
        for s in recent_samples:
            if s.host_id not in latest_metrics_by_host:
                latest_metrics_by_host[s.host_id] = s

    # Map active alerts to host
    alerts_by_host: dict[uuid.UUID, list[UnifiedAlert]] = {h.id: [] for h in hosts}
    ci_map = {h.ci_id: h.id for h in hosts}
    name_map = {h.hostname: h.id for h in hosts}
    for al in firing_alerts:
        hid = ci_map.get(al.host_ci_id or "") or name_map.get(al.hostname or "")
        if hid is not None:
            alerts_by_host[hid].append(al)

    # Query BMC Discovery software instances & relationships if available
    software_instances: list[dict[str, Any]] = []
    host_relationships: list[dict[str, Any]] = []
    bmc_conn = (
        await db.execute(
            select(MCPConnector)
            .where(
                MCPConnector.enabled.is_(True),
                MCPConnector.connector_type == MCPConnectorType.BMC_DISCOVERY.value,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if bmc_conn is not None:
        try:
            sw_res = await mcp_registry.invoke_tool(
                db,
                connector_id=bmc_conn.id,
                tool_name="fetch_software_instances",
                arguments={},
                actor_id=current_user.id,
                actor_name=current_user.username,
                actor_role=current_user.role,
                source="topology_view",
                audit_read=False,
            )
            software_instances = list((sw_res.get("result") or {}).get("software_instances") or [])
        except Exception:
            pass
        try:
            rel_res = await mcp_registry.invoke_tool(
                db,
                connector_id=bmc_conn.id,
                tool_name="fetch_host_relationships",
                arguments={},
                actor_id=current_user.id,
                actor_name=current_user.username,
                actor_role=current_user.role,
                source="topology_view",
                audit_read=False,
            )
            host_relationships = list((rel_res.get("result") or {}).get("relationships") or [])
        except Exception:
            pass

    nodes: list[TopologyNodeOut] = []
    edges: list[TopologyEdgeOut] = []
    seen_node_ids: set[str] = set()
    seen_edges: set[tuple[str, str]] = set()

    def _add_edge(src: str, dst: str, label: str | None = None) -> None:
        if (src, dst) in seen_edges or src not in seen_node_ids or dst not in seen_node_ids:
            return
        seen_edges.add((src, dst))
        edges.append(TopologyEdgeOut(id=f"e-{len(edges) + 1}", source=src, target=dst, label=label))

    # Tier 1: Host nodes
    host_node_id_by_ci: dict[str, str] = {}
    app_groups: dict[str, list[tuple[str, str]]] = {}
    for h in hosts:
        h_alerts = alerts_by_host.get(h.id, [])
        has_critical = any(a.severity == AlertSeverity.CRITICAL.value for a in h_alerts)
        has_warn = any(a.severity in (AlertSeverity.HIGH.value, AlertSeverity.WARNING.value) for a in h_alerts)
        if h.status == HostStatus.OFFLINE.value:
            health = "offline"
        elif has_critical:
            health = "critical"
        elif has_warn:
            health = "warning"
        else:
            health = "healthy"

        sample = latest_metrics_by_host.get(h.id)
        nid = f"host:{h.id}"
        seen_node_ids.add(nid)
        host_node_id_by_ci[h.ci_id] = nid
        nodes.append(
            TopologyNodeOut(
                id=nid,
                kind="host",
                label=h.hostname,
                tier=1,
                health_status=health,
                env_tag=h.env_tag,
                host_id=h.id,
                ci_id=h.ci_id,
                ip=h.ip,
                os_family=h.os_family,
                os_distro=h.os_distro,
                has_credential=h.credential_id is not None,
                latest_metrics=(
                    {
                        "cpu_pct": sample.cpu_pct,
                        "mem_pct": sample.mem_pct,
                        "disk_pct": sample.disk_pct,
                        "load_1m": sample.load_1m,
                        "sampled_at": sample.sampled_at.isoformat(),
                    }
                    if sample
                    else None
                ),
                active_alerts=[
                    {
                        "id": str(a.id),
                        "title": a.title,
                        "severity": a.severity,
                        "source_type": a.source_type,
                        "fired_at": a.fired_at.isoformat(),
                    }
                    for a in h_alerts[:5]
                ],
                meta={"tags": h.tags or {}, "status": h.status, "port": h.port},
            )
        )
        app_name = str((h.tags or {}).get("app") or f"{h.env_tag}-core-service")
        app_groups.setdefault(app_name, []).append((nid, health))

    # Tier 0: Application / Service nodes
    for app_name, linked in app_groups.items():
        app_nid = f"app:{app_name}"
        if app_nid not in seen_node_ids:
            seen_node_ids.add(app_nid)
            statuses = [st for _, st in linked]
            app_health = (
                "critical"
                if "critical" in statuses
                else ("warning" if "warning" in statuses else ("offline" if all(s == "offline" for s in statuses) else "healthy"))
            )
            nodes.append(
                TopologyNodeOut(
                    id=app_nid,
                    kind="application",
                    label=app_name,
                    tier=0,
                    health_status=app_health,
                    meta={"host_count": len(linked)},
                )
            )
        for h_nid, _ in linked:
            _add_edge(app_nid, h_nid, "HOSTS")

    # Tier 2: Middleware / DB nodes from BMC Discovery + host tags fallback
    for idx, sw in enumerate(software_instances):
        sw_name = str(sw.get("name") or f"Middleware-{idx + 1}")
        sw_key = f"mw:{sw.get('host_key', 'shared')}:{sw_name}"
        host_nid = host_node_id_by_ci.get(str(sw.get("host_key") or ""))
        if sw_key not in seen_node_ids:
            seen_node_ids.add(sw_key)
            nodes.append(
                TopologyNodeOut(
                    id=sw_key,
                    kind="middleware",
                    label=sw_name,
                    tier=2,
                    health_status="healthy",
                    meta={"type": sw.get("type") or "Middleware", "port": sw.get("port")},
                )
            )
        if host_nid:
            _add_edge(host_nid, sw_key, f"PORT {sw.get('port')}" if sw.get("port") else "RUNS")

    # Ensure middleware visibility for hosts with tags.middleware or PRD/DEV defaults
    for h in hosts:
        host_nid = f"host:{h.id}"
        mw_tag = (h.tags or {}).get("middleware")
        if mw_tag:
            mw_nid = f"mw:tag:{h.ci_id}:{mw_tag}"
            if mw_nid not in seen_node_ids:
                seen_node_ids.add(mw_nid)
                nodes.append(
                    TopologyNodeOut(
                        id=mw_nid,
                        kind="middleware",
                        label=str(mw_tag),
                        tier=2,
                        health_status="healthy",
                        meta={"type": "Middleware"},
                    )
                )
            _add_edge(host_nid, mw_nid, "RUNS")

    # Host-to-host BMC relationships
    for rel in host_relationships:
        src_nid = host_node_id_by_ci.get(str(rel.get("source") or ""))
        dst_nid = host_node_id_by_ci.get(str(rel.get("target") or ""))
        if src_nid and dst_nid:
            _add_edge(src_nid, dst_nid, str(rel.get("relation") or "DEPENDS_ON"))

    summary = {
        "total_nodes": len(nodes),
        "hosts": sum(1 for n in nodes if n.kind == "host"),
        "applications": sum(1 for n in nodes if n.kind == "application"),
        "middlewares": sum(1 for n in nodes if n.kind == "middleware"),
        "critical_nodes": sum(1 for n in nodes if n.health_status == "critical"),
        "warning_nodes": sum(1 for n in nodes if n.health_status == "warning"),
    }
    return TopologyResponse(
        nodes=nodes,
        edges=edges,
        summary=summary,
        generated_at=datetime.now(timezone.utc),
    )
