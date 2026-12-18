"""Deterministic PostgreSQL star-schema micro-fixtures (temporary tables) shared by the Dry-Run checks.

Seeds every physical SIR table with edge-case rows (NULLs, zero, negatives, duplicate fact
keys, boundary dates), builds LEFT JOIN chains along active relationships, and materialises
RowCalc calculated columns as views so metrics can reference them.
"""

from __future__ import annotations

from datetime import date, time, timedelta
from typing import Any, Dict, List, Optional, Tuple

from semabridge.sir.graph import SIRColumn, SIRJoin, SIRModel, SIRTable
from semabridge.sir.types import JoinCardinality, SIRDataType, TableKind
from semabridge.sql_ast.dialect import SqlDialect, quote_ident, render_data_type
from semabridge.sql_ast.renderer import SIRRenderError, SqlAstRenderer
from semabridge.verifier.scratch_db import ScratchDb, VerifierSqlError, check_error_text

_D = SqlDialect.POSTGRES


def _q(name: str) -> str:
    return quote_ident(name, _D)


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
    if col.data_type == SIRDataType.TIME:
        return time(row_idx % 24, 30)
    if col.data_type == SIRDataType.BINARY:
        return bytes([row_idx % 256])
    return ["Won", "Lost", "Won", "Pending", "Won", "Cancelled"][row_idx % 6]


def _unique_columns(table: SIRTable) -> List[SIRColumn]:
    seen: set[str] = set()
    unique: List[SIRColumn] = []
    for col in table.columns:
        key = col.column_id.lower()
        if key not in seen:
            seen.add(key)
            unique.append(col)
    return unique


def _seed_table(
    conn: ScratchDb,
    table: SIRTable,
    pk_cols: set[str],
    fk_cols: set[str],
    num_rows: int,
) -> None:
    if not table.columns:
        conn.execute(f'CREATE TEMPORARY TABLE {_q(table.table_id)} ("_row_id" BIGINT)')
        conn.insert_rows(_q(table.table_id), [(idx + 1,) for idx in range(num_rows)])
        return

    unique_cols = _unique_columns(table)
    col_defs = [f"{_q(col.column_id)} {render_data_type(col.data_type, _D)}" for col in unique_cols]
    conn.execute(f"CREATE TEMPORARY TABLE {_q(table.table_id)} ({', '.join(col_defs)})")

    rows = []
    for idx in range(num_rows):
        row = [
            _synthetic_cell(
                col,
                idx if (col.column_id in pk_cols or col.is_key) else (idx % 4 if table.is_fact else idx),
                is_dim_pk=(col.column_id in pk_cols or (col.is_key and not table.is_fact)),
                is_join_key=(col.column_id in pk_cols or col.column_id in fk_cols),
            )
            for col in unique_cols
        ]
        rows.append(row)
    conn.insert_rows(_q(table.table_id), rows)


def physical_tables(model: SIRModel) -> List[SIRTable]:
    return [t for t in model.tables if t.kind != TableKind.FIELD_PARAMETER]


def seed_star_schema(conn: ScratchDb, model: SIRModel) -> None:
    """Create and populate one temporary table per physical SIR table."""
    dim_pk_map: Dict[str, set[str]] = {}
    fk_col_map: Dict[str, set[str]] = {}
    for j in model.joins:
        for k in j.keys:
            dim_pk_map.setdefault(j.to_table_id, set()).add(k.to_column_id)
            fk_col_map.setdefault(j.from_table_id, set()).add(k.from_column_id)
    for tbl in physical_tables(model):
        row_count = 12 if tbl.is_fact else 6
        _seed_table(conn, tbl, dim_pk_map.get(tbl.table_id, set()), fk_col_map.get(tbl.table_id, set()), row_count)


