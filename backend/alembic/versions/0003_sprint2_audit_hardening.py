"""Sprint 2 audit hardening: add last_edited_by & unified main+rollback sha256 backfill

Revision ID: 0003_sprint2_audit_hardening
Revises: 0002_sprint2_scripts_llm
Create Date: 2026-12-09 04:00:00+00:00
"""
import hashlib
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_sprint2_audit_hardening"
down_revision: Union[str, None] = "0002_sprint2_scripts_llm"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "script_versions",
        sa.Column(
            "last_edited_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    # Backfill last_edited_by and recompute unified SHA-256 covering content + rollback_content
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, content, rollback_content, created_by FROM script_versions")
    ).fetchall()
    for row in rows:
        payload = f"MAIN:\n{row.content}\n---ROLLBACK---\n{row.rollback_content or ''}"
        unified_sha = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        conn.execute(
            sa.text(
                "UPDATE script_versions "
                "SET content_sha256 = :sha, last_edited_by = COALESCE(last_edited_by, :editor) "
                "WHERE id = :vid"
            ),
            {"sha": unified_sha, "editor": row.created_by, "vid": row.id},
        )


def downgrade() -> None:
    op.drop_column("script_versions", "last_edited_by")
