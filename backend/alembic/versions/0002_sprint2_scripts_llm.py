"""Sprint 2 tables: script_assets, script_versions, llm_providers

Revision ID: 0002_sprint2_scripts_llm
Revises: 0001_sprint1_initial
Create Date: 2026-12-09 03:00:00+00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_sprint2_scripts_llm"
down_revision: Union[str, None] = "0001_sprint1_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "script_assets",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.Column("category", sa.String(length=32), nullable=False, server_default="inspection"),
        sa.Column("language", sa.String(length=32), nullable=False, server_default="bash"),
        sa.Column("os_family", sa.String(length=32), nullable=False, server_default="linux"),
        sa.Column("access_mode", sa.String(length=32), nullable=False, server_default="read_only"),
        sa.Column("owner_id", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("latest_published_version_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_script_assets_name", "script_assets", ["name"], unique=True)
    op.create_index("ix_script_assets_category", "script_assets", ["category"], unique=False)

    op.create_table(
        "script_versions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "asset_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("script_assets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("rollback_content", sa.Text(), nullable=True),
        sa.Column(
            "params_schema",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{\"parameters\": []}'::jsonb"),
        ),
        sa.Column("source_type", sa.String(length=32), nullable=False, server_default="manual"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="DRAFT"),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("static_scan_result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("ai_audit_report", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("reviewer_id", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("review_comment", sa.String(length=1024), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("non_prod_evidence_run_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("published_by", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("asset_id", "version", name="uq_script_versions_asset_version"),
    )
    op.create_index("ix_script_versions_asset_id", "script_versions", ["asset_id"], unique=False)
    op.create_index("ix_script_versions_status", "script_versions", ["status"], unique=False)

    op.create_table(
        "llm_providers",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("base_url", sa.String(length=512), nullable=False),
        sa.Column("api_key_ciphertext", sa.Text(), nullable=True),
        sa.Column("api_key_nonce", sa.String(length=64), nullable=True),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_by", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_llm_providers_name", "llm_providers", ["name"], unique=True)


def downgrade() -> None:
    op.drop_table("llm_providers")
    op.drop_table("script_versions")
    op.drop_table("script_assets")
