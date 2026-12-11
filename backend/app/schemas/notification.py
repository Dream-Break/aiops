import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.notification import NotificationChannelType

CHATOPS_EVENT_TYPES = (
    "ALERT_CRITICAL",
    "DAG_WAITING_APPROVAL",
    "COMMAND_BLOCKED",
    "INSPECTION_REPORT",
)


class NotificationChannelCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=128)
    channel_type: NotificationChannelType = NotificationChannelType.FEISHU
    connection_mode: Literal["live", "demo_mock"] = "live"
    webhook_url: str = Field(..., min_length=8, max_length=1024)
    sign_secret: str | None = Field(default=None, max_length=512)
    subscribed_events: list[str] = Field(default_factory=lambda: list(CHATOPS_EVENT_TYPES))
    enabled: bool = True


class NotificationChannelUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    channel_type: NotificationChannelType | None = None
    connection_mode: Literal["live", "demo_mock"] | None = None
    webhook_url: str | None = Field(default=None, min_length=8, max_length=1024)
    sign_secret: str | None = Field(default=None, max_length=512)
    subscribed_events: list[str] | None = None
    enabled: bool | None = None


class NotificationChannelOut(BaseModel):
    """Zero-plaintext response schema: never returns raw webhook_url or sign_secret."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    channel_type: str
    connection_mode: str
    webhook_url_masked: str
    has_sign_secret: bool = False
    subscribed_events: list[str] = Field(default_factory=list)
    enabled: bool
    created_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class NotificationLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    channel_id: uuid.UUID | None = None
    channel_name: str
    channel_type: str
    event_type: str
    title: str
    status: str
    duration_ms: int
    error_message: str | None = None
    payload_preview: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
