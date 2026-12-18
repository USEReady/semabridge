"""SQL Dialect Rules & Safe Identifier/Type Rendering."""

from __future__ import annotations

from enum import Enum
from typing import Sequence

from semabridge.sir.types import SIRDataType


class SqlDialect(str, Enum):
    SNOWFLAKE = "snowflake"
    DATABRICKS = "databricks"
    POSTGRES = "postgres"  # the Dry-Run checker's scratch database (semabridge.verifier)


def float_sql_type(dialect: SqlDialect) -> str:
    """Double-precision float type name (PostgreSQL has no bare DOUBLE)."""
    return "DOUBLE PRECISION" if dialect == SqlDialect.POSTGRES else "DOUBLE"


def quote_ident(name: str, dialect: SqlDialect) -> str:
    clean = str(name).strip()
    if dialect == SqlDialect.DATABRICKS:
        escaped = clean.replace("`", "``")
        return f"`{escaped}`"
    escaped = clean.replace('"', '""')
    return f'"{escaped}"'


def qualify_table(
    database: str | None,
    schema: str | None,
    table: str,
    dialect: SqlDialect,
) -> str:
    parts = [p for p in (database, schema, table) if p]
    return ".".join(quote_ident(p, dialect) for p in parts)


def render_data_type(dtype: SIRDataType, dialect: SqlDialect) -> str:
    if dialect == SqlDialect.DATABRICKS:
        mapping = {
            SIRDataType.STRING: "STRING",
            SIRDataType.INTEGER: "BIGINT",
            SIRDataType.DECIMAL: "DECIMAL(38, 6)",
            SIRDataType.FLOAT: "DOUBLE",
            SIRDataType.BOOLEAN: "BOOLEAN",
            SIRDataType.DATE: "DATE",
            SIRDataType.DATETIME: "TIMESTAMP",
            SIRDataType.TIME: "STRING",
            SIRDataType.BINARY: "BINARY",
            SIRDataType.VARIANT: "STRING",
            SIRDataType.UNKNOWN: "STRING",
        }
        return mapping[dtype]
    if dialect == SqlDialect.POSTGRES:
        mapping = {
            SIRDataType.STRING: "VARCHAR",
            SIRDataType.INTEGER: "BIGINT",
            SIRDataType.DECIMAL: "NUMERIC(38, 6)",
            SIRDataType.FLOAT: "DOUBLE PRECISION",
            SIRDataType.BOOLEAN: "BOOLEAN",
            SIRDataType.DATE: "DATE",
            SIRDataType.DATETIME: "TIMESTAMP",
            SIRDataType.TIME: "TIME",
            SIRDataType.BINARY: "BYTEA",
            SIRDataType.VARIANT: "VARCHAR",  # semi-structured text; JSONB would reject non-JSON values
            SIRDataType.UNKNOWN: "VARCHAR",
        }
        return mapping[dtype]
    mapping = {
        SIRDataType.STRING: "VARCHAR",
        SIRDataType.INTEGER: "NUMBER(38, 0)",
        SIRDataType.DECIMAL: "NUMBER(38, 6)",
        SIRDataType.FLOAT: "FLOAT",
        SIRDataType.BOOLEAN: "BOOLEAN",
        SIRDataType.DATE: "DATE",
        SIRDataType.DATETIME: "TIMESTAMP_NTZ",
        SIRDataType.TIME: "TIME",
        SIRDataType.BINARY: "BINARY",
        SIRDataType.VARIANT: "VARIANT",
        SIRDataType.UNKNOWN: "VARCHAR",
    }
    return mapping[dtype]


def render_literal(value: str | int | float | bool | None, dtype: SIRDataType, dialect: SqlDialect) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    escaped = str(value).replace("'", "''")
    if dtype == SIRDataType.DATE:
        return f"DATE '{escaped}'"
    if dtype == SIRDataType.DATETIME:
        return f"TIMESTAMP '{escaped}'"
    return f"'{escaped}'"


_TEMPORAL_TYPES = frozenset({SIRDataType.DATE, SIRDataType.DATETIME})
_DATETIME_RESULT_FUNCS = frozenset({"date_add", "date_trunc"})


