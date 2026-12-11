"""Sprint 3 + 4 tables: workflow_templates, itsm_connectors, mock_itsm_tickets, job_executions, execution_host_tasks

Revision ID: 0004_sprint3_4_exec_dag_itsm
Revises: 0003_sprint2_audit_hardening
Create Date: 2026-12-09 05:00:00+00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_sprint3_4_exec_dag_itsm"
down_revision: Union[str, None] = "0003_sprint2_audit_hardening"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "workflow_templates",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.Column("version", sa.String(length=32), nullable=False, server_default="v1.0.0"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="DRAFT"),
        sa.Column(
            "dag_definition",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{\"nodes\": [], \"edges\": []}'::jsonb"),
        ),
        sa.Column("non_prod_evidence_run_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("created_by", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("published_by", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_workflow_templates_name", "workflow_templates", ["name"], unique=True)
    op.create_index("ix_workflow_templates_status", "workflow_templates", ["status"], unique=False)

    op.create_table(
        "itsm_connectors",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("connector_type", sa.String(length=32), nullable=False, server_default="mock_itsm"),
        sa.Column("base_url", sa.String(length=512), nullable=False, server_default="internal://mock-itsm"),
        sa.Column("auth_config_ciphertext", sa.Text(), nullable=True),
        sa.Column("auth_config_nonce", sa.String(length=64), nullable=True),
        sa.Column("webhook_secret_ciphertext", sa.Text(), nullable=True),
        sa.Column("webhook_secret_nonce", sa.String(length=64), nullable=True),
        sa.Column(
            "field_mapping",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_by", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_itsm_connectors_name", "itsm_connectors", ["name"], unique=True)

    op.create_table(
        "mock_itsm_tickets",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("ticket_no", sa.String(length=64), nullable=False),
        sa.Column("ticket_type", sa.String(length=32), nullable=False, server_default="CHANGE"),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False, server_default="SCHEDULED_FOR_IMPLEMENTATION"),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "related_ci_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "worklogs",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("created_by", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_mock_itsm_tickets_ticket_no", "mock_itsm_tickets", ["ticket_no"], unique=True)
    op.create_index("ix_mock_itsm_tickets_status", "mock_itsm_tickets", ["status"], unique=False)

    op.create_table(
        "job_executions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("exec_type", sa.String(length=32), nullable=False, server_default="script_single"),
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
        sa.Column("trigger_source", sa.String(length=32), nullable=False, server_default="manual"),
        sa.Column("target_env", sa.String(length=16), nullable=False, server_default="DEV"),
        sa.Column(
            "itsm_connector_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("itsm_connectors.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("itsm_ticket_id", sa.String(length=64), nullable=True),
        sa.Column("change_gate_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("callback_url", sa.String(length=512), nullable=True),
        sa.Column(
            "input_params",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("confirm_high_risk", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("timeout_sec", sa.Integer(), nullable=False, server_default="120"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column(
            "node_states",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("ai_failure_analysis", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("started_by", sa.Uuid(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_job_executions_exec_type", "job_executions", ["exec_type"], unique=False)
    op.create_index("ix_job_executions_script_version_id", "job_executions", ["script_version_id"], unique=False)
    op.create_index("ix_job_executions_workflow_template_id", "job_executions", ["workflow_template_id"], unique=False)
    op.create_index("ix_job_executions_target_env", "job_executions", ["target_env"], unique=False)
    op.create_index("ix_job_executions_itsm_ticket_id", "job_executions", ["itsm_ticket_id"], unique=False)
    op.create_index("ix_job_executions_status", "job_executions", ["status"], unique=False)
    op.create_index("ix_job_executions_created_at", "job_executions", ["created_at"], unique=False)

    op.create_table(
        "execution_host_tasks",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column(
            "execution_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("job_executions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("node_id", sa.String(length=64), nullable=False, server_default="main"),
        sa.Column(
            "host_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("hosts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("host_ci_id", sa.String(length=128), nullable=False),
        sa.Column("host_hostname", sa.String(length=128), nullable=False),
        sa.Column("host_env_tag", sa.String(length=16), nullable=False),
        sa.Column("rendered_script_sha256", sa.String(length=64), nullable=False),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("stdout_log", sa.Text(), nullable=False, server_default=""),
        sa.Column("stderr_log", sa.Text(), nullable=False, server_default=""),
        sa.Column("error_message", sa.String(length=1024), nullable=True),
        sa.Column(
            "outputs_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_execution_host_tasks_execution_id", "execution_host_tasks", ["execution_id"], unique=False)
    op.create_index("ix_execution_host_tasks_host_id", "execution_host_tasks", ["host_id"], unique=False)
    op.create_index("ix_execution_host_tasks_status", "execution_host_tasks", ["status"], unique=False)


def downgrade() -> None:
    op.drop_table("execution_host_tasks")
    op.drop_table("job_executions")
    op.drop_table("mock_itsm_tickets")
    op.drop_table("itsm_connectors")
    op.drop_table("workflow_templates")
