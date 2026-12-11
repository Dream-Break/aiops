import hmac
import ipaddress
import json
import logging
import re
import socket
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.security import decrypt_secret
from app.models.execution import JobExecution
from app.models.itsm import ITSMConnector, ITSMConnectorType, MockITSMTicket
from app.services.url_guard import create_safe_async_client, ensure_safe_http_response, validate_connector_url

logger = logging.getLogger("aiops.itsm")

SAFE_TICKET_NO_RE = re.compile(r"^[A-Za-z0-9._:@-]{1,64}$")


def _validate_ticket_no(ticket_no: str) -> str:
    clean = (ticket_no or "").strip()
    if not SAFE_TICKET_NO_RE.match(clean) or ".." in clean:
        raise ValueError("变更单号格式非法，仅允许字母、数字及 . _ : @ - 字符（禁用引号/路径符）")
    return clean

ITSM_PRESET_TEMPLATES: dict[str, dict[str, Any]] = {
    ITSMConnectorType.MOCK_ITSM.value: {
        "change_form": "mock_itsm_tickets",
        "field_mapping": {
            "ticket_id": "ticket_no",
            "status": "status",
            "window_start": "window_start",
            "window_end": "window_end",
            "related_cis": "related_ci_ids",
        },
        "allowed_statuses_for_prod_exec": [
            "SCHEDULED_FOR_IMPLEMENTATION",
            "IMPLEMENTATION_IN_PROGRESS",
        ],
        "worklog_mode": "internal_table",
    },
    ITSMConnectorType.SELF_ITSM.value: {
        "change_endpoint": "/api/v1/changes/{ticket_id}",
        "worklog_endpoint": "/api/v1/changes/{ticket_id}/worklogs",
        "field_mapping": {
            "ticket_id": "ticket_no",
            "status": "status",
            "window_start": "planned_start_at",
            "window_end": "planned_end_at",
            "related_cis": "ci_ids",
        },
        "allowed_statuses_for_prod_exec": ["APPROVED", "SCHEDULED", "IN_PROGRESS"],
    },
    ITSMConnectorType.BMC_HELIX.value: {
        "change_form": "CHG:Infrastructure Change",
        "worklog_form": "CHG:WorkLog",
        "field_mapping": {
            "ticket_id": "Infrastructure Change ID",
            "status": "Change Request Status",
            "window_start": "Scheduled Start Date",
            "window_end": "Scheduled End Date",
            "assignee": "ASGRP",
            "related_cis": "Associations",
        },
        "allowed_statuses_for_prod_exec": ["Scheduled", "Implementation In Progress"],
        "worklog_summary_field": "Description",
        "worklog_detail_field": "Detailed Description",
    },
    ITSMConnectorType.IVANTI.value: {
        "change_endpoint": "/api/odata/businessobject/changes",
        "worklog_endpoint": "/api/odata/businessobject/journal__notess",
        "field_mapping": {
            "ticket_id": "ChangeNumber",
            "status": "Status",
            "window_start": "ScheduledStartDate",
            "window_end": "ScheduledEndDate",
            "related_cis": "LinkedCIIds",
        },
        "allowed_statuses_for_prod_exec": ["Scheduled", "Implemented", "Active"],
    },
}


def verify_webhook_secret(connector: ITSMConnector, incoming_token: str | None) -> bool:
    if not connector.webhook_secret_ciphertext or not connector.webhook_secret_nonce:
        return False
    if not incoming_token:
        return False
    expected = decrypt_secret(connector.webhook_secret_ciphertext, connector.webhook_secret_nonce)
    return hmac.compare_digest(expected, incoming_token.strip())


async def resolve_itsm_connector(
    db: AsyncSession,
    connector_id: uuid.UUID | None = None,
) -> ITSMConnector | None:
    if connector_id is not None:
        return (
            await db.execute(
                select(ITSMConnector).where(ITSMConnector.id == connector_id, ITSMConnector.enabled.is_(True))
            )
        ).scalar_one_or_none()

    default_conn = (
        await db.execute(
            select(ITSMConnector)
            .where(ITSMConnector.enabled.is_(True), ITSMConnector.is_default.is_(True))
            .limit(1)
        )
    ).scalar_one_or_none()
    if default_conn is not None:
        return default_conn

    return (
        await db.execute(
            select(ITSMConnector)
            .where(ITSMConnector.enabled.is_(True))
            .order_by(ITSMConnector.created_at.asc())
            .limit(1)
        )
    ).scalar_one_or_none()


