import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class AIAgentCreateRequest(BaseModel):
    slug: str = Field(..., min_length=2, max_length=64, pattern=r"^[a-z0-9-]+$")
    name: str = Field(..., min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    role_badge: str = Field(default="自定义智能体", max_length=64)
    system_prompt: str = Field(..., min_length=10, max_length=8000)
    bound_kb_ids: list[str] = Field(default_factory=list)
    allowed_tool_categories: list[str] = Field(default_factory=list)
    allow_readonly_script_exec: bool = False
    quick_prompts: list[str] = Field(default_factory=list)
    enabled: bool = True


class AIAgentUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    role_badge: str | None = Field(default=None, max_length=64)
    system_prompt: str | None = Field(default=None, min_length=10, max_length=8000)
    bound_kb_ids: list[str] | None = None
    allowed_tool_categories: list[str] | None = None
    allow_readonly_script_exec: bool | None = None
    quick_prompts: list[str] | None = None
    enabled: bool | None = None


class AIAgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    name: str
    description: str | None = None
    role_badge: str
    system_prompt: str
    bound_kb_ids: list[str] = Field(default_factory=list)
    allowed_tool_categories: list[str] = Field(default_factory=list)
    allow_readonly_script_exec: bool
    quick_prompts: list[str] = Field(default_factory=list)
    is_builtin: bool
    enabled: bool
    created_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime
