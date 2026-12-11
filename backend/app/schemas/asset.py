import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.asset import AuthType, EnvTag, HostStatus, OsFamily


class CredentialCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    auth_type: AuthType = AuthType.PASSWORD
    username: str = Field(..., min_length=1, max_length=128)
    secret: str = Field(..., min_length=1, max_length=16384)


class CredentialUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    auth_type: AuthType | None = None
    username: str | None = Field(default=None, min_length=1, max_length=128)
    # Optional overwrite-only secret; None or empty string keeps existing ciphertext
    secret: str | None = Field(default=None, max_length=16384)


class CredentialSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    auth_type: AuthType
    username: str
    provider_type: str


class CredentialOut(BaseModel):
    """Strict non-secret response schema. Never exposes plaintext or ciphertext."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None = None
    auth_type: AuthType
    username: str
    provider_type: str
    has_secret: bool = True
    host_count: int = 0
    created_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class HostCreate(BaseModel):
    ci_id: str = Field(..., min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:-]+$")
    hostname: str = Field(..., min_length=1, max_length=128)
    ip: str = Field(..., min_length=1, max_length=128)
    port: int = Field(default=22, ge=1, le=65535)
    os_family: OsFamily = OsFamily.LINUX
    os_distro: str | None = Field(default=None, max_length=128)
    env_tag: EnvTag = EnvTag.DEV
    credential_id: uuid.UUID | None = None
    tags: dict[str, str] = Field(default_factory=dict)


class HostUpdate(BaseModel):
    hostname: str | None = Field(default=None, min_length=1, max_length=128)
    ip: str | None = Field(default=None, min_length=1, max_length=128)
    port: int | None = Field(default=None, ge=1, le=65535)
    os_family: OsFamily | None = None
    os_distro: str | None = Field(default=None, max_length=128)
    env_tag: EnvTag | None = None
    credential_id: uuid.UUID | None = None
    clear_credential: bool = False
    tags: dict[str, str] | None = None


class HostOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    ci_id: str
    hostname: str
    ip: str
    port: int
    os_family: OsFamily
    os_distro: str | None = None
    env_tag: EnvTag
    credential_id: uuid.UUID | None = None
    credential: CredentialSummary | None = None
    tags: dict[str, str] = Field(default_factory=dict)
    status: HostStatus
    last_checked_at: datetime | None = None
    last_check_latency_ms: int | None = None
    last_check_message: str | None = None
    created_at: datetime
    updated_at: datetime


class HostListResponse(BaseModel):
    items: list[HostOut]
    total: int
    page: int
    page_size: int


class HostProbeResult(BaseModel):
    host_id: uuid.UUID
    ci_id: str
    hostname: str
    env_tag: EnvTag
    ok: bool
    status: HostStatus
    latency_ms: int | None = None
    remote_hostname: str | None = None
    detected_os_distro: str | None = None
    message: str
    checked_at: datetime


class BatchProbeRequest(BaseModel):
    host_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)


class BatchProbeResponse(BaseModel):
    total: int
    online_count: int
    offline_count: int
    results: list[HostProbeResult]
