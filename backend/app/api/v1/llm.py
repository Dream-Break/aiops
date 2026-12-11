import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import encrypt_secret, get_current_user, require_roles
from app.models.llm import LLMProvider
from app.models.user import User, UserRole
from app.schemas.llm import (
    LLMProviderCreate,
    LLMProviderOut,
    LLMProviderTestResult,
    LLMProviderUpdate,
)
from app.services.ai_service import test_llm_provider_connection
from app.services.audit_service import record_audit
from app.services.url_guard import validate_connector_url

router = APIRouter(prefix="/llm-providers", tags=["llm-providers"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _to_out(p: LLMProvider) -> LLMProviderOut:
    return LLMProviderOut(
        id=p.id,
        name=p.name,
        base_url=p.base_url,
        model_name=p.model_name,
        has_api_key=bool(p.api_key_ciphertext),
        is_default=p.is_default,
        enabled=p.enabled,
        created_by=p.created_by,
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


@router.get("", response_model=list[LLMProviderOut])
async def list_llm_providers(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[LLMProviderOut]:
    rows = (await db.execute(select(LLMProvider).order_by(LLMProvider.is_default.desc(), LLMProvider.created_at.desc()))).scalars().all()
    return [_to_out(p) for p in rows]


@router.post("", response_model=LLMProviderOut, status_code=status.HTTP_201_CREATED)
async def create_llm_provider(
    payload: LLMProviderCreate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> LLMProviderOut:
    dup = (await db.execute(select(LLMProvider).where(LLMProvider.name == payload.name.strip()))).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="模型网关配置名称已存在")

    ok_url, reason = validate_connector_url(payload.base_url, require_dns_check=False, allow_loopback=True)
    if not ok_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason or "模型网关 Base URL 未通过 SSRF 安全校验")

    if payload.is_default:
        await db.execute(update(LLMProvider).values(is_default=False))

    ciphertext: str | None = None
    nonce: str | None = None
    if payload.api_key and payload.api_key.strip():
        ciphertext, nonce = encrypt_secret(payload.api_key.strip())

    provider = LLMProvider(
        name=payload.name.strip(),
        base_url=payload.base_url.strip(),
        api_key_ciphertext=ciphertext,
        api_key_nonce=nonce,
        model_name=payload.model_name.strip(),
        is_default=payload.is_default,
        enabled=payload.enabled,
        created_by=current_user.id,
    )
    db.add(provider)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="LLM_PROVIDER_CREATE",
        resource_type="llm_provider",
        resource_id=str(provider.id),
        risk_level="MEDIUM",
        detail={"name": provider.name, "base_url": provider.base_url, "model_name": provider.model_name},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(provider)
    return _to_out(provider)


@router.patch("/{provider_id}", response_model=LLMProviderOut)
async def update_llm_provider(
    provider_id: uuid.UUID,
    payload: LLMProviderUpdate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> LLMProviderOut:
    provider = (await db.execute(select(LLMProvider).where(LLMProvider.id == provider_id))).scalar_one_or_none()
    if provider is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="模型网关配置不存在")

    if payload.name is not None and payload.name.strip() != provider.name:
        dup = (await db.execute(select(LLMProvider).where(LLMProvider.name == payload.name.strip()))).scalar_one_or_none()
        if dup is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="模型网关配置名称已存在")
        provider.name = payload.name.strip()

    if payload.base_url is not None:
        ok_url, reason = validate_connector_url(payload.base_url, require_dns_check=False, allow_loopback=True)
        if not ok_url:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason or "模型网关 Base URL 未通过 SSRF 安全校验")
        provider.base_url = payload.base_url.strip()
    if payload.model_name is not None:
        provider.model_name = payload.model_name.strip()
    if payload.enabled is not None:
        provider.enabled = payload.enabled
    if payload.is_default is True:
        await db.execute(update(LLMProvider).where(LLMProvider.id != provider.id).values(is_default=False))
        provider.is_default = True
    elif payload.is_default is False:
        provider.is_default = False

    key_rotated = False
    if payload.clear_api_key:
        provider.api_key_ciphertext = None
        provider.api_key_nonce = None
        key_rotated = True
    elif payload.api_key and payload.api_key.strip():
        ciphertext, nonce = encrypt_secret(payload.api_key.strip())
        provider.api_key_ciphertext = ciphertext
        provider.api_key_nonce = nonce
        key_rotated = True

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="LLM_PROVIDER_UPDATE",
        resource_type="llm_provider",
        resource_id=str(provider.id),
        risk_level="MEDIUM",
        detail={"name": provider.name, "key_rotated": key_rotated, "enabled": provider.enabled},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(provider)
    return _to_out(provider)


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_llm_provider(
    provider_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    provider = (await db.execute(select(LLMProvider).where(LLMProvider.id == provider_id))).scalar_one_or_none()
    if provider is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="模型网关配置不存在")
    name = provider.name
    await db.delete(provider)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="LLM_PROVIDER_DELETE",
        resource_type="llm_provider",
        resource_id=str(provider_id),
        risk_level="MEDIUM",
        detail={"name": name},
        client_ip=_client_ip(request),
    )
    await db.commit()


@router.post("/{provider_id}/test", response_model=LLMProviderTestResult)
async def test_llm_provider(
    provider_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> LLMProviderTestResult:
    provider = (await db.execute(select(LLMProvider).where(LLMProvider.id == provider_id))).scalar_one_or_none()
    if provider is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="模型网关配置不存在")

    res = await test_llm_provider_connection(provider)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="LLM_PROVIDER_TEST",
        resource_type="llm_provider",
        resource_id=str(provider.id),
        risk_level="LOW",
        detail={"name": provider.name, "ok": res["ok"], "latency_ms": res["latency_ms"]},
        client_ip=_client_ip(request),
    )
    await db.commit()
    return LLMProviderTestResult(
        provider_id=provider.id,
        name=provider.name,
        ok=res["ok"],
        latency_ms=res["latency_ms"],
        message=res["message"],
    )
