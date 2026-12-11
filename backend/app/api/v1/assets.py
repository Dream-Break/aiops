import asyncio
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_current_user, require_roles
from app.models.asset import Credential, EnvTag, Host, HostStatus, OsFamily
from app.models.execution import ExecutionHostTask
from app.models.user import User, UserRole
from app.schemas.asset import (
    BatchProbeRequest,
    BatchProbeResponse,
    HostCreate,
    HostListResponse,
    HostOut,
    HostProbeResult,
    HostUpdate,
)
from app.services.audit_service import record_audit
from app.services.executor import (
    HealthResult,
    LocalVaultProvider,
    ResolvedCredential,
    SSHExecutor,
    TargetHost,
    UserContext,
    WinRMExecutor,
)
from app.services.executor.local_vault import CredentialResolutionError

router = APIRouter(prefix="/hosts", tags=["hosts"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def _tcp_probe_windows(ip: str, port: int, timeout: int) -> HealthResult:
    start = time.perf_counter()
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=timeout)
        writer.close()
        await writer.wait_closed()
        elapsed = int((time.perf_counter() - start) * 1000)
        return HealthResult(
            ok=True,
            latency_ms=elapsed,
            message=f"WinRM 端口 {port} TCP 连通正常（耗时 {elapsed}ms，完整 WinRM 协议认证将在 Sprint 3 启用）",
        )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        return HealthResult(
            ok=False,
            latency_ms=elapsed,
            message=f"WinRM 端口 {port} 不可达：{type(exc).__name__}",
        )


def _to_target(host: Host) -> TargetHost:
    return TargetHost(
        host_id=str(host.id),
        ci_id=host.ci_id,
        hostname=host.hostname,
        ip=host.ip,
        port=host.port,
        os_family=host.os_family,
        env_tag=host.env_tag,
    )


async def _run_network_probe(
    target: TargetHost,
    resolved_cred: ResolvedCredential | None,
    resolve_error: str | None,
) -> HealthResult:
    if resolve_error:
        return HealthResult(ok=False, latency_ms=0, message=resolve_error)
    if resolved_cred is None:
        return HealthResult(ok=False, latency_ms=0, message="主机未绑定登录凭证，无法执行连通性探测")
    if target.os_family == OsFamily.WINDOWS.value:
        winrm_exec = WinRMExecutor()
        return await winrm_exec.test_connection(target, resolved_cred)
    executor = SSHExecutor()
    return await executor.test_connection(target, resolved_cred)


@router.get("", response_model=HostListResponse)
async def list_hosts(
    env_tag: EnvTag | None = Query(default=None),
    status_filter: HostStatus | None = Query(default=None, alias="status"),
    os_family: OsFamily | None = Query(default=None),
    q: str | None = Query(default=None, max_length=128),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> HostListResponse:
    stmt = select(Host).options(selectinload(Host.credential))
    count_stmt = select(func.count(Host.id))

    filters = []
    if env_tag is not None:
        filters.append(Host.env_tag == env_tag.value)
    if status_filter is not None:
        filters.append(Host.status == status_filter.value)
    if os_family is not None:
        filters.append(Host.os_family == os_family.value)
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        filters.append(
            or_(
                Host.ci_id.ilike(pattern),
                Host.hostname.ilike(pattern),
                Host.ip.ilike(pattern),
            )
        )

    for flt in filters:
        stmt = stmt.where(flt)
        count_stmt = count_stmt.where(flt)

    total = int((await db.execute(count_stmt)).scalar_one())
    stmt = stmt.order_by(Host.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    hosts = (await db.execute(stmt)).scalars().all()

    return HostListResponse(
        items=[HostOut.model_validate(h) for h in hosts],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{host_id}", response_model=HostOut)
async def get_host(
    host_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> HostOut:
    host = (
        await db.execute(select(Host).options(selectinload(Host.credential)).where(Host.id == host_id))
    ).scalar_one_or_none()
    if host is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="主机资产不存在")
    return HostOut.model_validate(host)


@router.post("", response_model=HostOut, status_code=status.HTTP_201_CREATED)
async def create_host(
    payload: HostCreate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> HostOut:
    existing = (await db.execute(select(Host).where(Host.ci_id == payload.ci_id.strip()))).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"CI 主键 '{payload.ci_id}' 已存在")

    if payload.credential_id is not None:
        cred = (await db.execute(select(Credential).where(Credential.id == payload.credential_id))).scalar_one_or_none()
        if cred is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="绑定的凭证不存在")

    host = Host(
        ci_id=payload.ci_id.strip(),
        hostname=payload.hostname.strip(),
        ip=payload.ip.strip(),
        port=payload.port,
        os_family=payload.os_family.value,
        os_distro=payload.os_distro,
        env_tag=payload.env_tag.value,
        credential_id=payload.credential_id,
        tags=payload.tags,
        status=HostStatus.UNKNOWN.value,
    )
    db.add(host)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="HOST_CREATE",
        resource_type="host",
        resource_id=str(host.id),
        env_tag=host.env_tag,
        risk_level="HIGH" if host.env_tag == EnvTag.PRD.value else "LOW",
        detail={"ci_id": host.ci_id, "hostname": host.hostname, "ip": host.ip, "env_tag": host.env_tag},
        client_ip=_client_ip(request),
    )
    await db.commit()

    refreshed = (
        await db.execute(select(Host).options(selectinload(Host.credential)).where(Host.id == host.id))
    ).scalar_one()
    return HostOut.model_validate(refreshed)


@router.patch("/{host_id}", response_model=HostOut)
async def update_host(
    host_id: uuid.UUID,
    payload: HostUpdate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> HostOut:
    host = (await db.execute(select(Host).where(Host.id == host_id))).scalar_one_or_none()
    if host is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="主机资产不存在")

    old_env_tag = host.env_tag
    new_env_tag = payload.env_tag.value if payload.env_tag is not None else old_env_tag
    env_changed = new_env_tag != old_env_tag
    involves_prd = old_env_tag == EnvTag.PRD.value or new_env_tag == EnvTag.PRD.value

    if (env_changed or involves_prd) and current_user.role != UserRole.ADMIN.value:
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="HOST_UPDATE_BLOCKED",
            resource_type="host",
            resource_id=str(host.id),
            env_tag=old_env_tag,
            risk_level="HIGH",
            detail={
                "ci_id": host.ci_id,
                "reason": "admin_required_for_env_change_or_prd_host",
                "old_env_tag": old_env_tag,
                "new_env_tag": new_env_tag,
            },
            client_ip=_client_ip(request),
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="安全门禁拒绝：修改主机环境标签或编辑 PRD 生产主机仅限 admin 角色执行",
        )

    if payload.clear_credential:
        host.credential_id = None
    elif payload.credential_id is not None:
        cred = (await db.execute(select(Credential).where(Credential.id == payload.credential_id))).scalar_one_or_none()
        if cred is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="绑定的凭证不存在")
        host.credential_id = payload.credential_id

    if payload.hostname is not None:
        host.hostname = payload.hostname.strip()
    if payload.ip is not None:
        host.ip = payload.ip.strip()
    if payload.port is not None:
        host.port = payload.port
    if payload.os_family is not None:
        host.os_family = payload.os_family.value
    if payload.os_distro is not None:
        host.os_distro = payload.os_distro
    if payload.env_tag is not None:
        host.env_tag = payload.env_tag.value
    if payload.tags is not None:
        host.tags = payload.tags

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="HOST_UPDATE",
        resource_type="host",
        resource_id=str(host.id),
        env_tag=host.env_tag,
        risk_level="HIGH" if (involves_prd or env_changed) else "LOW",
        detail={
            "ci_id": host.ci_id,
            "hostname": host.hostname,
            "old_env_tag": old_env_tag,
            "new_env_tag": host.env_tag,
            "env_transition": f"{old_env_tag} -> {host.env_tag}",
        },
        client_ip=_client_ip(request),
    )
    await db.commit()

    refreshed = (
        await db.execute(select(Host).options(selectinload(Host.credential)).where(Host.id == host.id))
    ).scalar_one()
    return HostOut.model_validate(refreshed)


