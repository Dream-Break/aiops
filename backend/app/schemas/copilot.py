import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.copilot import ChatContextType


class ChatSessionCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    context_type: ChatContextType = ChatContextType.GENERAL
    context_id: str | None = Field(default=None, max_length=128)
    agent_id: uuid.UUID | None = None


class ChatSessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    title: str
    context_type: str
    agent_id: uuid.UUID | None = None
    agent_name: str | None = None
    agent_slug: str | None = None
    context_id: str | None = None
    context_snapshot: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class ChatMessageCreateRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=4000)


class ChatMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: uuid.UUID
    role: str
    content: str
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    action_cards: list[dict[str, Any]] = Field(default_factory=list)
    kb_citations: list[dict[str, Any]] = Field(default_factory=list)
    mode: str
    model_name: str
    created_at: datetime


class ChatTurnResponse(BaseModel):
    session: ChatSessionOut
    user_message: ChatMessageOut
    assistant_message: ChatMessageOut


class ReadOnlyToolCatalogOut(BaseModel):
    tools: list[dict[str, Any]]
    excluded_write_tools_count: int
    max_agent_steps: int


class NLWorkflowGenerateRequest(BaseModel):
    requirement: str = Field(..., min_length=4, max_length=4000)
    preferred_host_ids: list[uuid.UUID] = Field(default_factory=list)
    include_approval_gate: bool = True


class NLWorkflowGenerateResponse(BaseModel):
    mode: str
    model_name: str
    fallback_reason: str | None = None
    suggested_name: str
    description: str
    dag_definition: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)
    referenced_published_scripts: list[dict[str, Any]] = Field(default_factory=list)
    referenced_mcp_tools: list[dict[str, Any]] = Field(default_factory=list)


class FailureAnalysisRequest(BaseModel):
    force_refresh: bool = False


class FailureClusterItem(BaseModel):
    cluster_title: str
    count: int
    affected_hosts: list[str]
    exit_codes: list[int | None]
    root_cause: str
    evidence_snippet: str
    suggested_actions: list[str]


class ExecutionFailureAnalysisOut(BaseModel):
    mode: str
    model_name: str
    fallback_reason: str | None = None
    execution_id: str
    overall_summary: str
    failure_clusters: list[FailureClusterItem]
    recommended_next_step: str
    analyzed_at: str
