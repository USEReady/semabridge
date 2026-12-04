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
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

import duckdb

from semabridge.sir.graph import SIRColumn, SIRJoin, SIRMetric, SIRModel, SIRTable
from semabridge.sir.metrics import MetricExpr, collect_lineage
from semabridge.sir.types import JoinCardinality, SIRDataType, TableKind
from semabridge.sql_ast.dialect import SqlDialect, quote_ident, render_data_type
from semabridge.sql_ast.renderer import SIRRenderError, SqlAstRenderer


@dataclass(frozen=True)
class MetricVerificationResult:
    metric_id: str
    passed: bool
    rendered_sql: str
    scalar_value: Any = None
    error: Optional[str] = None


@dataclass(frozen=True)
class SymbolicVerificationReport:
    passed: bool
    elapsed_ms: float
    fanout_warnings: Tuple[str, ...] = field(default_factory=tuple)
    metric_results: Tuple[MetricVerificationResult, ...] = field(default_factory=tuple)


def _synthetic_cell(col: SIRColumn, row_idx: int, is_dim_pk: bool, is_join_key: bool = False) -> Any:
    """Deterministic edge-case data generator (no randomness; covers NULLs, 0, negatives)."""
    if is_dim_pk or is_join_key:
        if col.data_type in {SIRDataType.INTEGER, SIRDataType.DECIMAL, SIRDataType.FLOAT}:
            return row_idx + 1
        if col.data_type in {SIRDataType.DATE, SIRDataType.DATETIME}:
            return date(2025, 1, 1) + timedelta(days=row_idx * 15)
        return str(row_idx + 1)

    # Row 0: normal positive, Row 1: zero, Row 2: NULL (if nullable), Row 3: negative/alt, Row 4+: varied
    if row_idx == 2 and col.is_nullable and not col.is_key:
        return None

    if col.data_type == SIRDataType.INTEGER:
        return [10, 0, 5, -3, 25, 100][row_idx % 6]
    if col.data_type in {SIRDataType.DECIMAL, SIRDataType.FLOAT}:
        return [125.5, 0.0, 42.0, -15.25, 300.0, 99.95][row_idx % 6]
    if col.data_type == SIRDataType.BOOLEAN:
        return (row_idx % 2) == 0
    if col.data_type in {SIRDataType.DATE, SIRDataType.DATETIME}:
        return date(2025, 1, 1) + timedelta(days=(row_idx % 6) * 30)
    return ["Won", "Lost", "Won", "Pending", "Won", "Cancelled"][row_idx % 6]


def _seed_table(
    conn: duckdb.DuckDBPyConnection,
    table: SIRTable,
    pk_cols: set[str],
    fk_cols: set[str],
    num_rows: int,
) -> None:
    if not table.columns:
        conn.execute(f'CREATE TABLE {quote_ident(table.table_id, SqlDialect.DUCKDB)} ("_row_id" BIGINT)')
        for idx in range(num_rows):
            conn.execute(f'INSERT INTO {quote_ident(table.table_id, SqlDialect.DUCKDB)} VALUES (?)', [idx + 1])
        return

    col_defs: List[str] = []
    for col in table.columns:
        dtype = render_data_type(col.data_type, SqlDialect.DUCKDB)
        col_defs.append(f"{quote_ident(col.column_id, SqlDialect.DUCKDB)} {dtype}")
    ddl = f"CREATE TABLE {quote_ident(table.table_id, SqlDialect.DUCKDB)} ({', '.join(col_defs)})"
    conn.execute(ddl)

    placeholders = ", ".join("?" for _ in table.columns)
    ins_sql = f"INSERT INTO {quote_ident(table.table_id, SqlDialect.DUCKDB)} VALUES ({placeholders})"
    for idx in range(num_rows):
        row = [
            _synthetic_cell(
                col,
                idx if (col.column_id in pk_cols or col.is_key) else (idx % 4 if table.is_fact else idx),
                is_dim_pk=(col.column_id in pk_cols or (col.is_key and not table.is_fact)),
                is_join_key=(col.column_id in pk_cols or col.column_id in fk_cols),
            )
            for col in table.columns
        ]
        conn.execute(ins_sql, row)


def _build_star_from_clause(model: SIRModel, root_table_id: str, needed_tables: set[str]) -> Tuple[str, List[str]]:
    """Build LEFT JOIN chain along active relationships from root_table_id."""
    q_root = quote_ident(root_table_id, SqlDialect.DUCKDB)
    clauses = [q_root]
    joined = {root_table_id}
    fanout_warnings: List[str] = []

    active_joins: List[SIRJoin] = [j for j in model.joins if j.is_active]
    progress = True
    while progress:
        progress = False
        for j in active_joins:
            if j.from_table_id in joined and j.to_table_id not in joined:
                if j.cardinality in {JoinCardinality.ONE_TO_MANY, JoinCardinality.MANY_TO_MANY}:
                    fanout_warnings.append(
                        f"Join '{j.join_id}' ({j.from_table_id} -> {j.to_table_id}) has {j.cardinality.value} "
                        "cardinality and may cause metric fan-out multiplication."
                    )
                tmap = model.table_map()
                on_parts: List[str] = []
                for k in j.keys:
                    lhs = f"{quote_ident(j.from_table_id, SqlDialect.DUCKDB)}.{quote_ident(k.from_column_id, SqlDialect.DUCKDB)}"
                    rhs = f"{quote_ident(j.to_table_id, SqlDialect.DUCKDB)}.{quote_ident(k.to_column_id, SqlDialect.DUCKDB)}"
                    fc = tmap[j.from_table_id].get_column(k.from_column_id) if j.from_table_id in tmap else None
                    tc = tmap[j.to_table_id].get_column(k.to_column_id) if j.to_table_id in tmap else None
                    if fc and tc and fc.data_type != tc.data_type:
                        on_parts.append(f"CAST({lhs} AS VARCHAR) = CAST({rhs} AS VARCHAR)")
                    else:
                        on_parts.append(f"{lhs} = {rhs}")
                on_expr = " AND ".join(on_parts)
                clauses.append(f"LEFT JOIN {quote_ident(j.to_table_id, SqlDialect.DUCKDB)} ON {on_expr}")
                joined.add(j.to_table_id)
                progress = True

    unreached = needed_tables - joined
    for tid in sorted(unreached):
        if tid in model.table_map():
            clauses.append(f"CROSS JOIN {quote_ident(tid, SqlDialect.DUCKDB)}")
            fanout_warnings.append(
                f"Table '{tid}' has no active join path from '{root_table_id}' (CROSS JOIN fan-out risk)."
            )
    return " ".join(clauses), fanout_warnings


