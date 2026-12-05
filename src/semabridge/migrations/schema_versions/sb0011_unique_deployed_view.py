"""Add partial unique index for active deployed snapshots per project/view.

Revision ID: sb0011_unique_deployed_view
Revises: sb0010_ai_impact_runs
Create Date: 2026-12-03
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "sb0011_unique_deployed_view"
down_revision = "sb0010_ai_impact_runs"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    insp = _inspector()
    if insp.has_table("snapshots"):
        existing_idx = {idx["name"] for idx in insp.get_indexes("snapshots")}
        if "ux_snapshots_active_deployed_view" not in existing_idx:
            op.create_index(
                "ux_snapshots_active_deployed_view",
                "snapshots",
                ["project_id", "target_database", "target_schema", "view_name"],
                unique=True,
                postgresql_where=sa.text("deployed_at IS NOT NULL AND deleted_at IS NULL"),
                sqlite_where=sa.text("deployed_at IS NOT NULL AND deleted_at IS NULL"),
            )


def downgrade() -> None:
    insp = _inspector()
    if insp.has_table("snapshots"):
        existing_idx = {idx["name"] for idx in insp.get_indexes("snapshots")}
        if "ux_snapshots_active_deployed_view" in existing_idx:
            op.drop_index("ux_snapshots_active_deployed_view", table_name="snapshots")
