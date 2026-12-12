"""Layer C — Aggregate Metric Expression Algebra (MetricExpr — 14 Operators).

Models analytical semantics across BI tools (Power BI/Fabric DAX, Tableau LODs,
Looker) and cloud warehouse semantic layers (Snowflake Semantic Views,
Databricks Unity Catalog Metric Views) without premature SQL string flattening.
"""

from __future__ import annotations

from typing import Annotated, Literal as PyLiteral, Optional, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field

from semabridge.sir.scalar import ColumnRef, ScalarExpr, iter_scalar_columns, iter_scalar_joins
from semabridge.sir.types import (
    AggOp,
    DivideByZeroPolicy,
    ExclusionCategory,
    MetricBinaryOperator,
    SemiAdditiveMode,
    StatOp,
    TimeWindowKind,
    WindowKind,
)


class _ImmutableMetric(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MeasureAgg(_ImmutableMetric):
    """1. Base aggregation over a scalar expression or table row count."""

    kind: PyLiteral["measure_agg"] = "measure_agg"
    op: AggOp
    table_id: str = Field(..., min_length=1)
    expr: Optional[ScalarExpr] = None


class StatAgg(_ImmutableMetric):
    """2. Statistical / quantile aggregation (MEDIAN, PERCENTILE, STDDEV)."""

    kind: PyLiteral["stat_agg"] = "stat_agg"
    op: StatOp
    table_id: str = Field(..., min_length=1)
    expr: ScalarExpr
    quantile: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class MetricRef(_ImmutableMetric):
    """3. Reference to another named metric (enables DAG reuse & MEASURE())."""

    kind: PyLiteral["metric_ref"] = "metric_ref"
    metric_id: str = Field(..., min_length=1)


class MetricConst(_ImmutableMetric):
    """Scalar numeric constant (or NULL/BLANK when value is None) in metric math."""

    kind: PyLiteral["metric_const"] = "metric_const"
    value: Optional[float] = None


class MetricOp(_ImmutableMetric):
    """4a. Post-aggregation binary math / comparison across metrics."""

    kind: PyLiteral["metric_op"] = "metric_op"
    op: MetricBinaryOperator
    left: "MetricExpr"
    right: "MetricExpr"
    blank_as_zero: bool = False


class MetricWhenBranch(_ImmutableMetric):
    condition: "MetricExpr"
    result: "MetricExpr"


class MetricCase(_ImmutableMetric):
    """4b. Post-aggregation conditional branching (IF / SWITCH over metrics)."""

    kind: PyLiteral["metric_case"] = "metric_case"
    branches: Tuple[MetricWhenBranch, ...] = Field(..., min_length=1)
    else_expr: "MetricExpr"


class Ratio(_ImmutableMetric):
    """5. Safe post-aggregation division with explicit divide-by-zero policy."""

    kind: PyLiteral["ratio"] = "ratio"
    numerator: "MetricExpr"
    denominator: "MetricExpr"
    on_zero: DivideByZeroPolicy = DivideByZeroPolicy.NULL
    alternate: Optional["MetricExpr"] = None


class LetVar(_ImmutableMetric):
    name: str = Field(..., min_length=1)
    expr: "MetricExpr"


class LetBinding(_ImmutableMetric):
    """6. Shared subexpression binding (DAX VAR ... RETURN ...)."""

    kind: PyLiteral["let_binding"] = "let_binding"
    bindings: Tuple[LetVar, ...] = Field(..., min_length=1)
    body: "MetricExpr"


class LocalVarRef(_ImmutableMetric):
    """Reference to a LetVar bound by an enclosing LetBinding."""

    kind: PyLiteral["local_var_ref"] = "local_var_ref"
    name: str = Field(..., min_length=1)


class ContextModifier(_ImmutableMetric):
    """7. Filter-context override (DAX CALCULATE/ALL/ALLEXCEPT, Tableau INCLUDE/EXCLUDE)."""

    kind: PyLiteral["context_modifier"] = "context_modifier"
    metric: "MetricExpr"
    add_filters: Tuple[ScalarExpr, ...] = Field(default_factory=tuple)
    clear_columns: Tuple[ColumnRef, ...] = Field(default_factory=tuple)
    clear_tables: Tuple[str, ...] = Field(default_factory=tuple)
    keep_columns: Tuple[ColumnRef, ...] = Field(default_factory=tuple)


class RelationshipScope(_ImmutableMetric):
    """8. Activates an inactive / role-playing join for a metric subtree (USERELATIONSHIP)."""

    kind: PyLiteral["relationship_scope"] = "relationship_scope"
    metric: "MetricExpr"
    join_id: str = Field(..., min_length=1)


class GrainLockedAgg(_ImmutableMetric):
    """9. Evaluates inner metric at a locked dimensional grain, then re-aggregates (FIXED LOD / VALUES iterator)."""

    kind: PyLiteral["grain_locked_agg"] = "grain_locked_agg"
    inner_metric: "MetricExpr"
    grain_dimensions: Tuple[ColumnRef, ...] = Field(..., min_length=1)
    outer_agg: AggOp = AggOp.SUM


class TimeShift(_ImmutableMetric):
    """10. Calendar-aware period accumulation or shift (YTD, QTD, MTD, YoY, Rolling)."""

    kind: PyLiteral["time_shift"] = "time_shift"
    metric: "MetricExpr"
    window: TimeWindowKind
    date_column: ColumnRef
    offset: int = -1
    fiscal_year_end_month: int = Field(default=12, ge=1, le=12)


class WindowMetric(_ImmutableMetric):
    """11. Analytic window / ranking metric (RANKX, running sum, moving avg, UC window:)."""

    kind: PyLiteral["window_metric"] = "window_metric"
    metric: "MetricExpr"
    window_kind: WindowKind
    partition_by: Tuple[ColumnRef, ...] = Field(default_factory=tuple)
    order_by: Tuple[ColumnRef, ...] = Field(default_factory=tuple)
    descending: bool = True
    frame_back: Optional[int] = None


class SemiAdditive(_ImmutableMetric):
    """12. Snapshot balance non-additive across time (LASTNONBLANK, CLOSINGBALANCEMONTH)."""

    kind: PyLiteral["semi_additive"] = "semi_additive"
    metric: "MetricExpr"
    time_column: ColumnRef
    mode: SemiAdditiveMode = SemiAdditiveMode.LAST_NON_BLANK


class ExcludedByDesign(_ImmutableMetric):
    """13. UI-only helper (dynamic title, color hex, scope guard) intentionally excluded from SQL."""

    kind: PyLiteral["excluded_by_design"] = "excluded_by_design"
    category: ExclusionCategory
    reason: str
    raw_formula: str = ""
    referenced_metrics: Tuple[str, ...] = Field(default_factory=tuple)


class UnresolvedExpr(_ImmutableMetric):
    """14. Translation boundary routed to Neuro-Symbolic Lifter or DropLedger."""

    kind: PyLiteral["unresolved_expr"] = "unresolved_expr"
    source_dialect: str
    raw_formula: str
    reason_code: str
    reason_detail: str = ""
    referenced_metrics: Tuple[str, ...] = Field(default_factory=tuple)
    referenced_columns: Tuple[ColumnRef, ...] = Field(default_factory=tuple)
    referenced_tables: Tuple[str, ...] = Field(default_factory=tuple)


MetricExpr = Annotated[
    Union[
        MeasureAgg,
        StatAgg,
        MetricRef,
        MetricConst,
        MetricOp,
        MetricCase,
        Ratio,
        LetBinding,
        LocalVarRef,
        ContextModifier,
        RelationshipScope,
        GrainLockedAgg,
        TimeShift,
        WindowMetric,
        SemiAdditive,
        ExcludedByDesign,
        UnresolvedExpr,
    ],
    Field(discriminator="kind"),
]

for _cls in (
    MetricOp,
    MetricWhenBranch,
    MetricCase,
    Ratio,
    LetVar,
    LetBinding,
    ContextModifier,
    RelationshipScope,
    GrainLockedAgg,
    TimeShift,
    WindowMetric,
    SemiAdditive,
):
    _cls.model_rebuild()


def collect_lineage(
    expr: MetricExpr,
) -> tuple[set[str], set[tuple[str, str]], set[str], set[str]]:
    """Exact AST lineage walk returning (metric_ids, (table, col) pairs, tables, join_ids)."""
    metrics: set[str] = set()
    cols: set[tuple[str, str]] = set()
    tables: set[str] = set()
    joins: set[str] = set()

    stack: list[MetricExpr] = [expr]
    while stack:
        n = stack.pop()
        if isinstance(n, (MeasureAgg, StatAgg)):
            tables.add(n.table_id)
            if n.expr is not None:
                sc = iter_scalar_columns(n.expr)
                cols.update(sc)
                tables.update(t for t, _ in sc)
                joins.update(iter_scalar_joins(n.expr))
        elif isinstance(n, MetricRef):
            metrics.add(n.metric_id)
        elif isinstance(n, MetricOp):
            stack.extend([n.left, n.right])
        elif isinstance(n, MetricCase):
            for br in n.branches:
                stack.extend([br.condition, br.result])
            stack.append(n.else_expr)
        elif isinstance(n, Ratio):
            stack.extend([n.numerator, n.denominator])
            if n.alternate is not None:
                stack.append(n.alternate)
        elif isinstance(n, LetBinding):
            stack.extend(b.expr for b in n.bindings)
            stack.append(n.body)
        elif isinstance(n, ContextModifier):
            stack.append(n.metric)
            for f in n.add_filters:
                sc = iter_scalar_columns(f)
                cols.update(sc)
                tables.update(t for t, _ in sc)
                joins.update(iter_scalar_joins(f))
            for cr in (*n.clear_columns, *n.keep_columns):
                cols.add((cr.table_id, cr.column_id))
                tables.add(cr.table_id)
            tables.update(n.clear_tables)
        elif isinstance(n, RelationshipScope):
            joins.add(n.join_id)
            stack.append(n.metric)
        elif isinstance(n, GrainLockedAgg):
            stack.append(n.inner_metric)
            for cr in n.grain_dimensions:
                cols.add((cr.table_id, cr.column_id))
                tables.add(cr.table_id)
        elif isinstance(n, TimeShift):
            stack.append(n.metric)
            cols.add((n.date_column.table_id, n.date_column.column_id))
            tables.add(n.date_column.table_id)
        elif isinstance(n, WindowMetric):
            stack.append(n.metric)
            for cr in (*n.partition_by, *n.order_by):
                cols.add((cr.table_id, cr.column_id))
                tables.add(cr.table_id)
        elif isinstance(n, SemiAdditive):
            stack.append(n.metric)
            cols.add((n.time_column.table_id, n.time_column.column_id))
            tables.add(n.time_column.table_id)
        elif isinstance(n, ExcludedByDesign):
            metrics.update(n.referenced_metrics)
        elif isinstance(n, UnresolvedExpr):
            metrics.update(n.referenced_metrics)
            for cr in n.referenced_columns:
                cols.add((cr.table_id, cr.column_id))
                tables.add(cr.table_id)
    return metrics, cols, tables, joins

