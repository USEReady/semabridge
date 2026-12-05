"""Add canonical_platform_deployments table for per-platform canonical project resolution.

Revision ID: sb0014_canonical_deployments
Revises: sb0013_logical_model_overrides
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "sb0014_canonical_deployments"
down_revision = "sb0013_logical_model_overrides"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    insp = _inspector()
    if not insp.has_table("canonical_platform_deployments"):
        op.create_table(
            "canonical_platform_deployments",
            sa.Column("logical_model_id", sa.String(255), primary_key=True),
            sa.Column("platform", sa.String(64), primary_key=True),
            sa.Column("canonical_project_id", sa.String(255), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )


def downgrade() -> None:
    insp = _inspector()
    if insp.has_table("canonical_platform_deployments"):
        op.drop_table("canonical_platform_deployments")
