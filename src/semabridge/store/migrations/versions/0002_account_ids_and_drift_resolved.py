"""Saved-account links on projects and drift-event resolution flag.

Replaces the former hand-written ``schema_upgrade.ensure_schema_columns`` ALTERs. Legacy
databases stamped at baseline may already carry these columns, so each add is guarded.

Revision ID: 0002_account_ids_and_drift_resolved
Revises: 0001_baseline
Create Date: 2026-12-09

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_account_ids_and_drift_resolved"
down_revision: Union[str, Sequence[str], None] = "0001_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS: tuple[tuple[str, sa.Column], ...] = (
    ("sb_projects", sa.Column("source_account_id", sa.String(length=64), nullable=False, server_default="")),
    ("sb_projects", sa.Column("target_account_id", sa.String(length=64), nullable=False, server_default="")),
    ("sb_drift_events", sa.Column("resolved", sa.Boolean(), nullable=False, server_default=sa.false())),
)


def _existing_columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    for table, column in _COLUMNS:
        if column.name in _existing_columns(table):
            continue
        with op.batch_alter_table(table) as batch:
            batch.add_column(column)


def downgrade() -> None:
    for table, column in reversed(_COLUMNS):
        with op.batch_alter_table(table) as batch:
            batch.drop_column(column.name)
