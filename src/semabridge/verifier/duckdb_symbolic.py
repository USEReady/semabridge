"""Embedded DuckDB 50ms Symbolic Star-Schema Verifier.

Generates synthetic edge-case micro-fixtures (NULLs, zero denominators, negative
numbers, duplicate fact keys, boundary dates) inside an in-memory DuckDB instance
to verify before cloud deployment:
1. Active star/snowflake join graphs never introduce accidental row fan-out.
2. Every deployable SIRMetric compiles and executes cleanly across NULL/zero edge cases.
3. Optional Neuro-Symbolic AI candidate SIR expressions match reference expressions.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import duckdb

from semabridge.sir.graph import SIRMetric, SIRModel
from semabridge.sir.metrics import MetricExpr, TimeShift, collect_lineage
from semabridge.sql_ast.dialect import SqlDialect, quote_ident
from semabridge.sql_ast.renderer import SIRRenderError, SIRWindowRenderError, SqlAstRenderer
from semabridge.sql_ast.windows import NativeWindowSpec, native_window_spec
from semabridge.verifier.fixtures import build_star_from_clause, materialize_calculated_columns, seed_star_schema


@dataclass(frozen=True)
class MetricVerificationResult:
    metric_id: str
    passed: bool
    rendered_sql: str
    scalar_value: Any = None
    error: Optional[str] = None
    native_window: bool = False
    note: str = ""


@dataclass(frozen=True)
class SymbolicVerificationReport:
    passed: bool
    elapsed_ms: float
    fanout_warnings: Tuple[str, ...] = field(default_factory=tuple)
    metric_results: Tuple[MetricVerificationResult, ...] = field(default_factory=tuple)


def _needed_tables(model: SIRModel, metric: SIRMetric, expr: MetricExpr) -> set[str]:
    needed = {metric.home_table_id}
    m_map = model.metric_map()
    visit_stack = [expr]
    seen_m: set[str] = set()
    while visit_stack:
        d_mets, _, d_tbls, _ = collect_lineage(visit_stack.pop())
        needed.update(d_tbls)
        for dm in d_mets:
            if dm not in seen_m and dm in m_map:
                seen_m.add(dm)
                needed.add(m_map[dm].home_table_id)
                visit_stack.append(m_map[dm].expr)
    return needed


def _verify_native_window(
    conn: duckdb.DuckDBPyConnection,
    model: SIRModel,
    renderer: SqlAstRenderer,
    metric: SIRMetric,
    spec: NativeWindowSpec,
    fanout: List[str],
) -> MetricVerificationResult:
    """Verify a top-level metric that deploys as a native target measure (YTD/QTD/MTD, running sum, balance).

    Only the inner metric and the order (date) column are checked here; the window itself is
    evaluated by the target engine, so the base metric value is never reported as the window value.
    """
    order = spec.order_column
    tbl = model.table_map().get(order.table_id)
    col = tbl.get_column(order.column_id) if tbl is not None else None
    if tbl is None or col is None:
        raise SIRRenderError(f"Native window order column '{order.table_id}.{order.column_id}' does not exist.")
    inner_sql = renderer.render_metric(spec.inner)
    date_sql = f"{quote_ident(tbl.table_id, SqlDialect.DUCKDB)}.{quote_ident(col.column_id, SqlDialect.DUCKDB)}"
    from_clause, warnings = build_star_from_clause(model, metric.home_table_id, _needed_tables(model, metric, metric.expr))
    fanout.extend(w for w in warnings if w not in fanout)
    conn.execute(f"SELECT {inner_sql} AS inner_val, MAX({date_sql}) AS max_date FROM {from_clause}").fetchone()
    if spec.semiadditive is not None:
        window = f"semi-additive ({spec.semiadditive} date per group)"
    else:
        window = f"{spec.period.upper()}-to-date" if spec.period else "running total"
    return MetricVerificationResult(
        metric_id=metric.metric_id,
        passed=True,
        rendered_sql=inner_sql,
        native_window=True,
        note=(
            f"Native {window} window measure: inner metric and date column "
            f"'{tbl.source_name}[{col.source_name}]' verified; the window is evaluated by the target engine."
        ),
    )


def _verify_metric(
    conn: duckdb.DuckDBPyConnection,
    model: SIRModel,
    renderer: SqlAstRenderer,
    metric: SIRMetric,
    fanout: List[str],
) -> MetricVerificationResult:
    spec = native_window_spec(model, metric.expr)
    if spec is not None:
        return _verify_native_window(conn, model, renderer, metric, spec, fanout)
    if isinstance(metric.expr, TimeShift) and metric.expr.fiscal_year_end_month != 12:
        raise SIRRenderError(
            f"Fiscal-year TimeShift (end month {metric.expr.fiscal_year_end_month}) has no native window measure "
            "and cannot be rendered faithfully without a fiscal calendar."
        )
    try:
        sql_expr = renderer.render_metric(metric.expr)
    except SIRRenderError:
        m_map = model.metric_map()
        win_refs: Dict[str, str] = {}
        stack = [metric.expr]
        seen = set()
        while stack:
            deps, _, _, _ = collect_lineage(stack.pop())
            for mid in deps - seen:
                seen.add(mid)
                if mid in m_map:
                    ref_spec = native_window_spec(model, m_map[mid].expr)
                    if ref_spec is not None and ref_spec.semiadditive is not None:
                        win_refs[mid] = "1.0"
                    else:
                        stack.append(m_map[mid].expr)
        if not win_refs:
            # Target-native PARTITION BY EXCLUDING windows: verify inner aggregates & joins in DuckDB.
            excl_renderer = SqlAstRenderer(
                SqlDialect.DUCKDB,
                model=model,
                ignore_excluding_for_verifier=True,
            )
            sql_expr = excl_renderer.render_metric(metric.expr)
            from_clause, warnings = build_star_from_clause(model, metric.home_table_id, _needed_tables(model, metric, metric.expr))
            fanout.extend(w for w in warnings if w not in fanout)
            conn.execute(f"SELECT {sql_expr} AS metric_val FROM {from_clause}").fetchone()
            return MetricVerificationResult(
                metric_id=metric.metric_id,
                passed=True,
                rendered_sql=sql_expr,
                native_window=True,
                note="Uses target PARTITION BY EXCLUDING window; inner aggregate verified in DuckDB.",
            )
        comp_renderer = SqlAstRenderer(SqlDialect.DUCKDB, model=model, metric_refs=win_refs)
        sql_expr = comp_renderer.render_metric(metric.expr)
        from_clause, warnings = build_star_from_clause(model, metric.home_table_id, _needed_tables(model, metric, metric.expr))
        fanout.extend(w for w in warnings if w not in fanout)
        conn.execute(f"SELECT {sql_expr} AS metric_val FROM {from_clause}").fetchone()
        return MetricVerificationResult(
            metric_id=metric.metric_id,
            passed=True,
            rendered_sql=sql_expr,
            native_window=True,
            note=f"Composite over native window metric(s) {sorted(win_refs)}; evaluated by target engine.",
        )
    from_clause, warnings = build_star_from_clause(model, metric.home_table_id, _needed_tables(model, metric, metric.expr))
    fanout.extend(w for w in warnings if w not in fanout)
    row = conn.execute(f"SELECT {sql_expr} AS metric_val FROM {from_clause}").fetchone()
    return MetricVerificationResult(
        metric_id=metric.metric_id,
        passed=True,
        rendered_sql=sql_expr,
        scalar_value=row[0] if row else None,
    )


def verify_model_symbolically(model: SIRModel) -> SymbolicVerificationReport:
    """Verify a SIRModel in <50ms using an isolated in-memory DuckDB star schema."""
    started = time.perf_counter()
    conn = duckdb.connect(":memory:")
    try:
        seed_star_schema(conn, model)
        all_fanout_warnings: List[str] = []
        results: List[MetricVerificationResult] = []
        tmap = model.table_map()
        for (tid, cid), err in materialize_calculated_columns(conn, model).items():
            results.append(
                MetricVerificationResult(
                    metric_id=f"calc_col:{tid}.{cid}",
                    passed=False,
                    rendered_sql="",
                    error=f"Calculated column '{tmap[tid].source_name}.{cid}' failed SQL verification: {err}",
                )
            )

        renderer = SqlAstRenderer(SqlDialect.DUCKDB, model=model)
        ordered_metrics, cycles = model.topological_metrics()
        cycle_members = {m_id for cyc in cycles for m_id in cyc}
        for metric in ordered_metrics:
            if not metric.is_deployable:
                continue
            if metric.metric_id in cycle_members:
                results.append(
                    MetricVerificationResult(
                        metric_id=metric.metric_id,
                        passed=False,
                        rendered_sql="",
                        error=f"Metric '{metric.metric_id}' participates in a circular dependency.",
                    )
                )
                continue
            try:
                results.append(_verify_metric(conn, model, renderer, metric, all_fanout_warnings))
            except (SIRRenderError, duckdb.Error) as exc:
                results.append(
                    MetricVerificationResult(metric_id=metric.metric_id, passed=False, rendered_sql="", error=str(exc))
                )

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        overall_ok = all(r.passed for r in results) and not cycles
        return SymbolicVerificationReport(
            passed=overall_ok,
            elapsed_ms=elapsed_ms,
            fanout_warnings=tuple(all_fanout_warnings),
            metric_results=tuple(results),
        )
    finally:
        conn.close()


def check_metric_equivalence(
    model: SIRModel,
    left_expr: MetricExpr,
    right_expr: MetricExpr,
    home_table_id: str,
    tolerance: float = 1e-6,
) -> bool:
    """Verify two MetricExpr trees produce identical values across synthetic slices."""
    probe_model = SIRModel(
        model_id=f"{model.model_id}_equiv",
        name=model.name,
        tables=model.tables,
        joins=model.joins,
        metrics=(
            *model.metrics,
            SIRMetric(metric_id="__left_probe", source_name="left", home_table_id=home_table_id, expr=left_expr),
            SIRMetric(metric_id="__right_probe", source_name="right", home_table_id=home_table_id, expr=right_expr),
        ),
    )
    report = verify_model_symbolically(probe_model)
    by_id = {r.metric_id: r for r in report.metric_results}
    left_res, right_res = by_id.get("__left_probe"), by_id.get("__right_probe")
    if not left_res or not right_res or not left_res.passed or not right_res.passed:
        return False
    if left_res.native_window or right_res.native_window:
        return False
    lv, rv = left_res.scalar_value, right_res.scalar_value
    if lv is None and rv is None:
        return True
    if lv is None or rv is None:
        return False
    return abs(float(lv) - float(rv)) <= tolerance

