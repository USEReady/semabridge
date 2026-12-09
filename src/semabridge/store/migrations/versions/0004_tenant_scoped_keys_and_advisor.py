"""Tenant-scoped primary keys for saved accounts / canonical metrics and the advisor assessment table.

``sb_saved_accounts.account_id`` and ``sb_canonical_metrics.metric_id`` were global primary keys,
so two tenants could not use the same id (system ids such as ``acc-env-*`` collided and the
conflict leaked the other tenant's row). Both become composite ``(tenant_id, <id>)`` keys.
Existing rows already carry a tenant id and the old keys were globally unique, so every
existing row stays valid under the new key.

Revision ID: 0004_tenant_scoped_keys_and_advisor
Revises: 0003_run_exclusivity_and_deploy_leases
Create Date: 2026-12-09

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_tenant_scoped_keys_and_advisor"
down_revision: Union[str, Sequence[str], None] = "0003_run_exclusivity_and_deploy_leases"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_REKEYED: tuple[tuple[str, str], ...] = (
    ("sb_saved_accounts", "account_id"),
    ("sb_canonical_metrics", "metric_id"),
)


def _columns(table: str) -> list[sa.Column]:
    """Frozen column set of both re-keyed tables (as created by 0001_baseline)."""
    if table == "sb_saved_accounts":
        return [
            sa.Column("account_id", sa.String(length=64), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("name", sa.String(length=160), nullable=False),
            sa.Column("plugin_id", sa.String(length=48), nullable=False),
            sa.Column("auth_mode", sa.String(length=48), nullable=False),
            sa.Column("config_json", sa.Text(), nullable=False),
            sa.Column("encrypted_secrets", sa.Text(), nullable=False),
            sa.Column("last_test_status", sa.String(length=24), nullable=False),
            sa.Column("last_test_message", sa.Text(), nullable=False),
            sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_by", sa.String(length=128), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Index("ix_sb_saved_accounts_plugin_id", "plugin_id"),
            sa.Index("ix_sb_saved_accounts_tenant_id", "tenant_id"),
        ]
    return [
        sa.Column("metric_id", sa.String(length=128), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=160), nullable=False),
        sa.Column("canonical_expr_hash", sa.String(length=64), nullable=False),
        sa.Column("source_project_id", sa.String(length=64), nullable=False),
        sa.Column("promoted_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Index("ix_sb_canonical_metrics_tenant_id", "tenant_id"),
    ]


def _replace_primary_key(table: str, columns: list[str]) -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # SQLite cannot alter a primary key in place: batch mode rebuilds the table from this
        # definition (already carrying the new key) and copies every row across.
        new_def = sa.Table(table, sa.MetaData(), *_columns(table), sa.PrimaryKeyConstraint(*columns))
        with op.batch_alter_table(table, recreate="always", copy_from=new_def):
            pass
        return
    old_name = sa.inspect(bind).get_pk_constraint(table).get("name") or f"{table}_pkey"
    op.drop_constraint(old_name, table, type_="primary")
    op.create_primary_key(f"pk_{table}", table, columns)


def upgrade() -> None:
    for table, id_col in _REKEYED:
        _replace_primary_key(table, ["tenant_id", id_col])
    if sa.inspect(op.get_bind()).has_table("sb_advisor_assessments"):
        return  # legacy ``create_all`` databases adopted at baseline may already have it
    op.create_table(
        "sb_advisor_assessments",
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("assessment_id", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "assessment_id"),
    )
    op.create_index("ix_advisor_tenant_created", "sb_advisor_assessments", ["tenant_id", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_advisor_tenant_created", table_name="sb_advisor_assessments")
    op.drop_table("sb_advisor_assessments")
    for table, id_col in reversed(_REKEYED):
        _replace_primary_key(table, [id_col])
