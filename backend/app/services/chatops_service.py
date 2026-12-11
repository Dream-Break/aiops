import asyncio
import base64
import hashlib
import hmac
import logging
import time
from typing import Any
from urllib.parse import quote_plus, urlencode, urlparse, urlunparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.security import decrypt_secret
from app.models.notification import (
    NotificationChannel,
    NotificationChannelType,
    NotificationLog,
    NotificationLogStatus,
)
from app.services.url_guard import (
    create_safe_async_client,
    ensure_safe_http_response,
    validate_connector_url,
)

logger = logging.getLogger("aiops.chatops")


def mask_webhook_url(url: str) -> str:
    """Mask webhook URL token/path tail so secrets are never exposed via API."""
    try:
        p = urlparse((url or "").strip())
        if not p.scheme or not p.netloc:
            return "https://****"
        segs = [s for s in p.path.split("/") if s]
        if segs:
            segs[-1] = "****"
            masked_path = "/" + "/".join(segs)
        else:
            masked_path = "/****"
        return urlunparse((p.scheme, p.netloc, masked_path, "", "", ""))
    except Exception:
        return "https://****"


def _feishu_sign(secret: str, timestamp: int) -> str:
    string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
    hmac_code = hmac.new(string_to_sign, digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def _dingtalk_sign(secret: str, timestamp_ms: int) -> str:
    string_to_sign = f"{timestamp_ms}\n{secret}".encode("utf-8")
    hmac_code = hmac.new(secret.encode("utf-8"), string_to_sign, digestmod=hashlib.sha256).digest()
    return quote_plus(base64.b64encode(hmac_code).decode("utf-8"))


def build_channel_payload(
    *,
    channel_type: str,
    event_type: str,
    title: str,
    lines: list[str],
    link_path: str = "/dashboard",
    severity: str = "INFO",
    sign_secret: str | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Build native Feishu / WeCom / DingTalk / Generic interactive card payload + query params."""
    portal_base = settings.PUBLIC_PORTAL_URL.rstrip("/")
    full_link = f"{portal_base}{link_path}" if portal_base else link_path
    md_body = "\n".join(f"- {ln}" for ln in lines)
    if full_link:
        md_body += f"\n\n[点击前往 AI Ops Hub 处理]({full_link})"

    sev_upper = (severity or "INFO").upper()
    query_params: dict[str, str] = {}

    if channel_type == NotificationChannelType.FEISHU.value:
        template_color = (
            "red"
            if sev_upper in ("CRITICAL", "HIGH")
            else ("orange" if sev_upper == "WARNING" else ("green" if sev_upper == "SUCCESS" else "blue"))
        )
        payload: dict[str, Any] = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": f"[{event_type}] {title}"},
                    "template": template_color,
                },
                "elements": [
                    {"tag": "markdown", "content": md_body},
                ],
            },
        }
        if sign_secret:
            ts = int(time.time())
            payload["timestamp"] = str(ts)
            payload["sign"] = _feishu_sign(sign_secret, ts)
        return payload, query_params

    if channel_type == NotificationChannelType.WECOM.value:
        color_tag = "warning" if sev_upper in ("CRITICAL", "HIGH", "WARNING") else "info"
        wecom_md = f"### <font color=\"{color_tag}\">[{event_type}] {title}</font>\n{md_body}"
        return {"msgtype": "markdown", "markdown": {"content": wecom_md}}, query_params

    if channel_type == NotificationChannelType.DINGTALK.value:
        if sign_secret:
            ts_ms = int(time.time() * 1000)
            query_params["timestamp"] = str(ts_ms)
            query_params["sign"] = _dingtalk_sign(sign_secret, ts_ms)
        return {
            "msgtype": "markdown",
            "markdown": {
                "title": f"[{event_type}] {title}",
                "text": f"### [{event_type}] {title}\n\n{md_body}",
            },
        }, query_params

    return {
        "event_type": event_type,
        "severity": sev_upper,
        "title": title,
        "lines": lines,
        "link": full_link,
    }, query_params


async def send_to_channel(
    db: AsyncSession,
    *,
    channel: NotificationChannel,
    event_type: str,
    title: str,
    lines: list[str],
    link_path: str = "/dashboard",
    severity: str = "INFO",
) -> NotificationLog:
    """Deliver one ChatOps card to a channel (with AES decryption + SSRF guard)."""
    t0 = time.perf_counter()
    sign_secret: str | None = None
    if channel.sign_secret_ciphertext and channel.sign_secret_nonce:
        try:
            sign_secret = decrypt_secret(channel.sign_secret_ciphertext, channel.sign_secret_nonce)
        except Exception:
            sign_secret = None

    payload, qparams = build_channel_payload(
        channel_type=channel.channel_type,
        event_type=event_type,
        title=title,
        lines=lines,
        link_path=link_path,
        severity=severity,
        sign_secret=sign_secret,
    )

    if channel.connection_mode == "demo_mock":
        log_row = NotificationLog(
            channel_id=channel.id,
            channel_name=channel.name,
            channel_type=channel.channel_type,
            event_type=event_type,
            title=title[:256],
            status=NotificationLogStatus.DEMO_SIMULATED.value,
            duration_ms=max(1, int((time.perf_counter() - t0) * 1000)),
            payload_preview=payload,
        )
        db.add(log_row)
        await db.flush()
        return log_row

    # Live delivery: decrypt URL and enforce SSRF guard + follow_redirects=False
    try:
        raw_url = decrypt_secret(channel.webhook_url_ciphertext, channel.webhook_url_nonce)
    except Exception:
        log_row = NotificationLog(
            channel_id=channel.id,
            channel_name=channel.name,
            channel_type=channel.channel_type,
            event_type=event_type,
            title=title[:256],
            status=NotificationLogStatus.FAILED.value,
            duration_ms=max(1, int((time.perf_counter() - t0) * 1000)),
            error_message="Webhook URL 凭据解密失败",
            payload_preview=payload,
        )
        db.add(log_row)
        await db.flush()
        return log_row

    ok_url, reason = validate_connector_url(raw_url, require_dns_check=True)
    if not ok_url:
        log_row = NotificationLog(
            channel_id=channel.id,
            channel_name=channel.name,
            channel_type=channel.channel_type,
            event_type=event_type,
            title=title[:256],
            status=NotificationLogStatus.FAILED.value,
            duration_ms=max(1, int((time.perf_counter() - t0) * 1000)),
            error_message=reason or "SSRF 防护拦截",
            payload_preview=payload,
        )
        db.add(log_row)
        await db.flush()
        return log_row

    target_url = raw_url
    if qparams:
        sep = "&" if "?" in raw_url else "?"
        target_url = f"{raw_url}{sep}{urlencode(qparams)}"

    st = NotificationLogStatus.SUCCESS.value
    err = None
    try:
        async with create_safe_async_client(timeout=8.0) as client:
            resp = await client.post(target_url, json=payload)
            ensure_safe_http_response(resp)
            try:
                body = resp.json()
            except Exception:
                body = None
            if isinstance(body, dict):
                code = body.get("errcode")
                if code is None:
                    code = body.get("code")
                if code is None:
                    code = body.get("StatusCode")
                if isinstance(code, int) and code != 0:
                    st = NotificationLogStatus.FAILED.value
                    errmsg = str(body.get("errmsg") or body.get("msg") or body.get("StatusMessage") or "")[:120]
                    err = f"平台返回业务错误码 {code}" + (f": {errmsg}" if errmsg else "")
    except Exception as exc:
        st = NotificationLogStatus.FAILED.value
        err = f"推送失败（{type(exc).__name__}）"

    log_row = NotificationLog(
        channel_id=channel.id,
        channel_name=channel.name,
        channel_type=channel.channel_type,
        event_type=event_type,
        title=title[:256],
        status=st,
        duration_ms=max(1, int((time.perf_counter() - t0) * 1000)),
        error_message=err,
        payload_preview=payload,
    )
    db.add(log_row)
    await db.flush()
    return log_row


async def dispatch_event_notifications(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    event_type: str,
    title: str,
    lines: list[str],
    link_path: str = "/dashboard",
    severity: str = "INFO",
) -> int:
    """Broadcast event card to all enabled channels subscribed to event_type."""
    sent = 0
    try:
        async with session_factory() as db:
            channels = list(
                (
                    await db.execute(
                        select(NotificationChannel).where(NotificationChannel.enabled.is_(True))
                    )
                )
                .scalars()
                .all()
            )
            matched = [c for c in channels if event_type in (c.subscribed_events or [])]
            for ch in matched:
                await send_to_channel(
                    db,
                    channel=ch,
                    event_type=event_type,
                    title=title,
                    lines=lines,
                    link_path=link_path,
                    severity=severity,
                )
                sent += 1
            if matched:
                await db.commit()
    except Exception as exc:
        logger.warning("ChatOps event dispatch error (%s)", type(exc).__name__)
    return sent


_bg_tasks: set[asyncio.Task[Any]] = set()


def notify_event_async(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    event_type: str,
    title: str,
    lines: list[str],
    link_path: str = "/dashboard",
    severity: str = "INFO",
) -> None:
    """Fire-and-forget async notification dispatcher so main flows never block."""
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(
            dispatch_event_notifications(
                session_factory,
                event_type=event_type,
                title=title,
                lines=lines,
                link_path=link_path,
                severity=severity,
            )
        )
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
    except RuntimeError:
        pass