def safe_date_sql(expr_sql: str, dialect: SqlDialect, data_type: SIRDataType | None = None) -> str:
    """Coerce an expression to DATE using its known SIR type.

    DATE columns are emitted bare and DATETIME values are CAST to DATE. Only values of unknown
    type (e.g. VARCHAR date strings) get the dialect's tolerant parse wrapper.
    """
    if data_type == SIRDataType.DATE:
        return expr_sql
    if data_type == SIRDataType.DATETIME:
        return f"CAST({expr_sql} AS DATE)"
    if dialect == SqlDialect.SNOWFLAKE:
        return f"TRY_TO_DATE(TO_VARCHAR({expr_sql}))"
    if dialect == SqlDialect.DATABRICKS:
        return f"TRY_CAST({expr_sql} AS DATE)"
    return f"CAST({expr_sql} AS DATE)"


def scalar_temporal_type(expr: object, model: object | None) -> SIRDataType | None:
    """Return DATE/DATETIME when a scalar is known to be temporal, else None (unknown or non-date)."""
    from semabridge.sir.scalar import ColumnRef, Literal, RelatedColumnRef, ScalarFunc, ScalarOp

    if isinstance(expr, Literal):
        return expr.data_type if expr.data_type in _TEMPORAL_TYPES else None
    if isinstance(expr, ScalarFunc):
        if expr.func.value == "cast":
            return expr.cast_type if expr.cast_type in _TEMPORAL_TYPES else None
        # Date arithmetic results are DATE or TIMESTAMP depending on dialect; CAST(.. AS DATE) is safe for both.
        return SIRDataType.DATETIME if expr.func.value in _DATETIME_RESULT_FUNCS else None
    if isinstance(expr, ScalarOp) and expr.op.value in {"+", "-"}:
        left = scalar_temporal_type(expr.left, model)
        right = scalar_temporal_type(expr.right, model)
        return SIRDataType.DATETIME if left is not None and right is None else None
    if model is None:
        return None
    tmap = model.table_map()  # type: ignore[attr-defined]
    if isinstance(expr, ColumnRef):
        table_id, column_id = expr.table_id, expr.column_id
    elif isinstance(expr, RelatedColumnRef):
        table_id, column_id = expr.target_table_id, expr.target_column_id
    else:
        return None
    tbl = tmap.get(table_id)
    col = tbl.get_column(column_id) if tbl else None
    return col.data_type if col is not None and col.data_type in _TEMPORAL_TYPES else None


def render_date_binary_op(
    op: str,
    left_sql: str,
    right_sql: str,
    left_type: SIRDataType | None,
    right_type: SIRDataType | None,
    dialect: SqlDialect,
) -> str | None:
    """Lower DAX date arithmetic (Date1 - Date2 -> days; Date +/- N -> shifted date) per SQL dialect."""
    if op == "-" and left_type is not None and right_type is not None:
        l_dt, r_dt = safe_date_sql(left_sql, dialect, left_type), safe_date_sql(right_sql, dialect, right_type)
        if dialect == SqlDialect.DATABRICKS:
            return f"DATEDIFF({l_dt}, {r_dt})"
        if dialect == SqlDialect.POSTGRES:
            return f"({l_dt} - {r_dt})"  # DATE - DATE is a whole number of days
        return f"DATEDIFF('day', {r_dt}, {l_dt})"
    if op in {"+", "-"} and left_type is not None and right_type is None:
        l_dt = safe_date_sql(left_sql, dialect, left_type)
        signed = right_sql if op == "+" else f"(-({right_sql}))"
        if dialect == SqlDialect.DATABRICKS:
            return f"DATE_ADD({l_dt}, CAST({signed} AS INT))"
        if dialect == SqlDialect.POSTGRES:
            return f"({l_dt} + CAST({signed} AS INTEGER) * INTERVAL '1 day')"
        return f"DATEADD(day, {signed}, {l_dt})"
    return None


