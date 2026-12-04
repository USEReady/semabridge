"""Add logical_model_overrides table for explicit cross-platform model identity.

Revision ID: sb0013_logical_model_overrides
Revises: sb0012_remaining_orm_tables
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "sb0013_logical_model_overrides"
down_revision = "sb0012_remaining_orm_tables"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def upgrade() -> None:
    insp = _inspector()
    if not insp.has_table("logical_model_overrides"):
        op.create_table(
            "logical_model_overrides",
            sa.Column("project_key", sa.String(255), primary_key=True),
            sa.Column("logical_model_id", sa.String(255), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )


def downgrade() -> None:
    insp = _inspector()
    if insp.has_table("logical_model_overrides"):
        op.drop_table("logical_model_overrides")