def build_star_from_clause(
    model: SIRModel,
    root_table_id: str,
    needed_tables: set[str],
    root_relation: Optional[str] = None,
) -> Tuple[str, List[str]]:
    """Build LEFT JOIN chain along active relationships from root_table_id.

    ``root_relation`` reads the root rows from another relation aliased as the root table id
    (used when the root table is being wrapped in a calculated-column view).
    """
    root_sql = _q(root_table_id) if root_relation is None else f"{_q(root_relation)} AS {_q(root_table_id)}"
    clauses = [root_sql]
    joined = {root_table_id}
    fanout_warnings: List[str] = []
    tmap = model.table_map()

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
                on_parts: List[str] = []
                for k in j.keys:
                    lhs = f"{_q(j.from_table_id)}.{_q(k.from_column_id)}"
                    rhs = f"{_q(j.to_table_id)}.{_q(k.to_column_id)}"
                    fc = tmap[j.from_table_id].get_column(k.from_column_id) if j.from_table_id in tmap else None
                    tc = tmap[j.to_table_id].get_column(k.to_column_id) if j.to_table_id in tmap else None
                    if fc and tc and fc.data_type != tc.data_type:
                        on_parts.append(f"CAST({lhs} AS VARCHAR) = CAST({rhs} AS VARCHAR)")
                    else:
                        on_parts.append(f"{lhs} = {rhs}")
                clauses.append(f"LEFT JOIN {_q(j.to_table_id)} ON {' AND '.join(on_parts)}")
                joined.add(j.to_table_id)
                progress = True

    for tid in sorted(needed_tables - joined):
        if tid in tmap:
            clauses.append(f"CROSS JOIN {_q(tid)}")
            fanout_warnings.append(
                f"Table '{tid}' has no active join path from '{root_table_id}' (CROSS JOIN fan-out risk)."
            )
    return " ".join(clauses), fanout_warnings


def materialize_calculated_columns(
    conn: ScratchDb,
    model: SIRModel,
) -> Dict[Tuple[str, str], str]:
    """Expose every RowCalc as a view column; returns {(table_id, column_id): error} for failures.

    Each calculated column is test-rendered and executed on its own over the seeded star. A
    failing column is left OUT of the view (never replaced by a NULL stand-in), so anything
    that depends on it fails verification instead of passing on fabricated NULL data.
    """
    renderer = SqlAstRenderer(_D, model=model, inline_calc_cols=True)
    failures: Dict[Tuple[str, str], str] = {}
    with_calcs = [t for t in physical_tables(model) if t.calculated_columns]
    for tbl in sorted(with_calcs, key=lambda t: t.is_fact):
        raw_name = f"__raw_{tbl.table_id}"
        conn.execute(f"ALTER TABLE {_q(tbl.table_id)} RENAME TO {_q(raw_name)}")
        from_clause, _ = build_star_from_clause(model, tbl.table_id, set(), root_relation=raw_name)
        calc_ids = {rc.column_id.lower() for rc in tbl.calculated_columns}
        select_list = [
            f"{_q(tbl.table_id)}.{_q(c.column_id)}" for c in _unique_columns(tbl) if c.column_id.lower() not in calc_ids
        ]
        if not tbl.columns:
            select_list.append(f'{_q(tbl.table_id)}."_row_id"')
        seen: set[str] = set()
        for rc in tbl.calculated_columns:
            if rc.column_id.lower() in seen:
                continue
            seen.add(rc.column_id.lower())
            try:
                expr_sql = renderer.render_scalar(rc.expr)
                conn.fetchall(f"SELECT {expr_sql} FROM {from_clause}")
            except (SIRRenderError, VerifierSqlError) as exc:
                failures[(tbl.table_id, rc.column_id)] = check_error_text(exc)
                continue
            select_list.append(f"{expr_sql} AS {_q(rc.column_id)}")
        conn.execute(f"CREATE TEMPORARY VIEW {_q(tbl.table_id)} AS SELECT {', '.join(select_list)} FROM {from_clause}")
    return failures
