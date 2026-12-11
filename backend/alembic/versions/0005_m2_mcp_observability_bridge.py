"""M2 tables: mcp_connectors, unified_alerts, asset_sync_pipelines, asset_sync_runs

Revision ID: 0005_m2_mcp_observability_bridge
Revises: 0004_sprint3_4_exec_dag_itsm
Create Date: 2026-12-09 14:00:00+00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_m2_mcp_observability_bridge"
down_revision: Union[str, None] = "0004_sprint3_4_exec_dag_itsm"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "mcp_connectors",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("connector_type", sa.String(length=32), nullable=False),
        sa.Column("connection_mode", sa.String(length=16), nullable=False, server_default="live"),
        sa.Column("base_url", sa.String(length=512), nullable=False),
        sa.Column("external_ui_url", sa.String(length=512), nullable=True),
        sa.Column("auth_config_ciphertext", sa.Text(), nullable=True),
        sa.Column("auth_config_nonce", sa.String(length=64), nullable=True),
        sa.Column("webhook_secret_ciphertext", sa.Text(), nullable=True),
        sa.Column("webhook_secret_nonce", sa.String(length=64), nullable=True),
        sa.Column(
            "extra_config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_health_status", sa.String(length=16), nullable=False, server_default="unknown"),
        sa.Column("last_health_message", sa.String(length=512), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_mcp_connectors_name", "mcp_connectors", ["name"], unique=True)
    op.create_index("ix_mcp_connectors_category", "mcp_connectors", ["category"], unique=False)
    op.create_index("ix_mcp_connectors_connector_type", "mcp_connectors", ["connector_type"], unique=False)

    op.create_table(
        "unified_alerts",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "connector_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("mcp_connectors.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source_type", sa.String(length=32), nullable=False, server_default="webhook"),
        sa.Column("external_alert_id", sa.String(length=128), nullable=True),
        sa.Column("fingerprint", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False, server_default="WARNING"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="FIRING"),
        sa.Column("host_ci_id", sa.String(length=128), nullable=True),
        sa.Column("hostname", sa.String(length=128), nullable=True),
        sa.Column("env_tag", sa.String(length=16), nullable=True),
        sa.Column(
            "metric_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "raw_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("linked_execution_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("linked_ticket_id", sa.String(length=128), nullable=True),
        sa.Column("fired_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acked_by", sa.String(length=128), nullable=True),
        sa.Column("acked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_unified_alerts_connector_id", "unified_alerts", ["connector_id"], unique=False)
    op.create_index("ix_unified_alerts_source_type", "unified_alerts", ["source_type"], unique=False)
    op.create_index("ix_unified_alerts_fingerprint", "unified_alerts", ["fingerprint"], unique=False)
    op.create_index("ix_unified_alerts_severity", "unified_alerts", ["severity"], unique=False)
    op.create_index("ix_unified_alerts_status", "unified_alerts", ["status"], unique=False)
    op.create_index("ix_unified_alerts_host_ci_id", "unified_alerts", ["host_ci_id"], unique=False)
    op.create_index("ix_unified_alerts_env_tag", "unified_alerts", ["env_tag"], unique=False)
    op.create_index("ix_unified_alerts_fired_at", "unified_alerts", ["fired_at"], unique=False)

    op.create_table(
        "asset_sync_pipelines",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.Column(
            "source_connector_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("mcp_connectors.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("target_type", sa.String(length=32), nullable=False, server_default="local_hosts"),
        sa.Column(
            "target_connector_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("mcp_connectors.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "field_mapping",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "env_tag_rules",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "conflict_policy",
            sa.String(length=32),
            nullable=False,
            server_default="protect_prd_downgrade",
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_asset_sync_pipelines_name", "asset_sync_pipelines", ["name"], unique=True)
    op.create_index(
        "ix_asset_sync_pipelines_source_connector_id",
        "asset_sync_pipelines",
        ["source_connector_id"],
        unique=False,
    )

    op.create_table(
        "asset_sync_runs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "pipeline_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("asset_sync_pipelines.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("mode", sa.String(length=32), nullable=False, server_default="dry_run"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="RUNNING"),
        sa.Column("total_fetched", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("conflict_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "diff_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("triggered_by", sa.String(length=128), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_asset_sync_runs_pipeline_id", "asset_sync_runs", ["pipeline_id"], unique=False)
    op.create_index("ix_asset_sync_runs_status", "asset_sync_runs", ["status"], unique=False)
    op.create_index("ix_asset_sync_runs_started_at", "asset_sync_runs", ["started_at"], unique=False)


def downgrade() -> None:
    op.drop_table("asset_sync_runs")
    op.drop_table("asset_sync_pipelines")
    op.drop_table("unified_alerts")
    op.drop_table("mcp_connectors")
