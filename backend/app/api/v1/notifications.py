import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import encrypt_secret, get_current_user, require_roles
from app.models.notification import NotificationChannel, NotificationLog
from app.models.user import User, UserRole
from app.schemas.notification import (
    NotificationChannelCreate,
    NotificationChannelOut,
    NotificationChannelUpdate,
    NotificationLogOut,
)
from app.services.audit_service import record_audit
from app.services.chatops_service import mask_webhook_url, send_to_channel
from app.services.url_guard import validate_connector_url

router = APIRouter(prefix="/notifications", tags=["notifications"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


def _to_channel_out(c: NotificationChannel) -> NotificationChannelOut:
    return NotificationChannelOut(
        id=c.id,
        name=c.name,
        channel_type=c.channel_type,
        connection_mode=c.connection_mode,
        webhook_url_masked=c.webhook_url_masked,
        has_sign_secret=bool(c.sign_secret_ciphertext),
        subscribed_events=list(c.subscribed_events or []),
        enabled=c.enabled,
        created_by=c.created_by,
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


@router.get("/channels", response_model=list[NotificationChannelOut])
async def list_channels(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[NotificationChannelOut]:
    rows = (
        await db.execute(select(NotificationChannel).order_by(NotificationChannel.created_at.desc()))
    ).scalars().all()
    return [_to_channel_out(r) for r in rows]


@router.post("/channels", response_model=NotificationChannelOut, status_code=status.HTTP_201_CREATED)
async def create_channel(
    payload: NotificationChannelCreate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> NotificationChannelOut:
    dup = (
        await db.execute(select(NotificationChannel).where(NotificationChannel.name == payload.name.strip()))
    ).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"通知通道 '{payload.name}' 已存在")

    ok_url, reason = validate_connector_url(payload.webhook_url, require_dns_check=False)
    if not ok_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason or "Webhook URL 未通过 SSRF 安全校验")

    url_cipher, url_nonce = encrypt_secret(payload.webhook_url.strip())
    masked = mask_webhook_url(payload.webhook_url)
    sec_cipher, sec_nonce = (None, None)
    if payload.sign_secret and payload.sign_secret.strip():
        sec_cipher, sec_nonce = encrypt_secret(payload.sign_secret.strip())

    ch = NotificationChannel(
        name=payload.name.strip(),
        channel_type=payload.channel_type.value,
        connection_mode=payload.connection_mode,
        webhook_url_ciphertext=url_cipher,
        webhook_url_nonce=url_nonce,
        webhook_url_masked=masked,
        sign_secret_ciphertext=sec_cipher,
        sign_secret_nonce=sec_nonce,
        subscribed_events=payload.subscribed_events,
        enabled=payload.enabled,
        created_by=current_user.id,
    )
    db.add(ch)
    await db.flush()
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="CHATOPS_CHANNEL_CREATE",
        resource_type="notification_channel",
        resource_id=str(ch.id),
        risk_level="MEDIUM",
        detail={"name": ch.name, "channel_type": ch.channel_type, "mode": ch.connection_mode},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(ch)
    return _to_channel_out(ch)


@router.patch("/channels/{channel_id}", response_model=NotificationChannelOut)
async def update_channel(
    channel_id: uuid.UUID,
    payload: NotificationChannelUpdate,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> NotificationChannelOut:
    ch = (await db.execute(select(NotificationChannel).where(NotificationChannel.id == channel_id))).scalar_one_or_none()
    if ch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="通知通道不存在")

    if payload.name is not None:
        new_name = payload.name.strip()
        if new_name != ch.name:
            dup = (
                await db.execute(select(NotificationChannel).where(NotificationChannel.name == new_name))
            ).scalar_one_or_none()
            if dup is not None:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="通知通道名称已存在")
        ch.name = new_name
    if payload.channel_type is not None:
        ch.channel_type = payload.channel_type.value
    if payload.connection_mode is not None:
        ch.connection_mode = payload.connection_mode
    if payload.webhook_url is not None and payload.webhook_url.strip():
        ok_url, reason = validate_connector_url(payload.webhook_url, require_dns_check=False)
        if not ok_url:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=reason or "Webhook URL 未通过 SSRF 安全校验")
        ch.webhook_url_ciphertext, ch.webhook_url_nonce = encrypt_secret(payload.webhook_url.strip())
        ch.webhook_url_masked = mask_webhook_url(payload.webhook_url)
    if payload.sign_secret is not None and payload.sign_secret.strip():
        ch.sign_secret_ciphertext, ch.sign_secret_nonce = encrypt_secret(payload.sign_secret.strip())
    if payload.subscribed_events is not None:
        ch.subscribed_events = payload.subscribed_events
    if payload.enabled is not None:
        ch.enabled = payload.enabled

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="CHATOPS_CHANNEL_UPDATE",
        resource_type="notification_channel",
        resource_id=str(ch.id),
        risk_level="MEDIUM",
        detail={"name": ch.name, "enabled": ch.enabled},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(ch)
    return _to_channel_out(ch)


@router.delete("/channels/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_channel(
    channel_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    ch = (await db.execute(select(NotificationChannel).where(NotificationChannel.id == channel_id))).scalar_one_or_none()
    if ch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="通知通道不存在")
    name = ch.name
    await db.delete(ch)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="CHATOPS_CHANNEL_DELETE",
        resource_type="notification_channel",
        resource_id=str(channel_id),
        risk_level="MEDIUM",
        detail={"name": name},
        client_ip=_client_ip(request),
    )
    await db.commit()


@router.post("/channels/{channel_id}/test", response_model=NotificationLogOut)
async def test_channel_card(
    channel_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> NotificationLogOut:
    ch = (await db.execute(select(NotificationChannel).where(NotificationChannel.id == channel_id))).scalar_one_or_none()
    if ch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="通知通道不存在")

    log_row = await send_to_channel(
        db,
        channel=ch,
        event_type="ALERT_CRITICAL",
        title="AI Ops Hub 连通性测试卡片",
        lines=[
            f"通道名称：{ch.name} ({ch.channel_type})",
            f"触发人员：{current_user.username}",
            "当前 ChatOps 通知卡片链路已就绪。",
        ],
        link_path="/integrations",
        severity="INFO",
    )
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="CHATOPS_TEST_CARD",
        resource_type="notification_channel",
        resource_id=str(ch.id),
        risk_level="LOW",
        detail={"status": log_row.status, "mode": ch.connection_mode},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(log_row)
    return NotificationLogOut.model_validate(log_row)


@router.get("/logs", response_model=list[NotificationLogOut])
async def list_notification_logs(
    limit: int = Query(default=40, ge=1, le=200),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[NotificationLogOut]:
    rows = (
        await db.execute(select(NotificationLog).order_by(NotificationLog.created_at.desc()).limit(limit))
    ).scalars().all()
    return [NotificationLogOut.model_validate(r) for r in rows]
