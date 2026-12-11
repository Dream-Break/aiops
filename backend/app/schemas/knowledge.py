import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class KnowledgeBaseCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    category: str = Field(default="general", max_length=64)


class KnowledgeBaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None = None
    category: str
    is_builtin: bool
    doc_count: int = 0
    published_doc_count: int = 0
    pending_doc_count: int = 0
    chunk_count: int = 0
    bound_agent_count: int = 0
    created_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class KnowledgeDocCreateRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=256)
    content: str = Field(..., min_length=10, max_length=500_000)
    status: Literal["PENDING_REVIEW", "PUBLISHED"] = "PUBLISHED"


class KnowledgeDocReviewRequest(BaseModel):
    decision: Literal["publish", "archive"]


class KnowledgeDocOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kb_id: uuid.UUID
    kb_name: str | None = None
    title: str
    source_type: str
    source_ref_id: str | None = None
    status: str
    content: str
    chunk_count: int
    created_by: uuid.UUID | None = None
    reviewed_by: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    kb_ids: list[uuid.UUID] | None = None
    top_k: int = Field(default=5, ge=1, le=20)


class KnowledgeSearchHit(BaseModel):
    chunk_id: str
    doc_id: str
    doc_title: str
    kb_id: str
    kb_name: str
    score: float
    excerpt: str
    content: str


class KnowledgeSearchResponse(BaseModel):
    mode: str  # hybrid_vector | offline_keyword
    total_hits: int
    items: list[KnowledgeSearchHit] = Field(default_factory=list)


class PostmortemFeedbackRequest(BaseModel):
    kb_id: uuid.UUID | None = None
    title: str = Field(..., min_length=2, max_length=256)
    content: str = Field(..., min_length=10, max_length=500_000)
    source_ref_id: str | None = Field(default=None, max_length=128)
