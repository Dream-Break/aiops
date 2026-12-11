from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import create_access_token, get_current_user, verify_password
from app.models.user import User
from app.schemas.auth import LoginRequest, TokenResponse, UserOut
from app.services.audit_service import record_audit

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    result = await db.execute(select(User).where(User.username == payload.username.strip()))
    user = result.scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        await record_audit(
            db,
            actor_id=user.id if user else None,
            actor_name=payload.username.strip(),
            action="USER_LOGIN_FAILED",
            resource_type="user",
            resource_id=str(user.id) if user else None,
            risk_level="MEDIUM",
            detail={"reason": "invalid_credentials"},
            client_ip=_client_ip(request),
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    if not user.is_active:
        await record_audit(
            db,
            actor_id=user.id,
            actor_name=user.username,
            action="USER_LOGIN_DISABLED",
            resource_type="user",
            resource_id=str(user.id),
            risk_level="MEDIUM",
            detail={"reason": "account_disabled", "role": user.role},
            client_ip=_client_ip(request),
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="账号已被禁用，请联系管理员",
        )

    token, expires_in = create_access_token(user)
    await record_audit(
        db,
        actor_id=user.id,
        actor_name=user.username,
        action="USER_LOGIN",
        resource_type="user",
        resource_id=str(user.id),
        risk_level="LOW",
        detail={"role": user.role},
        client_ip=_client_ip(request),
    )
    await db.commit()

    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        user=UserOut.model_validate(user),
    )


@router.get("/me", response_model=UserOut)
async def get_me(current_user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.model_validate(current_user)


@router.post("/logout")
async def logout(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="USER_LOGOUT",
        resource_type="user",
        resource_id=str(current_user.id),
        risk_level="LOW",
        client_ip=_client_ip(request),
    )
    await db.commit()
    return {"message": "已安全退出登录"}
