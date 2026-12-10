"""BI-Truth case provenance: where each expected source value came from and who entered it.

``source_value_origin`` is ``live_source`` (read from the source BI) or ``editor`` (typed in by a
project editor); ``source_value_entered_by`` is that user, so evidence can flag self-certified
values (entered by the same user who deployed). Existing rows get empty strings (unknown).

Revision ID: 0005_truth_case_provenance
Revises: 0004_tenant_scoped_keys_and_advisor
Create Date: 2026-12-10

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005_truth_case_provenance"
down_revision: Union[str, Sequence[str], None] = "0004_tenant_scoped_keys_and_advisor"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS: tuple[sa.Column, ...] = (
    sa.Column("source_value_origin", sa.String(length=24), nullable=False, server_default=""),
    sa.Column("source_value_entered_by", sa.String(length=128), nullable=False, server_default=""),
)


def upgrade() -> None:
    # Legacy ``create_all`` databases adopted at baseline may already have the columns.
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("sb_truth_cases")}
    missing = [column for column in _COLUMNS if column.name not in existing]
    if not missing:
        return
    with op.batch_alter_table("sb_truth_cases") as batch:
        for column in missing:
            batch.add_column(column)


def downgrade() -> None:
    with op.batch_alter_table("sb_truth_cases") as batch:
        for column in reversed(_COLUMNS):
            batch.drop_column(column.name)
