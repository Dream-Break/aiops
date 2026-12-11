"""V2.0-A tables: host_metric_samples, terminal_sessions, file_transfer_jobs,
file_transfer_host_tasks, scheduled_jobs, inspection_reports.

Revision ID: 0007_v2a_metrics_terminal_transfer_schedule
Revises: 0006_m3_agent_copilot
Create Date: 2026-12-10 11:05:00+00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_v2a_metrics_terminal_transfer_schedule"
down_revision: Union[str, None] = "0006_m3_agent_copilot"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    # Expand alembic_version.version_num so 43-char revision ID fits cleanly on PostgreSQL
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128)")

    # 1. host_metric_samples
    op.create_table(
        "host_metric_samples",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "host_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("hosts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("cpu_pct", sa.Float(), nullable=False, server_default="0"),
        sa.Column("mem_pct", sa.Float(), nullable=False, server_default="0"),
        sa.Column("disk_pct", sa.Float(), nullable=False, server_default="0"),
        sa.Column("load_1m", sa.Float(), nullable=False, server_default="0"),
        sa.Column("net_rx_kb", sa.Float(), nullable=True),
        sa.Column("net_tx_kb", sa.Float(), nullable=True),
        sa.Column("sampled_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_host_metric_samples_host_id", "host_metric_samples", ["host_id"], unique=False)
    op.create_index("ix_host_metric_samples_sampled_at", "host_metric_samples", ["sampled_at"], unique=False)
    op.create_index(
        "ix_host_metric_samples_host_sampled",
        "host_metric_samples",
        ["host_id", "sampled_at"],
        unique=False,
    )

    # 2. terminal_sessions
    op.create_table(
        "terminal_sessions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "host_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("hosts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("host_hostname", sa.String(length=128), nullable=False),
        sa.Column("host_env_tag", sa.String(length=16), nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("client_ip", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="ACTIVE"),
        sa.Column("command_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "command_history",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("high_risk_hits", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_terminal_sessions_host_id", "terminal_sessions", ["host_id"], unique=False)
    op.create_index("ix_terminal_sessions_status", "terminal_sessions", ["status"], unique=False)
    op.create_index("ix_terminal_sessions_started_at", "terminal_sessions", ["started_at"], unique=False)

    # 3. file_transfer_jobs
    op.create_table(
        "file_transfer_jobs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("transfer_type", sa.String(length=16), nullable=False),
        sa.Column("filename", sa.String(length=256), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("file_sha256", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("remote_path", sa.String(length=1024), nullable=False),
        sa.Column("file_mode", sa.String(length=16), nullable=True),
        sa.Column("backup_if_exists", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("target_env", sa.String(length=16), nullable=False, server_default="DEV"),
        sa.Column(
            "itsm_connector_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("itsm_connectors.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("itsm_ticket_id", sa.String(length=64), nullable=True),
        sa.Column("change_gate_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_file_transfer_jobs_transfer_type", "file_transfer_jobs", ["transfer_type"], unique=False)
    op.create_index("ix_file_transfer_jobs_target_env", "file_transfer_jobs", ["target_env"], unique=False)
    op.create_index("ix_file_transfer_jobs_status", "file_transfer_jobs", ["status"], unique=False)
    op.create_index("ix_file_transfer_jobs_created_at", "file_transfer_jobs", ["created_at"], unique=False)

    # 4. file_transfer_host_tasks
    op.create_table(
        "file_transfer_host_tasks",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "job_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("file_transfer_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "host_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("hosts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("host_hostname", sa.String(length=128), nullable=False),
        sa.Column("host_env_tag", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("backup_path", sa.String(length=1024), nullable=True),
        sa.Column("remote_sha256", sa.String(length=64), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("error_message", sa.String(length=1024), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_file_transfer_host_tasks_job_id", "file_transfer_host_tasks", ["job_id"], unique=False)
    op.create_index("ix_file_transfer_host_tasks_host_id", "file_transfer_host_tasks", ["host_id"], unique=False)
    op.create_index("ix_file_transfer_host_tasks_status", "file_transfer_host_tasks", ["status"], unique=False)

    # 5. scheduled_jobs
    op.create_table(
        "scheduled_jobs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.Column("job_type", sa.String(length=32), nullable=False, server_default="script"),
        sa.Column(
            "script_version_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("script_versions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "workflow_template_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("workflow_templates.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "host_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "input_params",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("cron_expr", sa.String(length=64), nullable=False),
        sa.Column("is_inspection", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_execution_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_scheduled_jobs_name", "scheduled_jobs", ["name"], unique=True)
    op.create_index("ix_scheduled_jobs_enabled", "scheduled_jobs", ["enabled"], unique=False)
    op.create_index("ix_scheduled_jobs_next_run_at", "scheduled_jobs", ["next_run_at"], unique=False)

    # 6. inspection_reports
    op.create_table(
        "inspection_reports",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "scheduled_job_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("scheduled_jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "execution_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("job_executions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("target_env", sa.String(length=16), nullable=False, server_default="DEV"),
        sa.Column("total_hosts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("healthy_hosts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unhealthy_hosts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("health_score", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("summary_markdown", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "host_items",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_inspection_reports_scheduled_job_id", "inspection_reports", ["scheduled_job_id"], unique=False)
    op.create_index("ix_inspection_reports_created_at", "inspection_reports", ["created_at"], unique=False)


def downgrade() -> None:
    op.drop_table("inspection_reports")
    op.drop_table("scheduled_jobs")
    op.drop_table("file_transfer_host_tasks")
    op.drop_table("file_transfer_jobs")
    op.drop_table("terminal_sessions")
    op.drop_table("host_metric_samples")
