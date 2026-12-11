import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.mcp import ConnectionMode, MCPConnectorCategory, MCPConnectorType


class MCPConnectorCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=128)
    category: MCPConnectorCategory
    connector_type: MCPConnectorType
    connection_mode: ConnectionMode = ConnectionMode.LIVE
    base_url: str = Field(..., min_length=1, max_length=512)
    external_ui_url: str | None = Field(default=None, max_length=512)
    auth_config: dict[str, Any] | None = None
    webhook_secret: str | None = Field(default=None, max_length=512)
    extra_config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class MCPConnectorUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    category: MCPConnectorCategory | None = None
    connector_type: MCPConnectorType | None = None
    connection_mode: ConnectionMode | None = None
    base_url: str | None = Field(default=None, min_length=1, max_length=512)
    external_ui_url: str | None = Field(default=None, max_length=512)
    auth_config: dict[str, Any] | None = None
    clear_auth_config: bool = False
    webhook_secret: str | None = Field(default=None, max_length=512)
    clear_webhook_secret: bool = False
    extra_config: dict[str, Any] | None = None
    enabled: bool | None = None


class MCPConnectorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    category: str
    connector_type: str
    connection_mode: str
    base_url: str
    external_ui_url: str | None = None
    has_auth_config: bool = False
    has_webhook_secret: bool = False
    extra_config: dict[str, Any]
    enabled: bool
    last_health_status: str
    last_health_message: str | None = None
    last_checked_at: datetime | None = None
    created_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class MCPConnectorTestOut(BaseModel):
    connector_id: uuid.UUID
    name: str
    connection_mode: str
    ok: bool
    status: str
    latency_ms: int
    discovered_tools_count: int | None = None
    message: str
    checked_at: datetime


class MCPToolSchemaOut(BaseModel):
    tool_id: str
    connector_id: str
    connector_name: str
    connector_type: str
    category: str
    connection_mode: str
    name: str
    description: str
    permission_level: str
    input_schema: dict[str, Any]


class MCPToolInvokeRequest(BaseModel):
    connector_id: uuid.UUID
    tool_name: str = Field(..., min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)


class MCPToolInvokeResponse(BaseModel):
    tool_id: str
    connector_id: str
    connector_name: str
    connector_type: str
    connection_mode: str
    permission_level: str
    ok: bool
    duration_ms: int
    result: dict[str, Any]
