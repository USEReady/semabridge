"""Tests for generic blocker-set inversion and solo-recovery ranking."""

from __future__ import annotations

from semabridge.engine.post_deploy import _apply_relationship_semantics
from semabridge.engine.relationship_semantics import POWER_QUERY_TRANSFORM
from semabridge.sir import (
    ColumnRef,
    MeasureAgg,
    MetricOp,
    MetricRef,
    SIRColumn,
    SIRExtractionIssue,
    SIRMetric,
    SIRModel,
    SIRTable,
    UnresolvedExpr,
)
from semabridge.sir.blocker_ranking import rank_blockers
from semabridge.sir.graph import SIRJoin, SIRJoinKey
from semabridge.sir.types import AggOp, CrossFilterDirection, JoinCardinality, MetricBinaryOperator, SIRDataType


def _col(tid: str, cid: str) -> SIRColumn:
    return SIRColumn(column_id=cid, source_name=cid, data_type=SIRDataType.INTEGER)


def _tbl(tid: str) -> SIRTable:
    return SIRTable(
        table_id=tid,
        source_name=tid,
        columns=(_col(tid, "id"), _col(tid, "val")),
    )


def _sum(tid: str) -> MeasureAgg:
    return MeasureAgg(op=AggOp.SUM, table_id=tid, expr=ColumnRef(table_id=tid, column_id="val"))


def _rel(rid: str, fk_tbl: str, pk_tbl: str) -> SIRJoin:
    return SIRJoin(
        join_id=rid,
        from_table_id=fk_tbl,
        to_table_id=pk_tbl,
        keys=(SIRJoinKey(from_column_id="id", to_column_id="id"),),
        cardinality=JoinCardinality.MANY_TO_ONE,
        cross_filter=CrossFilterDirection.SINGLE,
    )


def test_worked_example_ranks_tables_by_solo_recovery() -> None:
    """Blocker sets {m1:T1, m2:T1, m3:T1, m4:{T1,T2}, m5:T2, m6:{T2,T3}, m7:T3}."""
    model = SIRModel(
        model_id="mdl_generic",
        name="Generic Model",
        source_kind="powerbi",
        tables=(_tbl("T1"), _tbl("T2"), _tbl("T3")),
        joins=(_rel("r12", "T1", "T2"), _rel("r23", "T2", "T3")),
        metrics=(
            SIRMetric(metric_id="m1", source_name="m1", home_table_id="T1", expr=_sum("T1")),
            SIRMetric(metric_id="m2", source_name="m2", home_table_id="T1", expr=_sum("T1")),
            SIRMetric(metric_id="m3", source_name="m3", home_table_id="T1", expr=_sum("T1")),
            SIRMetric(
                metric_id="m4",
                source_name="m4",
                home_table_id="T1",
                expr=MetricOp(op=MetricBinaryOperator.ADD, left=_sum("T1"), right=_sum("T2")),
            ),
            SIRMetric(metric_id="m5", source_name="m5", home_table_id="T2", expr=_sum("T2")),
            SIRMetric(
                metric_id="m6",
                source_name="m6",
                home_table_id="T2",
                expr=MetricOp(op=MetricBinaryOperator.ADD, left=_sum("T2"), right=_sum("T3")),
            ),
            SIRMetric(metric_id="m7", source_name="m7", home_table_id="T3", expr=_sum("T3")),
        ),
        extraction_issues=(
            SIRExtractionIssue(object_type="table", object_id="T1", source_name="T1", disposition="unresolved", reason_code=POWER_QUERY_TRANSFORM, reason_detail="step"),
            SIRExtractionIssue(object_type="table", object_id="T2", source_name="T2", disposition="unresolved", reason_code=POWER_QUERY_TRANSFORM, reason_detail="step"),
            SIRExtractionIssue(object_type="table", object_id="T3", source_name="T3", disposition="unresolved", reason_code=POWER_QUERY_TRANSFORM, reason_detail="step"),
        ),
    )

    demoted = _apply_relationship_semantics(model, {})
    ranked = rank_blockers(demoted, "table")

    assert [(r["object_id"], r["blocks"], r["recovers_alone"]) for r in ranked] == [
        ("T1", 4, 3),
        ("T2", 3, 1),
        ("T3", 2, 1),
    ]
    # Existing detail string still leads with a single table name while UnresolvedExpr carries all blockers
    m4_expr = next(m.expr for m in demoted.metrics if m.metric_id == "m4")
    assert isinstance(m4_expr, UnresolvedExpr)
    assert set(m4_expr.referenced_tables) == {"T1", "T2"}
    assert m4_expr.reason_detail.startswith("Reads table 'T1' through its source query:")


def test_generic_ranking_for_metric_and_column_attribution() -> None:
    """Same ranking function handles metric-level and column-level blockers without reason-code branching."""
    model = SIRModel(
        model_id="mdl_generic_2",
        name="Generic Model 2",
        source_kind="powerbi",
        tables=(_tbl("T1"),),
        metrics=(
            SIRMetric(
                metric_id="base_a",
                source_name="base_a",
                home_table_id="T1",
                expr=UnresolvedExpr(
                    source_dialect="powerbi",
                    raw_formula="...",
                    reason_code="unknown_column",
                    referenced_columns=(ColumnRef(table_id="T1", column_id="c1"),),
                ),
            ),
            SIRMetric(
                metric_id="base_b",
                source_name="base_b",
                home_table_id="T1",
                expr=UnresolvedExpr(
                    source_dialect="powerbi",
                    raw_formula="...",
                    reason_code="depends_on_unverifiable_calc_column",
                    referenced_columns=(
                        ColumnRef(table_id="T1", column_id="c1"),
                        ColumnRef(table_id="T1", column_id="c2"),
                    ),
                ),
            ),
            SIRMetric(
                metric_id="dep_one",
                source_name="dep_one",
                home_table_id="T1",
                expr=MetricRef(metric_id="base_a"),
            ),
            SIRMetric(
                metric_id="dep_both",
                source_name="dep_both",
                home_table_id="T1",
                expr=MetricOp(
                    op=MetricBinaryOperator.ADD,
                    left=MetricRef(metric_id="base_a"),
                    right=MetricRef(metric_id="base_b"),
                ),
            ),
        ),
    ).with_propagated_deployability()

    col_rank = rank_blockers(model, "column")
    assert [(r["object_id"], r["blocks"], r["recovers_alone"]) for r in col_rank] == [
        ("T1.c1", 2, 1),
        ("T1.c2", 1, 0),
    ]

    metric_rank = rank_blockers(model, "metric")
    assert [(r["object_id"], r["blocks"], r["recovers_alone"]) for r in metric_rank] == [
        ("base_a", 2, 1),
        ("base_b", 1, 0),
    ]