@router.delete("/{host_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_host(
    host_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> None:
    host = (await db.execute(select(Host).where(Host.id == host_id))).scalar_one_or_none()
    if host is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="主机资产不存在")

    if host.env_tag == EnvTag.PRD.value and current_user.role != UserRole.ADMIN.value:
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="HOST_DELETE_BLOCKED",
            resource_type="host",
            resource_id=str(host.id),
            env_tag=host.env_tag,
            risk_level="HIGH",
            detail={"ci_id": host.ci_id, "reason": "admin_required_for_prd_delete"},
            client_ip=_client_ip(request),
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="安全门禁拒绝：删除 PRD 生产主机仅限 admin 角色执行",
        )

    has_exec_task = (
        await db.execute(select(ExecutionHostTask.id).where(ExecutionHostTask.host_id == host_id).limit(1))
    ).scalar_one_or_none()
    if has_exec_task is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="该主机已有历史作业执行记录引用，不可直接删除",
        )

    ci_id = host.ci_id
    env_tag = host.env_tag
    await db.delete(host)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="HOST_DELETE",
        resource_type="host",
        resource_id=str(host_id),
        env_tag=env_tag,
        risk_level="HIGH" if env_tag == EnvTag.PRD.value else "MEDIUM",
        detail={"ci_id": ci_id, "old_env_tag": env_tag},
        client_ip=_client_ip(request),
    )
    await db.commit()


