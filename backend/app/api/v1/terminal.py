import asyncio
import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.database import get_db, get_session_factory
from app.core.security import get_current_user, require_roles
from app.models.asset import EnvTag, Host, OsFamily
from app.models.terminal import TerminalSession, TerminalSessionStatus
from app.models.user import User, UserRole
from app.schemas.terminal import TerminalSessionOut, TerminalTicketRequest, TerminalTicketResponse
from app.services.audit_service import record_audit
from app.services.chatops_service import notify_event_async
from app.services.executor import LocalVaultProvider, TargetHost, UserContext
from app.services.executor.local_vault import CredentialResolutionError
from app.services.terminal_service import (
    TerminalLineTracker,
    consume_terminal_ticket,
    inspect_terminal_command,
    issue_terminal_ticket,
    open_ssh_pty,
)

router = APIRouter(tags=["terminal"])
ws_router = APIRouter(tags=["terminal-ws"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


@router.post("/hosts/{host_id}/terminal-ticket", response_model=TerminalTicketResponse)
async def create_terminal_ticket(
    host_id: uuid.UUID,
    payload: TerminalTicketRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> TerminalTicketResponse:
    host = (await db.execute(select(Host).where(Host.id == host_id))).scalar_one_or_none()
    if host is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="主机资产不存在")
    if host.os_family != OsFamily.LINUX.value:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="WebSSH 仅支持 Linux SSH 主机")
    if host.credential_id is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="目标主机未绑定登录凭证，无法打开 WebSSH")

    ip = _client_ip(request)
    if host.env_tag == EnvTag.PRD.value:
        if not payload.confirm_prd_access:
            await record_audit(
                db,
                actor_id=current_user.id,
                actor_name=current_user.username,
                action="TERMINAL_PRD_ACCESS_DENIED",
                resource_type="host",
                resource_id=str(host.id),
                env_tag="PRD",
                risk_level="HIGH",
                detail={"hostname": host.hostname, "reason": "missing_confirm_prd_access"},
                client_ip=ip,
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="安全门禁拦截：打开 PRD 生产主机 WebSSH 终端必须显式完成二次确认 (confirm_prd_access=true)",
            )
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="TERMINAL_PRD_ACCESS_REQUESTED",
            resource_type="host",
            resource_id=str(host.id),
            env_tag="PRD",
            risk_level="HIGH",
            detail={"hostname": host.hostname, "ci_id": host.ci_id},
            client_ip=ip,
        )
        await db.commit()

    ticket = await issue_terminal_ticket(
        host_id=str(host.id),
        user_id=str(current_user.id),
        username=current_user.username,
        role=current_user.role,
        client_ip=ip,
        confirm_prd_access=payload.confirm_prd_access,
    )
    return TerminalTicketResponse(
        ticket=ticket,
        expires_in=60,
        host_id=host.id,
        hostname=host.hostname,
        env_tag=host.env_tag,
    )


