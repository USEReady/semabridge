"""Add ai_impact_runs table for AI Impact Check traceability.

Revision ID: sb0010_ai_impact_runs
Revises: sb0009_metric_comparison
Create Date: 2026-12-03
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "sb0010_ai_impact_runs"
down_revision = "sb0009_metric_comparison"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    insp = _inspector()
    if not insp.has_table("ai_impact_runs"):
        op.create_table(
            "ai_impact_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("project_id", sa.String(255), nullable=True),
            sa.Column("drift_event_id", sa.String(64), nullable=True),
            sa.Column("view_name", sa.String(512), nullable=True),
            sa.Column("object_name", sa.String(255), nullable=False),
            sa.Column("kind", sa.String(32), nullable=False, server_default="METRIC"),
            sa.Column("classification", sa.String(32), nullable=False, server_default="UNCLASSIFIED"),
            sa.Column("status", sa.String(32), nullable=False, server_default="completed"),
            sa.Column("question_source", sa.String(64), nullable=True),
            sa.Column("questions_tested", sa.Integer, nullable=False, server_default="0"),
            sa.Column("questions_compared", sa.Integer, nullable=False, server_default="0"),
            sa.Column("questions_changed", sa.Integer, nullable=False, server_default="0"),
            sa.Column("questions_unchanged", sa.Integer, nullable=False, server_default="0"),
            sa.Column("questions_not_comparable", sa.Integer, nullable=False, server_default="0"),
            sa.Column("overall_impact", sa.String(32), nullable=False, server_default="NOT_ASSESSED"),
            sa.Column("partial_failure_reason", sa.Text, nullable=True),
            sa.Column("results_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("ix_ai_impact_run_proj", "ai_impact_runs", ["project_id"])
        op.create_index("ix_ai_impact_run_event", "ai_impact_runs", ["drift_event_id"])


def downgrade() -> None:
    insp = _inspector()
    if insp.has_table("ai_impact_runs"):
        op.drop_index("ix_ai_impact_run_event", table_name="ai_impact_runs")
        op.drop_index("ix_ai_impact_run_proj", table_name="ai_impact_runs")
        op.drop_table("ai_impact_runs")
