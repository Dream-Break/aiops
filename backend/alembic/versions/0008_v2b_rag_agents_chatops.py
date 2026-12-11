"""V2.0-B tables: knowledge_bases, knowledge_documents, knowledge_chunks,
ai_agents, notification_channels, notification_logs, plus session/message extensions.

Revision ID: 0008_v2b_rag_agents_chatops
Revises: 0007_v2a_metrics_terminal_transfer_schedule
Create Date: 2026-12-10 21:20:00+00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_v2b_rag_agents_chatops"
down_revision: Union[str, None] = "0007_v2a_metrics_terminal_transfer_schedule"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Activate pgvector extension natively shipped in pgvector/pgvector:pg16
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # 1. knowledge_bases
    op.create_table(
        "knowledge_bases",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.Column("category", sa.String(length=64), nullable=False, server_default="general"),
        sa.Column("is_builtin", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_knowledge_bases_name", "knowledge_bases", ["name"], unique=True)

    # 2. knowledge_documents
    op.create_table(
        "knowledge_documents",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "kb_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False, server_default="manual"),
        sa.Column("source_ref_id", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PUBLISHED"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "reviewed_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_knowledge_documents_kb_id", "knowledge_documents", ["kb_id"], unique=False)
    op.create_index("ix_knowledge_documents_status", "knowledge_documents", ["status"], unique=False)
    op.create_index("ix_knowledge_documents_created_at", "knowledge_documents", ["created_at"], unique=False)

    # 3. knowledge_chunks
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "kb_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "document_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("chunk_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "keywords",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("embedding_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_knowledge_chunks_kb_id", "knowledge_chunks", ["kb_id"], unique=False)
    op.create_index("ix_knowledge_chunks_document_id", "knowledge_chunks", ["document_id"], unique=False)

    # 4. ai_agents
    op.create_table(
        "ai_agents",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.Column("role_badge", sa.String(length=64), nullable=False, server_default="专项智能体"),
        sa.Column("system_prompt", sa.Text(), nullable=False),
        sa.Column(
            "bound_kb_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "allowed_tool_categories",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("allow_readonly_script_exec", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "quick_prompts",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("is_builtin", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_ai_agents_slug", "ai_agents", ["slug"], unique=True)
    op.create_index("ix_ai_agents_enabled", "ai_agents", ["enabled"], unique=False)

    # 5 & 6. Incremental columns on ai_chat_sessions & ai_chat_messages
    insp = sa.inspect(bind)
    sess_cols = {c["name"] for c in insp.get_columns("ai_chat_sessions")}
    if "agent_id" not in sess_cols:
        op.add_column(
            "ai_chat_sessions",
            sa.Column(
                "agent_id",
                sa.Uuid(as_uuid=True),
                sa.ForeignKey("ai_agents.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
        op.create_index("ix_ai_chat_sessions_agent_id", "ai_chat_sessions", ["agent_id"], unique=False)

    msg_cols = {c["name"] for c in insp.get_columns("ai_chat_messages")}
    if "kb_citations" not in msg_cols:
        op.add_column(
            "ai_chat_messages",
            sa.Column(
                "kb_citations",
                postgresql.JSONB(astext_type=sa.Text()),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
        )

    # 7. notification_channels
    op.create_table(
        "notification_channels",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("channel_type", sa.String(length=32), nullable=False, server_default="feishu"),
        sa.Column("connection_mode", sa.String(length=16), nullable=False, server_default="live"),
        sa.Column("webhook_url_ciphertext", sa.Text(), nullable=False),
        sa.Column("webhook_url_nonce", sa.String(length=64), nullable=False),
        sa.Column("webhook_url_masked", sa.String(length=256), nullable=False),
        sa.Column("sign_secret_ciphertext", sa.Text(), nullable=True),
        sa.Column("sign_secret_nonce", sa.String(length=64), nullable=True),
        sa.Column(
            "subscribed_events",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_notification_channels_name", "notification_channels", ["name"], unique=True)
    op.create_index("ix_notification_channels_enabled", "notification_channels", ["enabled"], unique=False)

    # 8. notification_logs
    op.create_table(
        "notification_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "channel_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("notification_channels.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("channel_name", sa.String(length=128), nullable=False),
        sa.Column("channel_type", sa.String(length=32), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="SUCCESS"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.String(length=1024), nullable=True),
        sa.Column(
            "payload_preview",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_notification_logs_channel_id", "notification_logs", ["channel_id"], unique=False)
    op.create_index("ix_notification_logs_event_type", "notification_logs", ["event_type"], unique=False)
    op.create_index("ix_notification_logs_status", "notification_logs", ["status"], unique=False)
    op.create_index("ix_notification_logs_created_at", "notification_logs", ["created_at"], unique=False)


def downgrade() -> None:
    op.drop_table("notification_logs")
    op.drop_table("notification_channels")
    op.drop_column("ai_chat_messages", "kb_citations")
    op.drop_index("ix_ai_chat_sessions_agent_id", table_name="ai_chat_sessions")
    op.drop_column("ai_chat_sessions", "agent_id")
    op.drop_table("ai_agents")
    op.drop_table("knowledge_chunks")
    op.drop_table("knowledge_documents")
    op.drop_table("knowledge_bases")
