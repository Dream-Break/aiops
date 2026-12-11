"""M3 tables: ai_chat_sessions, ai_chat_messages, and ensure job_executions.ai_failure_analysis

Revision ID: 0006_m3_agent_copilot
Revises: 0005_m2_mcp_observability_bridge
Create Date: 2026-12-09 15:20:00+00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_m3_agent_copilot"
down_revision: Union[str, None] = "0005_m2_mcp_observability_bridge"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ai_chat_sessions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False, server_default="新排障会话"),
        sa.Column("context_type", sa.String(length=32), nullable=False, server_default="general"),
        sa.Column("context_id", sa.String(length=128), nullable=True),
        sa.Column(
            "context_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_ai_chat_sessions_user_id", "ai_chat_sessions", ["user_id"], unique=False)
    op.create_index("ix_ai_chat_sessions_updated_at", "ai_chat_sessions", ["updated_at"], unique=False)

    op.create_table(
        "ai_chat_messages",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "session_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("ai_chat_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=16), nullable=False, server_default="user"),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "tool_calls",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "action_cards",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("mode", sa.String(length=32), nullable=False, server_default="mock"),
        sa.Column("model_name", sa.String(length=128), nullable=False, server_default="builtin-copilot-v1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_ai_chat_messages_session_id", "ai_chat_messages", ["session_id"], unique=False)
    op.create_index("ix_ai_chat_messages_created_at", "ai_chat_messages", ["created_at"], unique=False)

    # Idempotently ensure job_executions.ai_failure_analysis exists
    bind = op.get_bind()
    cols = {col["name"] for col in sa.inspect(bind).get_columns("job_executions")}
    if "ai_failure_analysis" not in cols:
        op.add_column(
            "job_executions",
            sa.Column("ai_failure_analysis", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        )


def downgrade() -> None:
    op.drop_table("ai_chat_messages")
    op.drop_table("ai_chat_sessions")
