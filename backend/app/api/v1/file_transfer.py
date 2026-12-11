import asyncio
import hashlib
import json
import posixpath
import uuid
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.core.security import get_current_user, require_roles
from app.models.asset import EnvTag, Host, OsFamily
from app.models.file_transfer import (
    FileTransferHostTask,
    FileTransferJob,
    FileTransferStatus,
    TransferType,
)
from app.models.user import User, UserRole
from app.schemas.file_transfer import FileFetchRequest, FileTransferJobOut
from app.services.audit_service import record_audit
from app.services.execution_guard import highest_env_tag
from app.services.executor import LocalVaultProvider, TargetHost, UserContext
from app.services.executor.local_vault import CredentialResolutionError
from app.services.file_transfer_service import (
    MAX_TRANSFER_FILE_BYTES,
    SensitivePathBlockedError,
    is_sensitive_fetch_path,
    is_sensitive_upload_path,
    sftp_fetch_from_host,
    sftp_upload_to_host,
    validate_file_mode,
    validate_remote_path,
)
from app.services.itsm_adapter import verify_change_gate

router = APIRouter(prefix="/file-transfers", tags=["file-transfers"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _parse_host_ids(raw: str) -> list[uuid.UUID]:
    text = (raw or "").strip()
    if not text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请至少选择 1 台目标主机")
    try:
        if text.startswith("["):
            items = json.loads(text)
        else:
            items = [x.strip() for x in text.split(",") if x.strip()]
        parsed = list(dict.fromkeys(uuid.UUID(str(i)) for i in items))
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="host_ids 格式无效") from exc
    if not parsed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请至少选择 1 台目标主机")
    return parsed


@router.get("", response_model=list[FileTransferJobOut])
async def list_file_transfer_jobs(
    limit: int = Query(default=30, ge=1, le=100),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[FileTransferJobOut]:
    rows = (
        await db.execute(
            select(FileTransferJob)
            .options(selectinload(FileTransferJob.host_tasks))
            .order_by(FileTransferJob.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return [FileTransferJobOut.model_validate(r) for r in rows]


@router.get("/{job_id}", response_model=FileTransferJobOut)
async def get_file_transfer_job(
    job_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FileTransferJobOut:
    row = (
        await db.execute(
            select(FileTransferJob)
            .options(selectinload(FileTransferJob.host_tasks))
            .where(FileTransferJob.id == job_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文件传输任务不存在")
    return FileTransferJobOut.model_validate(row)


@router.post("/distribute", response_model=FileTransferJobOut, status_code=status.HTTP_201_CREATED)
async def distribute_file_batch(
    request: Request,
    file: UploadFile = File(...),
    host_ids: str = Form(...),
    remote_path: str = Form(...),
    file_mode: str = Form(default="0644"),
    backup_if_exists: bool = Form(default=True),
    itsm_ticket_id: str | None = Form(default=None),
    itsm_connector_id: str | None = Form(default=None),
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> FileTransferJobOut:
    norm_path = validate_remote_path(remote_path)
    norm_mode = validate_file_mode(file_mode)
    parsed_host_ids = _parse_host_ids(host_ids)
    ip = _client_ip(request)

    sensitive_upload_reason = is_sensitive_upload_path(norm_path)
    if sensitive_upload_reason is not None:
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="FILE_DISTRIBUTE_SENSITIVE_BLOCKED",
            resource_type="file_transfer",
            resource_id=norm_path,
            risk_level="CRITICAL",
            detail={"remote_path": norm_path, "reason": sensitive_upload_reason},
            client_ip=ip,
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"安全高危拦截：{sensitive_upload_reason}（已上报 CRITICAL 安全审计）",
        )

    payload_bytes = await file.read(MAX_TRANSFER_FILE_BYTES + 1)
    if len(payload_bytes) > MAX_TRANSFER_FILE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="上传文件体积超过 20MB 硬上限，已拒绝分发",
        )
    file_sha256 = hashlib.sha256(payload_bytes).hexdigest()
    filename = posixpath.basename(file.filename or "payload.bin")[:250]

    hosts = list((await db.execute(select(Host).where(Host.id.in_(parsed_host_ids)))).scalars().all())
    if len(hosts) != len(parsed_host_ids):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="部分目标主机不存在")
    for h in hosts:
        if h.os_family != OsFamily.LINUX.value:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"SFTP 分发仅支持 Linux 主机（{h.hostname}）")
        if h.credential_id is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"主机 {h.hostname} 未绑定登录凭证")

    target_env = highest_env_tag([h.env_tag for h in hosts])
    prd_hosts = [h for h in hosts if h.env_tag == EnvTag.PRD.value]

    conn_uuid = None
    if itsm_connector_id and itsm_connector_id.strip():
        try:
            conn_uuid = uuid.UUID(itsm_connector_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="itsm_connector_id 格式无效",
            ) from exc
    gate_snapshot = None
    if prd_hosts:
        gate = await verify_change_gate(
            db,
            connector_id=conn_uuid,
            ticket_no=itsm_ticket_id,
            target_ci_ids=[h.ci_id for h in prd_hosts],
        )
        gate_snapshot = gate
        if not gate["passed"]:
            await record_audit(
                db,
                actor_id=current_user.id,
                actor_name=current_user.username,
                action="FILE_DISTRIBUTE_CHANGE_GATE_BLOCKED",
                resource_type="file_transfer",
                resource_id=norm_path,
                env_tag="PRD",
                risk_level="HIGH",
                detail={
                    "filename": filename,
                    "remote_path": norm_path,
                    "ticket_id": itsm_ticket_id,
                    "gate": gate,
                },
                client_ip=ip,
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"生产文件分发变更门禁拦截：{gate['reject_reason']}",
            )

    job = FileTransferJob(
        transfer_type=TransferType.DISTRIBUTE.value,
        filename=filename,
        file_size_bytes=len(payload_bytes),
        file_sha256=file_sha256,
        remote_path=norm_path,
        file_mode=norm_mode,
        backup_if_exists=backup_if_exists,
        target_env=target_env,
        itsm_connector_id=conn_uuid,
        itsm_ticket_id=itsm_ticket_id.strip() if itsm_ticket_id else None,
        change_gate_snapshot=gate_snapshot,
        status=FileTransferStatus.RUNNING.value,
        created_by=current_user.id,
    )
    db.add(job)
    await db.flush()

    vault = LocalVaultProvider(db)
    resolved_targets: list[tuple[Host, TargetHost, object]] = []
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
        try:
            cred = await vault.resolve(
                str(h.credential_id),
                target,
                UserContext(user_id=str(current_user.id), username=current_user.username, role=current_user.role),
            )
        except CredentialResolutionError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"主机 {h.hostname} 凭证解密失败：{exc}") from exc
        resolved_targets.append((h, target, cred))

    sem = asyncio.Semaphore(5)

    async def _transfer_one(h: Host, target: TargetHost, cred) -> FileTransferHostTask:
        async with sem:
            try:
                res = await sftp_upload_to_host(
                    target=target,
                    cred=cred,
                    remote_path=norm_path,
                    content=payload_bytes,
                    file_mode=norm_mode,
                    backup_if_exists=backup_if_exists,
                )
                matched_sha = res["remote_sha256"] == file_sha256
                return FileTransferHostTask(
                    job_id=job.id,
                    host_id=h.id,
                    host_hostname=h.hostname,
                    host_env_tag=h.env_tag,
                    status=FileTransferStatus.SUCCESS.value if matched_sha else FileTransferStatus.FAILED.value,
                    backup_path=res.get("backup_path"),
                    remote_sha256=res.get("remote_sha256"),
                    duration_ms=res.get("duration_ms"),
                    error_message=None if matched_sha else "远端 SHA-256 校验不一致",
                    finished_at=datetime.now(timezone.utc),
                )
            except Exception as exc:
                return FileTransferHostTask(
                    job_id=job.id,
                    host_id=h.id,
                    host_hostname=h.hostname,
                    host_env_tag=h.env_tag,
                    status=FileTransferStatus.FAILED.value,
                    error_message=f"SFTP 分发失败：{getattr(exc, 'detail', None) or type(exc).__name__}"[:1000],
                    finished_at=datetime.now(timezone.utc),
                )

    task_rows = await asyncio.gather(*[_transfer_one(h, t, c) for h, t, c in resolved_targets])
    for tr in task_rows:
        db.add(tr)

    ok_cnt = sum(1 for t in task_rows if t.status == FileTransferStatus.SUCCESS.value)
    if ok_cnt == len(task_rows):
        job.status = FileTransferStatus.SUCCESS.value
    elif ok_cnt > 0:
        job.status = FileTransferStatus.PARTIAL_FAILED.value
    else:
        job.status = FileTransferStatus.FAILED.value
    job.finished_at = datetime.now(timezone.utc)

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="FILE_DISTRIBUTE_COMPLETED",
        resource_type="file_transfer",
        resource_id=str(job.id),
        env_tag=target_env,
        risk_level="HIGH" if prd_hosts else "MEDIUM",
        detail={
            "filename": filename,
            "remote_path": norm_path,
            "sha256": file_sha256,
            "host_count": len(task_rows),
            "success_count": ok_cnt,
            "itsm_ticket_id": job.itsm_ticket_id,
        },
        client_ip=ip,
    )
    await db.commit()

    refreshed = (
        await db.execute(
            select(FileTransferJob).options(selectinload(FileTransferJob.host_tasks)).where(FileTransferJob.id == job.id)
        )
    ).scalar_one()
    return FileTransferJobOut.model_validate(refreshed)


@router.post("/fetch")
async def fetch_remote_file(
    payload: FileFetchRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> Response:
    norm_path = validate_remote_path(payload.remote_path)
    host = (await db.execute(select(Host).where(Host.id == payload.host_id))).scalar_one_or_none()
    if host is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标主机不存在")
    if host.os_family != OsFamily.LINUX.value:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="SFTP 文件拉取仅支持 Linux 主机")
    if host.credential_id is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="目标主机未绑定登录凭证")

    ip = _client_ip(request)
    sensitive_reason = is_sensitive_fetch_path(norm_path)
    if sensitive_reason is not None:
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="FILE_FETCH_SENSITIVE_BLOCKED",
            resource_type="host",
            resource_id=str(host.id),
            env_tag=host.env_tag,
            risk_level="CRITICAL",
            detail={"hostname": host.hostname, "remote_path": norm_path, "reason": sensitive_reason},
            client_ip=ip,
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"安全高危拦截：{sensitive_reason}（已上报 CRITICAL 安全审计）",
        )

    target = TargetHost(
        host_id=str(host.id),
        ci_id=host.ci_id,
        hostname=host.hostname,
        ip=host.ip,
        port=host.port,
        os_family=host.os_family,
        env_tag=host.env_tag,
    )
    try:
        cred = await LocalVaultProvider(db).resolve(
            str(host.credential_id),
            target,
            UserContext(user_id=str(current_user.id), username=current_user.username, role=current_user.role),
        )
    except CredentialResolutionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"主机 {host.hostname} 凭证解密失败：{exc}") from exc

    try:
        res = await sftp_fetch_from_host(target=target, cred=cred, remote_path=norm_path)
    except SensitivePathBlockedError as exc:
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="FILE_FETCH_SENSITIVE_BLOCKED",
            resource_type="host",
            resource_id=str(host.id),
            env_tag=host.env_tag,
            risk_level="CRITICAL",
            detail={
                "hostname": host.hostname,
                "remote_path": norm_path,
                "resolved_real_path": exc.real_path,
                "reason": exc.reason,
            },
            client_ip=ip,
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"安全高危拦截：{exc.reason}（已上报 CRITICAL 安全审计）",
        ) from exc
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"远端文件不存在：{norm_path}") from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"SFTP 拉取文件失败：{type(exc).__name__}",
        ) from exc

    data: bytes = res["content"]
    sha256: str = res["sha256"]
    filename = posixpath.basename(norm_path) or "download.bin"

    job = FileTransferJob(
        transfer_type=TransferType.FETCH.value,
        filename=filename[:250],
        file_size_bytes=len(data),
        file_sha256=sha256,
        remote_path=norm_path,
        file_mode=None,
        backup_if_exists=False,
        target_env=host.env_tag,
        status=FileTransferStatus.SUCCESS.value,
        created_by=current_user.id,
        finished_at=datetime.now(timezone.utc),
    )
    db.add(job)
    await db.flush()
    db.add(
        FileTransferHostTask(
            job_id=job.id,
            host_id=host.id,
            host_hostname=host.hostname,
            host_env_tag=host.env_tag,
            status=FileTransferStatus.SUCCESS.value,
            remote_sha256=sha256,
            duration_ms=res["duration_ms"],
            finished_at=datetime.now(timezone.utc),
        )
    )
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="FILE_FETCH_DOWNLOADED",
        resource_type="file_transfer",
        resource_id=str(job.id),
        env_tag=host.env_tag,
        risk_level="MEDIUM" if host.env_tag == EnvTag.PRD.value else "LOW",
        detail={"hostname": host.hostname, "remote_path": norm_path, "size": len(data), "sha256": sha256},
        client_ip=ip,
    )
    await db.commit()

    encoded_name = quote(filename)
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
            "X-File-SHA256": sha256,
            "X-Transfer-Job-Id": str(job.id),
        },
    )
