import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import hash_password, require_roles
from app.models.user import User, UserRole
from app.schemas.auth import UserCreate, UserOut, UserUpdate
from app.services.audit_service import record_audit

router = APIRouter(prefix="/users", tags=["users"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


@router.get("", response_model=list[UserOut])
async def list_users(
    _: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> list[UserOut]:
    result = await db.execute(select(User).order_by(User.created_at.asc()))
    return [UserOut.model_validate(u) for u in result.scalars().all()]


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: UserCreate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    existing = (await db.execute(select(User).where(User.username == payload.username))).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="用户名已存在")

    user = User(
        username=payload.username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name,
        role=payload.role.value,
        is_active=payload.is_active,
    )
    db.add(user)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="USER_CREATE",
        resource_type="user",
        resource_id=str(user.id),
        risk_level="MEDIUM",
        detail={"username": user.username, "role": user.role},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(user)
    return UserOut.model_validate(user)


@router.patch("/{user_id}", response_model=UserOut)
async def update_user(
    user_id: uuid.UUID,
    payload: UserUpdate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")

    if user.id == current_user.id:
        if payload.is_active is False:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="禁止禁用当前登录管理员自身账号")
        if payload.role is not None and payload.role != UserRole.ADMIN:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="禁止降级当前登录管理员自身角色")

    changes: dict = {}
    if payload.display_name is not None:
        user.display_name = payload.display_name
        changes["display_name"] = payload.display_name
    if payload.role is not None:
        user.role = payload.role.value
        changes["role"] = payload.role.value
    if payload.is_active is not None:
        user.is_active = payload.is_active
        changes["is_active"] = payload.is_active
    if payload.password:
        user.password_hash = hash_password(payload.password)
        changes["password_reset"] = True

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="USER_UPDATE",
        resource_type="user",
        resource_id=str(user.id),
        risk_level="MEDIUM",
        detail={"target_username": user.username, "changes": changes},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(user)
    return UserOut.model_validate(user)