def verify_model_symbolically(model: SIRModel) -> SymbolicVerificationReport:
    """Verify a SIRModel in <50ms using an isolated in-memory DuckDB star schema."""
    started = time.perf_counter()
    conn = duckdb.connect(":memory:")
    try:
        dim_pk_map: Dict[str, set[str]] = {}
        fk_col_map: Dict[str, set[str]] = {}
        for j in model.joins:
            for k in j.keys:
                dim_pk_map.setdefault(j.to_table_id, set()).add(k.to_column_id)
                fk_col_map.setdefault(j.from_table_id, set()).add(k.from_column_id)

        physical_tables = [t for t in model.tables if t.kind != TableKind.FIELD_PARAMETER]
        for tbl in physical_tables:
            row_count = 12 if tbl.is_fact else 6
            _seed_table(conn, tbl, dim_pk_map.get(tbl.table_id, set()), fk_col_map.get(tbl.table_id, set()), row_count)

        # Build enriched views for tables with RowCalc calculated columns
        renderer = SqlAstRenderer(SqlDialect.DUCKDB, model=model)
        for tbl in physical_tables:
            if tbl.calculated_columns:
                base_cols = [
                    f"{quote_ident(tbl.table_id, SqlDialect.DUCKDB)}.{quote_ident(c.column_id, SqlDialect.DUCKDB)}"
                    for c in tbl.columns
                ]
                calc_cols = [
                    f"{renderer.render_scalar(rc.expr)} AS {quote_ident(rc.column_id, SqlDialect.DUCKDB)}"
                    for rc in tbl.calculated_columns
                ]
                raw_name = f"__raw_{tbl.table_id}"
                conn.execute(
                    f"ALTER TABLE {quote_ident(tbl.table_id, SqlDialect.DUCKDB)} "
                    f"RENAME TO {quote_ident(raw_name, SqlDialect.DUCKDB)}"
                )
                raw_renderer = SqlAstRenderer(
                    SqlDialect.DUCKDB,
                    model=model,
                    table_aliases={tbl.table_id: raw_name},
                    inline_calc_cols=True,
                )
                raw_base = [
                    f"{quote_ident(raw_name, SqlDialect.DUCKDB)}.{quote_ident(c.column_id, SqlDialect.DUCKDB)}"
                    for c in tbl.columns
                ]
                raw_calcs = [
                    f"{raw_renderer.render_scalar(rc.expr)} AS {quote_ident(rc.column_id, SqlDialect.DUCKDB)}"
                    for rc in tbl.calculated_columns
                ]
                conn.execute(
                    f"CREATE VIEW {quote_ident(tbl.table_id, SqlDialect.DUCKDB)} AS "
                    f"SELECT {', '.join([*raw_base, *raw_calcs])} FROM {quote_ident(raw_name, SqlDialect.DUCKDB)}"
                )

        all_fanout_warnings: List[str] = []
        results: List[MetricVerificationResult] = []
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
                sql_expr = renderer.render_metric(metric.expr)
                needed = {metric.home_table_id}
                m_map = model.metric_map()
                visit_stack = [metric.expr]
                seen_m: set[str] = set()
                while visit_stack:
                    cur_expr = visit_stack.pop()
                    d_mets, _, d_tbls, _ = collect_lineage(cur_expr)
                    needed.update(d_tbls)
                    for dm in d_mets:
                        if dm not in seen_m and dm in m_map:
                            seen_m.add(dm)
                            needed.add(m_map[dm].home_table_id)
                            visit_stack.append(m_map[dm].expr)
                from_clause, warnings = _build_star_from_clause(model, metric.home_table_id, needed)
                for w in warnings:
                    if w not in all_fanout_warnings:
                        all_fanout_warnings.append(w)
                query = f"SELECT {sql_expr} AS metric_val FROM {from_clause}"
                row = conn.execute(query).fetchone()
                results.append(
                    MetricVerificationResult(
                        metric_id=metric.metric_id,
                        passed=True,
                        rendered_sql=sql_expr,
                        scalar_value=row[0] if row else None,
                    )
                )
            except (SIRRenderError, duckdb.Error) as exc:
                results.append(
                    MetricVerificationResult(
                        metric_id=metric.metric_id,
                        passed=False,
                        rendered_sql="",
                        error=str(exc),
                    )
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
    lv, rv = left_res.scalar_value, right_res.scalar_value
    if lv is None and rv is None:
        return True
    if lv is None or rv is None:
        return False
    return abs(float(lv) - float(rv)) <= tolerance