@router.get("/terminal/sessions", response_model=list[TerminalSessionOut])
async def list_terminal_sessions(
    host_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[TerminalSessionOut]:
    stmt = select(TerminalSession)
    if current_user.role == UserRole.OPERATOR.value:
        stmt = stmt.where(TerminalSession.user_id == current_user.id)
    if host_id is not None:
        stmt = stmt.where(TerminalSession.host_id == host_id)
    rows = (await db.execute(stmt.order_by(TerminalSession.started_at.desc()).limit(limit))).scalars().all()
    return [TerminalSessionOut.model_validate(r) for r in rows]


@ws_router.websocket("/ws/v1/terminal/{host_id}")
async def webssh_terminal_websocket(
    websocket: WebSocket,
    host_id: str,
    ticket: str = Query(default=""),
    cols: int = Query(default=120, ge=20, le=400),
    rows: int = Query(default=36, ge=10, le=160),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> None:
    ticket_data = await consume_terminal_ticket(ticket, host_id)
    if ticket_data is None:
        await websocket.close(code=4401, reason="Invalid or expired terminal ticket")
        return

    try:
        host_uuid = uuid.UUID(host_id)
        actor_uuid = uuid.UUID(str(ticket_data["user_id"]))
    except ValueError:
        await websocket.close(code=4400, reason="Invalid host or user id")
        return

    async with session_factory() as db:
        host = (await db.execute(select(Host).where(Host.id == host_uuid))).scalar_one_or_none()
        if host is None or host.credential_id is None:
            await websocket.close(code=4404, reason="Host or credential not found")
            return
        target = TargetHost(
            host_id=str(host.id),
            ci_id=host.ci_id,
            hostname=host.hostname,
            ip=host.ip,
            port=host.port,
            os_family=host.os_family,
            env_tag=host.env_tag,
        )
        vault = LocalVaultProvider(db)
        try:
            cred = await vault.resolve(
                str(host.credential_id),
                target,
                UserContext(
                    user_id=str(actor_uuid),
                    username=str(ticket_data.get("username") or "unknown"),
                    role=str(ticket_data.get("role") or "operator"),
                ),
            )
        except CredentialResolutionError:
            await websocket.close(code=4403, reason="Credential decryption failed")
            return

        term_sess = TerminalSession(
            host_id=host.id,
            host_hostname=host.hostname,
            host_env_tag=host.env_tag,
            user_id=actor_uuid,
            username=str(ticket_data.get("username") or "unknown"),
            client_ip=ticket_data.get("client_ip"),
            status=TerminalSessionStatus.ACTIVE.value,
            command_count=0,
            command_history=[],
            high_risk_hits=0,
        )
        db.add(term_sess)
        await db.flush()
        session_id = term_sess.id
        await record_audit(
            db,
            actor_id=actor_uuid,
            actor_name=term_sess.username,
            action="TERMINAL_SESSION_OPENED",
            resource_type="terminal_session",
            resource_id=str(session_id),
            env_tag=host.env_tag,
            risk_level="HIGH" if host.env_tag == EnvTag.PRD.value else "LOW",
            detail={"hostname": host.hostname, "ci_id": host.ci_id},
            client_ip=ticket_data.get("client_ip"),
        )
        await db.commit()

    await websocket.accept()
    command_history: list[dict] = []
    command_count = 0
    high_risk_hits = 0
    tracker = TerminalLineTracker()

    try:
        async with open_ssh_pty(target, cred, cols=cols, rows=rows) as proc:
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "ready",
                        "session_id": str(session_id),
                        "hostname": target.hostname,
                        "env_tag": target.env_tag,
                    },
                    ensure_ascii=False,
                )
            )

            async def _pump_ssh_stream(stream) -> None:
                while True:
                    chunk = await stream.read(4096)
                    if not chunk:
                        break
                    tracker.observe_output(chunk)
                    await websocket.send_text(
                        json.dumps({"type": "output", "data": chunk}, ensure_ascii=False)
                    )

            async def _pump_ws_input() -> None:
                nonlocal command_count, high_risk_hits
                while True:
                    raw_msg = await websocket.receive_text()
                    try:
                        frame = json.loads(raw_msg)
                    except Exception:
                        continue
                    ftype = frame.get("type")
                    if ftype == "resize":
                        c = int(frame.get("cols") or 120)
                        r = int(frame.get("rows") or 36)
                        try:
                            proc.change_terminal_size(max(20, min(c, 400)), max(10, min(r, 160)))
                        except Exception:
                            pass
                        continue
                    if ftype != "input":
                        continue
                    data = str(frame.get("data") or "")
                    for kind, payload, suppress_history in tracker.feed_input(data):
                        if kind == "forward":
                            proc.stdin.write(payload)
                        elif kind == "command":
                            check = inspect_terminal_command(payload)
                            if check["empty"]:
                                proc.stdin.write("\r")
                                continue
                            ts_iso = datetime.now(timezone.utc).isoformat()
                            if check["blocked"]:
                                high_risk_hits += 1
                                rule_ids = [f["rule_id"] for f in check["findings"] if f["level"] == "BLOCK"]
                                command_history.append(
                                    {
                                        "ts": ts_iso,
                                        "command": check["safe_cmd"],
                                        "blocked": True,
                                        "rule_ids": rule_ids,
                                    }
                                )
                                # Hard block: clear remote line buffer with Ctrl+C instead of pressing Enter
                                proc.stdin.write("\x03")
                                async with session_factory() as adb:
                                    ts_live = (
                                        await adb.execute(select(TerminalSession).where(TerminalSession.id == session_id))
                                    ).scalar_one_or_none()
                                    if ts_live is not None:
                                        ts_live.high_risk_hits = high_risk_hits
                                        ts_live.command_count = command_count
                                        ts_live.command_history = list(command_history[-500:])
                                    await record_audit(
                                        adb,
                                        actor_id=actor_uuid,
                                        actor_name=str(ticket_data.get("username") or "unknown"),
                                        action="TERMINAL_HIGH_RISK_COMMAND",
                                        resource_type="terminal_session",
                                        resource_id=str(session_id),
                                        env_tag=target.env_tag,
                                        risk_level="CRITICAL",
                                        detail={
                                            "hostname": target.hostname,
                                            "command": check["safe_cmd"],
                                            "rule_ids": rule_ids,
                                        },
                                        client_ip=ticket_data.get("client_ip"),
                                    )
                                    await adb.commit()
                                notify_event_async(
                                    session_factory,
                                    event_type="COMMAND_BLOCKED",
                                    title=f"WebSSH 终端高危指令拦截 ({target.hostname})",
                                    lines=[
                                        f"操作人：{ticket_data.get('username') or 'unknown'}",
                                        f"环境：{target.env_tag}",
                                        f"命中规则：{', '.join(rule_ids)}",
                                    ],
                                    link_path="/audit",
                                    severity="CRITICAL",
                                )
                                warn_banner = (
                                    f"\r\n\x1b[1;31m[AI Ops 安全拦截] 命中高危禁用规则 ({', '.join(rule_ids)})，"
                                    f"已强制阻断回车下发并记入 CRITICAL 安全审计！\x1b[0m\r\n"
                                )
                                await websocket.send_text(
                                    json.dumps({"type": "output", "data": warn_banner}, ensure_ascii=False)
                                )
                                await websocket.send_text(
                                    json.dumps(
                                        {
                                            "type": "security_alert",
                                            "rule_ids": rule_ids,
                                            "command": check["safe_cmd"],
                                        },
                                        ensure_ascii=False,
                                    )
                                )
                            else:
                                proc.stdin.write("\r")
                                if not suppress_history:
                                    command_count += 1
                                    command_history.append(
                                        {
                                            "ts": ts_iso,
                                            "command": check["safe_cmd"],
                                            "blocked": False,
                                        }
                                    )
                                    async with session_factory() as adb:
                                        ts_live = (
                                            await adb.execute(select(TerminalSession).where(TerminalSession.id == session_id))
                                        ).scalar_one_or_none()
                                        if ts_live is not None:
                                            ts_live.command_count = command_count
                                            ts_live.command_history = list(command_history[-500:])
                                            await adb.commit()

            tasks = [
                asyncio.create_task(_pump_ssh_stream(proc.stdout)),
                asyncio.create_task(_pump_ssh_stream(proc.stderr)),
                asyncio.create_task(_pump_ws_input()),
            ]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                exc = t.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    raise exc
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        try:
            await websocket.send_text(
                json.dumps(
                    {"type": "error", "message": f"WebSSH 连接异常结束：{type(exc).__name__}"},
                    ensure_ascii=False,
                )
            )
        except Exception:
            pass
    finally:
        async def _finalize_session() -> None:
            async with session_factory() as db:
                ts_row = (
                    await db.execute(select(TerminalSession).where(TerminalSession.id == session_id))
                ).scalar_one_or_none()
                if ts_row is not None:
                    ts_row.status = TerminalSessionStatus.CLOSED.value
                    ts_row.command_count = command_count
                    ts_row.command_history = command_history[-500:]
                    ts_row.high_risk_hits = high_risk_hits
                    ts_row.closed_at = datetime.now(timezone.utc)
                    await record_audit(
                        db,
                        actor_id=actor_uuid,
                        actor_name=ts_row.username,
                        action="TERMINAL_SESSION_CLOSED",
                        resource_type="terminal_session",
                        resource_id=str(session_id),
                        env_tag=ts_row.host_env_tag,
                        risk_level="HIGH" if high_risk_hits > 0 else "LOW",
                        detail={
                            "hostname": ts_row.host_hostname,
                            "command_count": command_count,
                            "high_risk_hits": high_risk_hits,
                        },
                        client_ip=ticket_data.get("client_ip"),
                    )
                    await db.commit()

        try:
            await asyncio.shield(_finalize_session())
        except Exception:
            pass
        try:
            await websocket.close()
        except Exception:
            pass
