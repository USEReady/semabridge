"""Deduplicate sb_truth_cases and enforce unique (tenant_id, project_id, metric_id).

Revision ID: 0007_truth_case_unique_key
Revises: 0006_drift_findings
Create Date: 2026-12-10
"""

import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

logger = logging.getLogger(__name__)

revision: str = "0007_truth_case_unique_key"
down_revision: Union[str, Sequence[str], None] = "0006_drift_findings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("sb_truth_cases"):
        return
    # Remove older duplicates before adding the unique index
    rows = bind.execute(
        sa.text("SELECT case_id, tenant_id, project_id, metric_id, created_at FROM sb_truth_cases ORDER BY created_at DESC, case_id ASC")
    ).fetchall()
    seen = set()
    to_delete = []
    for r in rows:
        key = (r[1], r[2], r[3])
        if key in seen:
            to_delete.append(r[0])
        else:
            seen.add(key)
    if to_delete:
        logger.warning(
            "0007_truth_case_unique_key: deleting %d duplicate sb_truth_cases row(s) before enforcing uq_truth_case_metric",
            len(to_delete),
        )
    for cid in to_delete:
        bind.execute(sa.text("DELETE FROM sb_truth_cases WHERE case_id = :cid"), {"cid": cid})
    existing_uq = {uq["name"] for uq in insp.get_unique_constraints("sb_truth_cases")}
    if "uq_truth_case_metric" not in existing_uq:
        with op.batch_alter_table("sb_truth_cases") as batch_op:
            batch_op.create_unique_constraint("uq_truth_case_metric", ["tenant_id", "project_id", "metric_id"])


def downgrade() -> None:
    with op.batch_alter_table("sb_truth_cases") as batch_op:
        batch_op.drop_constraint("uq_truth_case_metric", type_="unique")
