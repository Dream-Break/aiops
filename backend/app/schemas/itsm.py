import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.itsm import ITSMConnectorType, ITSMTicketType


class ITSMConnectorCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    connector_type: ITSMConnectorType = ITSMConnectorType.MOCK_ITSM
    base_url: str = Field(default="internal://mock-itsm", min_length=3, max_length=512)
    auth_config: dict[str, Any] | None = None
    webhook_secret: str | None = Field(default=None, max_length=512)
    field_mapping: dict[str, Any] | None = None
    is_default: bool = False
    enabled: bool = True


class ITSMConnectorUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    connector_type: ITSMConnectorType | None = None
    base_url: str | None = Field(default=None, min_length=3, max_length=512)
    auth_config: dict[str, Any] | None = None
    webhook_secret: str | None = Field(default=None, max_length=512)
    field_mapping: dict[str, Any] | None = None
    is_default: bool | None = None
    enabled: bool | None = None


class ITSMConnectorOut(BaseModel):
    """Zero-plaintext response schema for ITSM connectors."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    connector_type: ITSMConnectorType
    base_url: str
    has_auth_config: bool
    has_webhook_secret: bool
    field_mapping: dict[str, Any]
    is_default: bool
    enabled: bool
    created_at: datetime
    updated_at: datetime


class MockTicketCreate(BaseModel):
    ticket_no: str = Field(..., min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9._-]+$")
    ticket_type: ITSMTicketType = ITSMTicketType.CHANGE
    title: str = Field(..., min_length=2, max_length=256)
    status: str = Field(default="SCHEDULED_FOR_IMPLEMENTATION", max_length=64)
    window_start: datetime
    window_end: datetime
    related_ci_ids: list[str] = Field(default_factory=list)


class MockTicketUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=256)
    status: str | None = Field(default=None, max_length=64)
    window_start: datetime | None = None
    window_end: datetime | None = None
    related_ci_ids: list[str] | None = None


class MockTicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    ticket_no: str
    ticket_type: ITSMTicketType
    title: str
    status: str
    window_start: datetime
    window_end: datetime
    related_ci_ids: list[str]
    worklogs: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime


class ChangeGateVerifyRequest(BaseModel):
    connector_id: uuid.UUID | None = None
    ticket_no: str = Field(..., min_length=1, max_length=64)
    target_ci_ids: list[str] = Field(default_factory=list)


class ChangeGateVerifyResponse(BaseModel):
    passed: bool
    connector_id: str | None = None
    connector_name: str | None = None
    ticket_id: str | None = None
    mapped_status: str | None = None
    window_start: str | None = None
    window_end: str | None = None
    ci_match_result: str
    reject_reason: str | None = None


class ITSMWebhookTargets(BaseModel):
    ci_ids: list[str] = Field(default_factory=list)
    env: str | None = None


class ITSMWebhookTriggerRequest(BaseModel):
    external_ticket_id: str = Field(..., min_length=1, max_length=64)
    ticket_type: ITSMTicketType = ITSMTicketType.CHANGE
    target_workflow_id: str = Field(..., min_length=1, max_length=128)
    target_workflow_version: str | None = None
    targets: ITSMWebhookTargets = Field(default_factory=ITSMWebhookTargets)
    inputs: dict[str, Any] = Field(default_factory=dict)
    requested_by: str = Field(default="itsm-system", max_length=128)
    callback_url: str | None = Field(default=None, max_length=512)


class ITSMFlatTriggerRequest(BaseModel):
    """Zero-nesting flat trigger payload tailored for BMC Helix Filter / Ivanti Quick Action."""

    ticket_no: str = Field(..., min_length=1, max_length=64)
    workflow: str = Field(..., min_length=1, max_length=128)
    hosts: str | list[str] = Field(default="")
    requester: str = Field(default="itsm-system", max_length=128)
    params: str | dict[str, Any] | None = None
