import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

JSONBType = JSONB().with_variant(JSON(), "sqlite")


class AIAgent(Base):
    """Scenario-specialized read-only AI Ops Agent configuration (Agent Studio)."""

    __tablename__ = "ai_agents"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    role_badge: Mapped[str] = mapped_column(String(64), nullable=False, default="专项智能体")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    bound_kb_ids: Mapped[list] = mapped_column(JSONBType, nullable=False, default=list)
    allowed_tool_categories: Mapped[list] = mapped_column(JSONBType, nullable=False, default=list)
    allow_readonly_script_exec: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    quick_prompts: Mapped[list] = mapped_column(JSONBType, nullable=False, default=list)
    is_builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