def render_scalar_func_sql(
    func_name: str,
    args: list[str],
    dialect: SqlDialect,
    arg_types: Sequence[SIRDataType | None] = (),
) -> str:
    """Render portable scalar functions including 2-arg DAX CEILING/FLOOR and type-aware date funcs."""
    types = [*arg_types, *([None] * (len(args) - len(arg_types)))]

    def _as_date(idx: int) -> str:
        return safe_date_sql(args[idx], dialect, types[idx])

    if func_name in {"ceil", "floor"} and len(args) >= 2:
        val, sig = args[0], args[1]
        fn_upper = func_name.upper()
        if sig.strip() in {"1", "1.0"}:
            return f"{fn_upper}({val})"
        dbl = float_sql_type(dialect)
        return f"({fn_upper}(CAST({val} AS {dbl}) / NULLIF(CAST({sig} AS {dbl}), 0)) * {sig})"
    if func_name in {"year", "quarter", "month", "day"} and len(args) >= 1:
        if dialect == SqlDialect.POSTGRES:
            return _pg_part(func_name, _as_date(0))
        return f"{func_name.upper()}({_as_date(0)})"
    if func_name == "date_trunc" and len(args) >= 2:
        return f"DATE_TRUNC({args[0]}, {_as_date(1)})"
    if func_name == "date_diff" and len(args) >= 3:
        unit, start, end = args[0].strip("'").upper(), _as_date(1), _as_date(2)
        if dialect == SqlDialect.DATABRICKS:
            return f"TIMESTAMPDIFF({unit}, {start}, {end})"
        if dialect == SqlDialect.POSTGRES:
            return _pg_date_diff(unit, start, end)
        return f"DATEDIFF('{unit.lower()}', {start}, {end})"
    if func_name == "date_add" and len(args) >= 3:
        unit, amount, base = args[0].strip("'").upper(), args[1], _as_date(2)
        if dialect == SqlDialect.DATABRICKS:
            return f"TIMESTAMPADD({unit}, {amount}, {base})"
        if dialect == SqlDialect.POSTGRES:
            return f"({base} + ({amount}) * INTERVAL '{_PG_INTERVALS[_known_unit(unit)]}')"
        return f"DATEADD({unit.lower()}, {amount}, {base})"
    if func_name == "round" and len(args) >= 2 and dialect == SqlDialect.POSTGRES:
        return pg_round(args[0], args[1])
    return f"{func_name.upper()}({', '.join(args)})"


# PostgreSQL has no YEAR()/DATEDIFF()/DATEADD(); these spell the same results with EXTRACT and INTERVAL.
_PG_INTERVALS = {
    "YEAR": "1 year", "QUARTER": "3 months", "MONTH": "1 month", "WEEK": "1 week",
    "DAY": "1 day", "HOUR": "1 hour", "MINUTE": "1 minute", "SECOND": "1 second",
}
_PG_SECONDS = {"HOUR": 3600, "MINUTE": 60, "SECOND": 1}


def _known_unit(unit: str) -> str:
    if unit not in _PG_INTERVALS:
        from semabridge.sql_ast.errors import SIRRenderError

        raise SIRRenderError(f"Date unit '{unit}' is not supported.")
    return unit


def _pg_part(part: str, date_sql: str) -> str:
    return f"CAST(EXTRACT({part.upper()} FROM {date_sql}) AS INTEGER)"


def _pg_date_diff(unit: str, start: str, end: str) -> str:
    """Boundaries crossed from ``start`` to ``end`` (DAX DATEDIFF), e.g. 31 Jan -> 1 Feb is 1 month."""
    unit = _known_unit(unit)
    years = f"({_pg_part('year', end)} - {_pg_part('year', start)})"
    if unit == "YEAR":
        return years
    if unit == "QUARTER":
        return f"({years} * 4 + {_pg_part('quarter', end)} - {_pg_part('quarter', start)})"
    if unit == "MONTH":
        return f"({years} * 12 + {_pg_part('month', end)} - {_pg_part('month', start)})"
    if unit in {"WEEK", "DAY"}:
        days = f"(CAST(DATE_TRUNC('{unit.lower()}', {end}) AS DATE) - CAST(DATE_TRUNC('{unit.lower()}', {start}) AS DATE))"
        return f"({days} / 7)" if unit == "WEEK" else days
    span = f"(DATE_TRUNC('{unit.lower()}', {end}) - DATE_TRUNC('{unit.lower()}', {start}))"
    return f"CAST(EXTRACT(EPOCH FROM {span}) / {_PG_SECONDS[unit]} AS BIGINT)"


def pg_round(value_sql: str, digits_sql: str) -> str:
    """ROUND(x, n) exists in PostgreSQL only for NUMERIC, not DOUBLE PRECISION."""
    return f"ROUND(CAST({value_sql} AS NUMERIC), CAST({digits_sql} AS INTEGER))"