def _parse_iso_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


def _parse_auth_config(connector: ITSMConnector) -> dict[str, Any]:
    if not connector.auth_config_ciphertext or not connector.auth_config_nonce:
        return {}
    try:
        raw = decrypt_secret(connector.auth_config_ciphertext, connector.auth_config_nonce)
        cfg = json.loads(raw)
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


async def _acquire_bmc_helix_headers(
    client: httpx.AsyncClient,
    base_url: str,
    auth_cfg: dict[str, Any],
) -> dict[str, str]:
    """Authenticate against BMC Helix AR REST API via static token or /api/jwt/login AR-JWT."""
    headers: dict[str, str] = {"Accept": "application/json", "Content-Type": "application/json"}
    token = str(auth_cfg.get("token") or auth_cfg.get("jwt") or "").strip()
    username = str(auth_cfg.get("username") or "").strip()
    password = str(auth_cfg.get("password") or "").strip()

    if token:
        headers["Authorization"] = token if token.startswith("AR-JWT ") else f"AR-JWT {token}"
        return headers

    if username and password:
        parsed = urlparse(base_url.strip())
        root_base = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else base_url.rstrip("/")
        login_url = f"{root_base}/api/jwt/login"
        resp = await client.post(
            login_url,
            data={"username": username, "password": password},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if resp.status_code >= 300:
            raise RuntimeError(f"BMC Helix AR-JWT login HTTP {resp.status_code}")
        jwt_tok = resp.text.strip().strip('"')
        if not jwt_tok:
            raise RuntimeError("Empty AR-JWT token returned")
        headers["Authorization"] = f"AR-JWT {jwt_tok}"
    return headers


def _build_ivanti_headers(auth_cfg: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {"Accept": "application/json", "Content-Type": "application/json"}
    api_key = str(auth_cfg.get("api_key") or "").strip()
    token = str(auth_cfg.get("token") or "").strip()
    if api_key:
        headers["Authorization"] = (
            api_key if api_key.lower().startswith("rest_api_key=") else f"rest_api_key={api_key}"
        )
    elif token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _normalize_related_cis(raw_cis: Any) -> list[str]:
    if isinstance(raw_cis, list):
        return [str(c).strip() for c in raw_cis if str(c).strip()]
    if isinstance(raw_cis, str) and raw_cis.strip():
        return [c.strip() for c in raw_cis.replace(";", ",").split(",") if c.strip()]
    return []


async def verify_change_gate(
    db: AsyncSession,
    *,
    connector_id: uuid.UUID | None,
    ticket_no: str | None,
    target_ci_ids: list[str],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Contract B: Unified Production Change Window Gate across Mock / Self / BMC Helix / Ivanti."""
    check_now = now or datetime.now(timezone.utc)
    if not ticket_no or not ticket_no.strip():
        return {
            "passed": False,
            "ticket_id": None,
            "mapped_status": None,
            "window_start": None,
            "window_end": None,
            "ci_match_result": "MISSING_TICKET",
            "reject_reason": "生产环境写变更必须提供已审批的 ITSM 变更单号",
        }

    connector = await resolve_itsm_connector(db, connector_id)
    if connector is None:
        return {
            "passed": False,
            "ticket_id": ticket_no.strip(),
            "mapped_status": None,
            "window_start": None,
            "window_end": None,
            "ci_match_result": "NO_CONNECTOR",
            "reject_reason": "未配置启用的 ITSM 适配器，无法校验生产变更窗口门禁",
        }

    mapping_cfg = connector.field_mapping or ITSM_PRESET_TEMPLATES.get(connector.connector_type, {})
    allowed_statuses = mapping_cfg.get(
        "allowed_statuses_for_prod_exec",
        ["SCHEDULED_FOR_IMPLEMENTATION", "IMPLEMENTATION_IN_PROGRESS"],
    )

    if connector.connector_type == ITSMConnectorType.MOCK_ITSM.value:
        ticket = (
            await db.execute(select(MockITSMTicket).where(MockITSMTicket.ticket_no == ticket_no.strip()))
        ).scalar_one_or_none()
        if ticket is None:
            return {
                "passed": False,
                "connector_id": str(connector.id),
                "connector_name": connector.name,
                "ticket_id": ticket_no.strip(),
                "mapped_status": "NOT_FOUND",
                "window_start": None,
                "window_end": None,
                "ci_match_result": "TICKET_NOT_FOUND",
                "reject_reason": f"变更单 {ticket_no.strip()} 在 ITSM 中不存在",
            }
        mapped_status = ticket.status
        win_start = _parse_iso_dt(ticket.window_start)
        win_end = _parse_iso_dt(ticket.window_end)
        ticket_cis = [str(c) for c in (ticket.related_ci_ids or [])]
    else:
        # External REST ITSM adapter using configurable field_mapping
        try:
            clean_ticket = _validate_ticket_no(ticket_no)
            ok_url, reason = validate_connector_url(connector.base_url, require_dns_check=False)
            if not ok_url:
                raise RuntimeError(reason or "SSRF_BLOCKED")
            auth_cfg = _parse_auth_config(connector)
            fm = mapping_cfg.get("field_mapping", {})

            async with create_safe_async_client(timeout=10.0) as client:
                if connector.connector_type == ITSMConnectorType.BMC_HELIX.value:
                    auth_headers = await _acquire_bmc_helix_headers(client, connector.base_url, auth_cfg)
                    change_form = str(mapping_cfg.get("change_form") or "CHG:Infrastructure Change").strip()
                    id_field = str(fm.get("ticket_id") or "Infrastructure Change ID")
                    base_clean = connector.base_url.rstrip("/")
                    entry_prefix = base_clean if "/api/arsys/" in base_clean else f"{base_clean}/api/arsys/v1"
                    resp = await client.get(
                        f"{entry_prefix}/entry/{change_form}",
                        headers=auth_headers,
                        params={"q": f"'{id_field}'=\"{clean_ticket}\""},
                    )
                    if resp.status_code != 200:
                        raise RuntimeError(f"HTTP {resp.status_code}")
                    entries = (resp.json() or {}).get("entries") or []
                    if not entries:
                        raise RuntimeError("TICKET_NOT_FOUND")
                    raw = entries[0].get("values") if isinstance(entries[0], dict) else {}
                    if not isinstance(raw, dict):
                        raw = {}
                elif connector.connector_type == ITSMConnectorType.IVANTI.value:
                    auth_headers = _build_ivanti_headers(auth_cfg)
                    ep = str(mapping_cfg.get("change_endpoint") or "/api/odata/businessobject/changes").strip("/")
                    id_field = str(fm.get("ticket_id") or "ChangeNumber")
                    url = f"{connector.base_url.rstrip('/')}/{ep}"
                    resp = await client.get(
                        url,
                        headers=auth_headers,
                        params={"$filter": f"{id_field} eq '{clean_ticket}'"},
                    )
                    if resp.status_code != 200:
                        raise RuntimeError(f"HTTP {resp.status_code}")
                    payload_json = resp.json() or {}
                    values = payload_json.get("value")
                    if isinstance(values, list):
                        if not values:
                            raise RuntimeError("TICKET_NOT_FOUND")
                        raw = values[0]
                    else:
                        raw = payload_json
                else:
                    auth_headers = {"Accept": "application/json"}
                    if auth_cfg.get("token"):
                        auth_headers["Authorization"] = f"Bearer {auth_cfg['token']}"
                    endpoint = mapping_cfg.get("change_endpoint", "/api/v1/changes/{ticket_id}").format(
                        ticket_id=quote(clean_ticket, safe="")
                    )
                    url = f"{connector.base_url.rstrip('/')}/{endpoint.lstrip('/')}"
                    resp = await client.get(url, headers=auth_headers)
                    if resp.status_code != 200:
                        raise RuntimeError(f"HTTP {resp.status_code}")
                    raw = resp.json()

            mapped_status = str(raw.get(fm.get("status", "status"), ""))
            win_start = _parse_iso_dt(raw.get(fm.get("window_start", "window_start")))
            win_end = _parse_iso_dt(raw.get(fm.get("window_end", "window_end")))
            ticket_cis = _normalize_related_cis(raw.get(fm.get("related_cis", "related_ci_ids")))
        except Exception as exc:
            return {
                "passed": False,
                "connector_id": str(connector.id),
                "connector_name": connector.name,
                "ticket_id": ticket_no.strip(),
                "mapped_status": "ADAPTER_ERROR",
                "window_start": None,
                "window_end": None,
                "ci_match_result": "ADAPTER_ERROR",
                "reject_reason": f"外部 ITSM 变更单反查失败（{type(exc).__name__}），安全门禁默认拒绝放行",
            }

    # 1. Status approval check
    if mapped_status not in allowed_statuses:
        return {
            "passed": False,
            "connector_id": str(connector.id),
            "connector_name": connector.name,
            "ticket_id": ticket_no.strip(),
            "mapped_status": mapped_status,
            "window_start": win_start.isoformat() if win_start else None,
            "window_end": win_end.isoformat() if win_end else None,
            "ci_match_result": "SKIPPED",
            "reject_reason": f"变更单状态 [{mapped_status}] 未达放行条件（允许状态：{', '.join(allowed_statuses)}）",
        }

    # 2. Change window check
    if not win_start or not win_end or not (win_start <= check_now <= win_end):
        return {
            "passed": False,
            "connector_id": str(connector.id),
            "connector_name": connector.name,
            "ticket_id": ticket_no.strip(),
            "mapped_status": mapped_status,
            "window_start": win_start.isoformat() if win_start else None,
            "window_end": win_end.isoformat() if win_end else None,
            "ci_match_result": "SKIPPED",
            "reject_reason": "当前时间不在变更单批准的变更窗口期内，生产执行门禁拒绝放行",
        }

    # 3. Target CI scope check
    missing_cis = [ci for ci in target_ci_ids if ci not in ticket_cis]
    if missing_cis:
        return {
            "passed": False,
            "connector_id": str(connector.id),
            "connector_name": connector.name,
            "ticket_id": ticket_no.strip(),
            "mapped_status": mapped_status,
            "window_start": win_start.isoformat(),
            "window_end": win_end.isoformat(),
            "ci_match_result": f"MISMATCH:{','.join(missing_cis)}",
            "reject_reason": f"目标生产主机 CI ({', '.join(missing_cis)}) 未纳入变更单关联资产清单",
        }

    return {
        "passed": True,
        "connector_id": str(connector.id),
        "connector_name": connector.name,
        "ticket_id": ticket_no.strip(),
        "mapped_status": mapped_status,
        "window_start": win_start.isoformat(),
        "window_end": win_end.isoformat(),
        "ci_match_result": "ALL_MATCHED",
        "reject_reason": None,
    }


def _effective_port(parsed) -> int:
    if parsed.port is not None:
        return parsed.port
    return 443 if parsed.scheme == "https" else 80


def _is_unsafe_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
        return (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    except ValueError:
        return True


def validate_callback_url(callback_url: str, connector: ITSMConnector | None) -> tuple[bool, str | None]:
    """Strict SSRF guard for ITSM callback_url.

    - External connectors: callback_url MUST match the exact origin (scheme, host, port) of connector.base_url.
    - Mock/internal connectors: allow explicitly whitelisted origins in field_mapping.allowed_callback_origins,
      otherwise block loopback, RFC1918 private, link-local/metadata, and unresolvable internal hosts.
    """
    try:
        parsed = urlparse(callback_url.strip())
    except Exception:
        return False, "callback_url 格式无效"

    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False, "callback_url 必须为合法的 http/https 地址"

    cb_origin = (parsed.scheme.lower(), parsed.hostname.lower(), _effective_port(parsed))

    if connector is not None:
        # Check explicit allowed_callback_origins whitelist if configured
        allowed_list = (connector.field_mapping or {}).get("allowed_callback_origins") or []
        for raw_origin in allowed_list:
            try:
                p_allow = urlparse(str(raw_origin).strip())
                if p_allow.scheme in ("http", "https") and p_allow.hostname:
                    if cb_origin == (p_allow.scheme.lower(), p_allow.hostname.lower(), _effective_port(p_allow)):
                        return True, None
            except Exception:
                continue

        # External connectors must strictly match connector.base_url origin
        if connector.connector_type != ITSMConnectorType.MOCK_ITSM.value:
            base_parsed = urlparse((connector.base_url or "").strip())
            if base_parsed.scheme not in ("http", "https") or not base_parsed.hostname:
                return False, "ITSM 适配器 base_url 无效，拒绝回调"
            base_origin = (
                base_parsed.scheme.lower(),
                base_parsed.hostname.lower(),
                _effective_port(base_parsed),
            )
            if cb_origin != base_origin:
                return False, "SSRF 防护拦截：callback_url 必须与已注册 ITSM 适配器的 base_url 同源"
            return True, None

    # Mock / fallback mode: reject sensitive local / metadata / private targets
    host_lower = parsed.hostname.lower()
    if host_lower in ("localhost", "localhost.localdomain", "metadata.google.internal") or host_lower.endswith(
        (".local", ".internal")
    ):
        return False, f"SSRF 防护拦截：禁止向本地或内网保留地址 ({host_lower}) 发起回调"

    # Literal IP check
    try:
        ipaddress.ip_address(host_lower)
        if _is_unsafe_ip(host_lower):
            return False, f"SSRF 防护拦截：禁止向内网/环回/云元数据 IP ({host_lower}) 发起回调"
        return True, None
    except ValueError:
        pass

    # DNS resolution check (prevent DNS pointing to loopback/private/metadata IP)
    try:
        infos = socket.getaddrinfo(host_lower, _effective_port(parsed), type=socket.SOCK_STREAM)
        resolved_ips = {info[4][0] for info in infos if info[4]}
        if not resolved_ips or any(_is_unsafe_ip(ip) for ip in resolved_ips):
            return False, f"SSRF 防护拦截：回调域名 {host_lower} 解析指向内网/保留地址"
    except OSError:
        return False, f"SSRF 防护拦截：回调域名 {host_lower} 无法安全解析"

    return True, None


async def writeback_execution_worklog(
    db: AsyncSession,
    *,
    execution: JobExecution,
    summary: str,
    detail: str,
) -> bool:
    """Write execution result & audit summary back to Mock ITSM ticket or SSRF-checked callback URL."""
    wrote = False
    if execution.itsm_ticket_id:
        ticket = (
            await db.execute(
                select(MockITSMTicket).where(MockITSMTicket.ticket_no == execution.itsm_ticket_id)
            )
        ).scalar_one_or_none()
        if ticket is not None:
            logs = list(ticket.worklogs or [])
            logs.append(
                {
                    "time": datetime.now(timezone.utc).isoformat(),
                    "author": "AI Ops Hub Automation",
                    "execution_id": str(execution.id),
                    "status": execution.status,
                    "summary": summary,
                    "detail": detail[:4000],
                }
            )
            ticket.worklogs = logs
            flag_modified(ticket, "worklogs")
            wrote = True

        # Automatic WorkLog / Journal writeback for external BMC Helix / Ivanti connectors (zero external callback needed)
        conn: ITSMConnector | None = None
        if execution.itsm_connector_id is not None:
            conn = (
                await db.execute(
                    select(ITSMConnector).where(
                        ITSMConnector.id == execution.itsm_connector_id,
                        ITSMConnector.enabled.is_(True),
                    )
                )
            ).scalar_one_or_none()
        else:
            conn = (
                await db.execute(
                    select(ITSMConnector)
                    .where(ITSMConnector.is_default.is_(True), ITSMConnector.enabled.is_(True))
                    .limit(1)
                )
            ).scalar_one_or_none()

        if conn is not None and conn.connector_type in (
            ITSMConnectorType.BMC_HELIX.value,
            ITSMConnectorType.IVANTI.value,
            ITSMConnectorType.SELF_ITSM.value,
        ):
            ok_url, _ = validate_connector_url(conn.base_url, require_dns_check=False)
            if ok_url:
                mapping_cfg = conn.field_mapping or ITSM_PRESET_TEMPLATES.get(conn.connector_type, {})
                auth_cfg = _parse_auth_config(conn)
                try:
                    clean_ticket = _validate_ticket_no(execution.itsm_ticket_id)
                    async with create_safe_async_client(timeout=10.0) as client:
                        if conn.connector_type == ITSMConnectorType.BMC_HELIX.value:
                            headers = await _acquire_bmc_helix_headers(client, conn.base_url, auth_cfg)
                            wl_form = str(mapping_cfg.get("worklog_form") or "CHG:WorkLog").strip()
                            fm = mapping_cfg.get("field_mapping") or {}
                            id_field = str(fm.get("ticket_id") or "Infrastructure Change ID")
                            sum_field = str(mapping_cfg.get("worklog_summary_field") or "Description")
                            det_field = str(mapping_cfg.get("worklog_detail_field") or "Detailed Description")
                            base_clean = conn.base_url.rstrip("/")
                            entry_prefix = base_clean if "/api/arsys/" in base_clean else f"{base_clean}/api/arsys/v1"
                            resp = await client.post(
                                f"{entry_prefix}/entry/{wl_form}",
                                headers=headers,
                                json={
                                    "values": {
                                        id_field: clean_ticket,
                                        sum_field: summary,
                                        det_field: detail[:4000],
                                        "Work Log Type": "General Information",
                                    }
                                },
                            )
                            if resp.status_code < 300:
                                wrote = True
                        elif conn.connector_type == ITSMConnectorType.IVANTI.value:
                            headers = _build_ivanti_headers(auth_cfg)
                            wl_ep = str(
                                mapping_cfg.get("worklog_endpoint") or "/api/odata/businessobject/journal__notess"
                            ).strip("/")
                            resp = await client.post(
                                f"{conn.base_url.rstrip('/')}/{wl_ep}",
                                headers=headers,
                                json={
                                    "ParentLink_Category": "Change",
                                    "ChangeNumber": clean_ticket,
                                    "Subject": summary,
                                    "NotesBody": detail[:4000],
                                },
                            )
                            if resp.status_code < 300:
                                wrote = True
                        elif conn.connector_type == ITSMConnectorType.SELF_ITSM.value:
                            headers = {"Accept": "application/json", "Content-Type": "application/json"}
                            if auth_cfg.get("token"):
                                headers["Authorization"] = f"Bearer {auth_cfg['token']}"
                            wl_ep = str(
                                mapping_cfg.get("worklog_endpoint") or "/api/v1/changes/{ticket_id}/worklogs"
                            ).format(ticket_id=quote(clean_ticket, safe=""))
                            resp = await client.post(
                                f"{conn.base_url.rstrip('/')}/{wl_ep.lstrip('/')}",
                                headers=headers,
                                json={
                                    "execution_id": str(execution.id),
                                    "status": execution.status,
                                    "summary": summary,
                                    "detail": detail[:4000],
                                },
                            )
                            if resp.status_code < 300:
                                wrote = True
                except Exception as exc:
                    logger.warning("External ITSM auto-writeback failed (%s)", type(exc).__name__)

    if execution.callback_url:
        connector: ITSMConnector | None = None
        if execution.itsm_connector_id is not None:
            connector = (
                await db.execute(select(ITSMConnector).where(ITSMConnector.id == execution.itsm_connector_id))
            ).scalar_one_or_none()
        ok_cb, reason = validate_callback_url(execution.callback_url, connector)
        if not ok_cb:
            logger.warning("Blocked unsafe ITSM callback_url (%s)", reason)
            return wrote
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
                cb_resp = await client.post(
                    execution.callback_url,
                    json={
                        "execution_id": str(execution.id),
                        "ticket_id": execution.itsm_ticket_id,
                        "status": execution.status,
                        "summary": summary,
                        "detail": detail[:4000],
                    },
                )
                ensure_safe_http_response(cb_resp)
            wrote = True
        except Exception as exc:
            logger.warning("ITSM callback POST failed (%s)", type(exc).__name__)

    return wrote
