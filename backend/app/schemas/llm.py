import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.asset import OsFamily
from app.models.script import AccessMode, ScriptLanguage


class LLMProviderCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    base_url: str = Field(..., min_length=7, max_length=512, pattern=r"^https?://.+")
    api_key: str | None = Field(default=None, max_length=4096)
    model_name: str = Field(..., min_length=1, max_length=128)
    is_default: bool = False
    enabled: bool = True


class LLMProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    base_url: str | None = Field(default=None, min_length=7, max_length=512, pattern=r"^https?://.+")
    # Overwrite-only: None or blank preserves existing ciphertext unless clear_api_key=True
    api_key: str | None = Field(default=None, max_length=4096)
    clear_api_key: bool = False
    model_name: str | None = Field(default=None, min_length=1, max_length=128)
    is_default: bool | None = None
    enabled: bool | None = None


class LLMProviderOut(BaseModel):
    """Strict zero-plaintext response model."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    base_url: str
    model_name: str
    has_api_key: bool
    is_default: bool
    enabled: bool
    created_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class LLMProviderTestResult(BaseModel):
    provider_id: uuid.UUID
    name: str
    ok: bool
    latency_ms: int
    message: str


class AIGenerateScriptRequest(BaseModel):
    requirement: str = Field(..., min_length=4, max_length=4000)
    host_id: uuid.UUID | None = None
    language: ScriptLanguage = ScriptLanguage.BASH
    os_family: OsFamily = OsFamily.LINUX
    access_mode: AccessMode = AccessMode.WRITE_CHANGE


class AIGenerateScriptResponse(BaseModel):
    mode: str  # llm | mock | mock_fallback
    model_name: str
    fallback_reason: str | None = None
    name: str
    description: str
    category: str
    language: str
    os_family: str
    access_mode: str
    content: str
    rollback_content: str
    params_schema: dict[str, Any]
    explanation: str
    static_scan_result: dict[str, Any]


class AIAuditScriptResponse(BaseModel):
    version_id: uuid.UUID
    version: str
    content_sha256: str
    static_scan_result: dict[str, Any]
    ai_audit_report: dict[str, Any]
