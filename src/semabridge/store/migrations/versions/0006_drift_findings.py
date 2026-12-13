"""Add sb_drift_findings table for per-object SIR drift lifecycle.

Revision ID: 0006_drift_findings
Revises: 0005_golden_datasets
Create Date: 2026-12-09
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_drift_findings"
down_revision: Union[str, Sequence[str], None] = "0005_golden_datasets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table("sb_drift_findings"):
        return
    op.create_table(
        "sb_drift_findings",
        sa.Column("finding_id", sa.String(length=64), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("direction", sa.String(length=24), nullable=False),
        sa.Column("object_kind", sa.String(length=16), nullable=False),
        sa.Column("object_id", sa.String(length=255), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("severity", sa.String(length=24), nullable=False),
        sa.Column("baseline_hash", sa.String(length=128), nullable=False),
        sa.Column("live_hash", sa.String(length=128), nullable=False),
        sa.Column("detail_json", sa.Text(), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("review_actor", sa.String(length=128), nullable=True),
        sa.Column("review_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "project_id", "direction", "object_kind", "object_id",
            name="ux_drift_finding_identity",
        ),
    )
    op.create_index("ix_sb_drift_findings_tenant_id", "sb_drift_findings", ["tenant_id"])
    op.create_index("ix_sb_drift_findings_project_id", "sb_drift_findings", ["project_id"])
    op.create_index("ix_sb_drift_findings_event_id", "sb_drift_findings", ["event_id"])
    op.create_index("ix_sb_drift_findings_state", "sb_drift_findings", ["state"])


def downgrade() -> None:
    op.drop_index("ix_sb_drift_findings_state", table_name="sb_drift_findings")
    op.drop_index("ix_sb_drift_findings_event_id", table_name="sb_drift_findings")
    op.drop_index("ix_sb_drift_findings_project_id", table_name="sb_drift_findings")
    op.drop_index("ix_sb_drift_findings_tenant_id", table_name="sb_drift_findings")
    op.drop_table("sb_drift_findings")