@router.post("/{host_id}/test-connection", response_model=HostProbeResult)
async def test_host_connection(
    host_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> HostProbeResult:
    host = (await db.execute(select(Host).where(Host.id == host_id))).scalar_one_or_none()
    if host is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="主机资产不存在")

    target = _to_target(host)
    operator_ctx = UserContext(user_id=str(current_user.id), username=current_user.username, role=current_user.role)
    vault = LocalVaultProvider(db)

    resolved_cred: ResolvedCredential | None = None
    resolve_error: str | None = None
    if host.credential_id is not None:
        try:
            resolved_cred = await vault.resolve(str(host.credential_id), target, operator_ctx)
        except CredentialResolutionError as exc:
            resolve_error = str(exc)

    health = await _run_network_probe(target, resolved_cred, resolve_error)
    checked_at = datetime.now(timezone.utc)
    new_status = HostStatus.ONLINE if health.ok else HostStatus.OFFLINE

    host.status = new_status.value
    host.last_checked_at = checked_at
    host.last_check_latency_ms = health.latency_ms
    host.last_check_message = health.message[:512]
    if health.ok and health.os_distro:
        host.os_distro = health.os_distro[:128]

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="HOST_SSH_PROBE",
        resource_type="host",
        resource_id=str(host.id),
        env_tag=host.env_tag,
        risk_level="LOW",
        detail={
            "ci_id": host.ci_id,
            "ok": health.ok,
            "latency_ms": health.latency_ms,
            "message": health.message,
        },
        client_ip=_client_ip(request),
    )
    await db.commit()

    return HostProbeResult(
        host_id=host.id,
        ci_id=host.ci_id,
        hostname=host.hostname,
        env_tag=EnvTag(host.env_tag),
        ok=health.ok,
        status=new_status,
        latency_ms=health.latency_ms,
        remote_hostname=health.remote_hostname,
        detected_os_distro=health.os_distro,
        message=health.message,
        checked_at=checked_at,
    )


@router.post("/batch-test-connection", response_model=BatchProbeResponse)
async def batch_test_host_connections(
    payload: BatchProbeRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> BatchProbeResponse:
    stmt = select(Host)
    if payload.host_ids:
        stmt = stmt.where(Host.id.in_(payload.host_ids))
    hosts = list((await db.execute(stmt.order_by(Host.created_at.desc()).limit(100))).scalars().all())
    if not hosts:
        return BatchProbeResponse(total=0, online_count=0, offline_count=0, results=[])

    # Resolve credentials sequentially using the single AsyncSession before concurrent network I/O
    vault = LocalVaultProvider(db)
    operator_ctx = UserContext(user_id=str(current_user.id), username=current_user.username, role=current_user.role)
    probe_inputs: list[tuple[Host, TargetHost, ResolvedCredential | None, str | None]] = []
    for host in hosts:
        target = _to_target(host)
        resolved: ResolvedCredential | None = None
        err: str | None = None
        if host.credential_id is not None:
            try:
                resolved = await vault.resolve(str(host.credential_id), target, operator_ctx)
            except CredentialResolutionError as exc:
                err = str(exc)
        probe_inputs.append((host, target, resolved, err))

    sem = asyncio.Semaphore(settings.BATCH_PROBE_CONCURRENCY)

    async def _bounded_probe(
        target: TargetHost,
        cred: ResolvedCredential | None,
        err: str | None,
    ) -> HealthResult:
        async with sem:
            return await _run_network_probe(target, cred, err)

    health_results = await asyncio.gather(
        *[_bounded_probe(target, cred, err) for _, target, cred, err in probe_inputs]
    )

    checked_at = datetime.now(timezone.utc)
    results: list[HostProbeResult] = []
    online_count = 0
    offline_count = 0

    for (host, _, _, _), health in zip(probe_inputs, health_results, strict=True):
        new_status = HostStatus.ONLINE if health.ok else HostStatus.OFFLINE
        if health.ok:
            online_count += 1
        else:
            offline_count += 1

        host.status = new_status.value
        host.last_checked_at = checked_at
        host.last_check_latency_ms = health.latency_ms
        host.last_check_message = health.message[:512]
        if health.ok and health.os_distro:
            host.os_distro = health.os_distro[:128]

        results.append(
            HostProbeResult(
                host_id=host.id,
                ci_id=host.ci_id,
                hostname=host.hostname,
                env_tag=EnvTag(host.env_tag),
                ok=health.ok,
                status=new_status,
                latency_ms=health.latency_ms,
                remote_hostname=health.remote_hostname,
                detected_os_distro=health.os_distro,
                message=health.message,
                checked_at=checked_at,
            )
        )

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="HOST_BATCH_SSH_PROBE",
        resource_type="host",
        resource_id="batch",
        risk_level="LOW",
        detail={"total": len(results), "online": online_count, "offline": offline_count},
        client_ip=_client_ip(request),
    )
    await db.commit()

    return BatchProbeResponse(
        total=len(results),
        online_count=online_count,
        offline_count=offline_count,
        results=results,
    )
