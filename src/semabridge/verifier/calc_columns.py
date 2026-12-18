"""Fail-closed demotion of calculated columns that cannot be verified in SQL.

One untranslatable RowCalc must not block a whole sync, and it must never be replaced by a
NULL stand-in that lets dependent metrics "pass" on fabricated data. Instead the column is
removed visibly (DropLedger entry ``calc_column_unverifiable``) and every metric that reads it,
directly, via RELATED, or through other metrics, is demoted to an UnresolvedExpr.
"""

from __future__ import annotations

from typing import Dict, List, Tuple

from semabridge.sir.drop_ledger import DropEntry
from semabridge.sir.graph import SIRMetric, SIRModel, SIRTable
from semabridge.sir.metrics import UnresolvedExpr, collect_lineage
from semabridge.sir.scalar import ColumnRef
from semabridge.verifier.fixtures import materialize_calculated_columns, seed_star_schema
from semabridge.verifier.scratch_db import open_scratch_db

CALC_COLUMN_UNVERIFIABLE = "calc_column_unverifiable"
DEPENDS_ON_UNVERIFIABLE_CALC_COLUMN = "depends_on_unverifiable_calc_column"


def _find_failing_calculated_columns(model: SIRModel) -> Dict[Tuple[str, str], str]:
    if not any(t.calculated_columns for t in model.tables):
        return {}  # nothing to check: no database round trip
    with open_scratch_db() as conn:
        seed_star_schema(conn, model)
        return materialize_calculated_columns(conn, model)


def _strip_columns(table: SIRTable, failing_ids: set[str]) -> SIRTable:
    return table.model_copy(
        update={
            "calculated_columns": tuple(rc for rc in table.calculated_columns if rc.column_id not in failing_ids),
            "columns": tuple(c for c in table.columns if c.column_id not in failing_ids),
        }
    )


def _demote_metric(metric: SIRMetric, bad_cols: List[Tuple[str, str]], source_kind: str) -> SIRMetric:
    names = ", ".join(f"{t}.{c}" for t, c in bad_cols)
    return metric.model_copy(
        update={
            "expr": UnresolvedExpr(
                source_dialect=source_kind,
                raw_formula=metric.source_formula,
                reason_code=DEPENDS_ON_UNVERIFIABLE_CALC_COLUMN,
                reason_detail=f"Reads calculated column(s) that failed SQL verification: {names}",
                referenced_columns=tuple(ColumnRef(table_id=t, column_id=c) for t, c in bad_cols),
            )
        }
    )


def demote_failing_calculated_columns(model: SIRModel) -> Tuple[SIRModel, List[DropEntry]]:
    """Remove calculated columns that fail the SQL check and demote every dependent metric.

    Returns the cleaned model and one DropLedger entry per removed calculated column (metric
    demotions surface through ``DropLedger.from_model`` as UnresolvedExpr entries).
    """
    failures = _find_failing_calculated_columns(model)
    if not failures:
        return model, []

    tmap = model.table_map()
    entries: List[DropEntry] = []
    for (tid, cid), err in sorted(failures.items()):
        rc = next(r for r in tmap[tid].calculated_columns if r.column_id == cid)
        entries.append(
            DropEntry(
                object_type="calculated_column",
                object_id=f"{tid}.{cid}",
                source_name=f"{tmap[tid].source_name}[{cid}]",
                disposition="unresolved",
                reason_code=CALC_COLUMN_UNVERIFIABLE,
                reason_detail=f"Calculated column failed SQL verification and was not deployed: {err}",
                raw_formula=rc.source_formula or "",
            )
        )

    failing_by_table: Dict[str, set[str]] = {}
    for tid, cid in failures:
        failing_by_table.setdefault(tid, set()).add(cid)
    tables = tuple(
        _strip_columns(t, failing_by_table[t.table_id]) if t.table_id in failing_by_table else t for t in model.tables
    )

    metrics: List[SIRMetric] = []
    for m in model.metrics:
        _, cols, _, _ = collect_lineage(m.expr)
        bad = sorted(cols & failures.keys())
        metrics.append(_demote_metric(m, bad, model.source_kind) if bad and m.is_deployable else m)

    cleaned = model.model_copy(update={"tables": tables, "metrics": tuple(metrics)})
    return cleaned.with_propagated_deployability(), entries
