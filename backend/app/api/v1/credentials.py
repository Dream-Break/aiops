import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import encrypt_secret, get_current_user, require_roles
from app.models.asset import Credential, Host
from app.models.user import User, UserRole
from app.schemas.asset import CredentialCreate, CredentialOut, CredentialUpdate
from app.services.audit_service import record_audit

router = APIRouter(prefix="/credentials", tags=["credentials"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _to_credential_out(cred: Credential, host_count: int) -> CredentialOut:
    return CredentialOut(
        id=cred.id,
        name=cred.name,
        description=cred.description,
        auth_type=cred.auth_type,
        username=cred.username,
        provider_type=cred.provider_type,
        has_secret=bool(cred.secret_ciphertext),
        host_count=host_count,
        created_by=cred.created_by,
        created_at=cred.created_at,
        updated_at=cred.updated_at,
    )


@router.get("", response_model=list[CredentialOut])
async def list_credentials(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[CredentialOut]:
    stmt = (
        select(Credential, func.count(Host.id).label("host_count"))
        .outerjoin(Host, Host.credential_id == Credential.id)
        .group_by(Credential.id)
        .order_by(Credential.created_at.desc())
    )
    rows = (await db.execute(stmt)).all()
    return [_to_credential_out(cred, int(count)) for cred, count in rows]


@router.post("", response_model=CredentialOut, status_code=status.HTTP_201_CREATED)
async def create_credential(
    payload: CredentialCreate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> CredentialOut:
    existing = (await db.execute(select(Credential).where(Credential.name == payload.name.strip()))).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="凭证名称已存在")

    ciphertext, nonce = encrypt_secret(payload.secret)
    cred = Credential(
        name=payload.name.strip(),
        description=payload.description,
        auth_type=payload.auth_type.value,
        username=payload.username.strip(),
        secret_ciphertext=ciphertext,
        secret_nonce=nonce,
        provider_type="local_vault",
        created_by=current_user.id,
    )
    db.add(cred)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="CREDENTIAL_CREATE",
        resource_type="credential",
        resource_id=str(cred.id),
        risk_level="MEDIUM",
        detail={"name": cred.name, "auth_type": cred.auth_type, "username": cred.username},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(cred)
    return _to_credential_out(cred, 0)


@router.patch("/{credential_id}", response_model=CredentialOut)
async def update_credential(
    credential_id: uuid.UUID,
    payload: CredentialUpdate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> CredentialOut:
    cred = (await db.execute(select(Credential).where(Credential.id == credential_id))).scalar_one_or_none()
    if cred is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="凭证不存在")

    if payload.name is not None and payload.name.strip() != cred.name:
        dup = (await db.execute(select(Credential).where(Credential.name == payload.name.strip()))).scalar_one_or_none()
        if dup is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="凭证名称已存在")
        cred.name = payload.name.strip()

    if payload.description is not None:
        cred.description = payload.description
    if payload.auth_type is not None and payload.auth_type.value != cred.auth_type:
        if not payload.secret or not payload.secret.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="变更凭证认证方式（密码 / SSH 私钥）时必须同时传入新的密钥内容",
            )
        cred.auth_type = payload.auth_type.value
    if payload.username is not None:
        cred.username = payload.username.strip()

    secret_rotated = False
    if payload.secret:
        ciphertext, nonce = encrypt_secret(payload.secret)
        cred.secret_ciphertext = ciphertext
        cred.secret_nonce = nonce
        secret_rotated = True

    host_count = int(
        (await db.execute(select(func.count(Host.id)).where(Host.credential_id == cred.id))).scalar_one()
    )

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="CREDENTIAL_UPDATE",
        resource_type="credential",
        resource_id=str(cred.id),
        risk_level="HIGH" if secret_rotated else "MEDIUM",
        detail={"name": cred.name, "secret_rotated": secret_rotated},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(cred)
    return _to_credential_out(cred, host_count)


@router.delete("/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_credential(
    credential_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    cred = (await db.execute(select(Credential).where(Credential.id == credential_id))).scalar_one_or_none()
    if cred is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="凭证不存在")

    bound_hosts = int(
        (await db.execute(select(func.count(Host.id)).where(Host.credential_id == cred.id))).scalar_one()
    )
    if bound_hosts > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"该凭证正被 {bound_hosts} 台主机资产引用，请先解绑后再删除",
        )

    cred_name = cred.name
    await db.delete(cred)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="CREDENTIAL_DELETE",
        resource_type="credential",
        resource_id=str(credential_id),
        risk_level="HIGH",
        detail={"name": cred_name},
        client_ip=_client_ip(request),
    )
    await db.commit()
