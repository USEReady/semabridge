"""SQL Dialect Rules & Safe Identifier/Type Rendering."""

from __future__ import annotations

from enum import Enum

from semabridge.sir.types import SIRDataType


class SqlDialect(str, Enum):
    SNOWFLAKE = "snowflake"
    DATABRICKS = "databricks"
    DUCKDB = "duckdb"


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
    if dialect == SqlDialect.DUCKDB:
        mapping = {
            SIRDataType.STRING: "VARCHAR",
            SIRDataType.INTEGER: "BIGINT",
            SIRDataType.DECIMAL: "DECIMAL(38, 6)",
            SIRDataType.FLOAT: "DOUBLE",
            SIRDataType.BOOLEAN: "BOOLEAN",
            SIRDataType.DATE: "DATE",
            SIRDataType.DATETIME: "TIMESTAMP",
            SIRDataType.TIME: "TIME",
            SIRDataType.BINARY: "BLOB",
            SIRDataType.VARIANT: "JSON",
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


def safe_date_sql(expr_sql: str, dialect: SqlDialect) -> str:
    """Safely coerce DATE, TIMESTAMP, or VARCHAR date strings to DATE per dialect."""
    if dialect == SqlDialect.SNOWFLAKE:
        return f"TRY_TO_DATE(TO_VARCHAR({expr_sql}))"
    if dialect == SqlDialect.DATABRICKS:
        return f"TRY_CAST({expr_sql} AS DATE)"
    return f"CAST({expr_sql} AS DATE)"


def shift_date_sql(unit: str, amount: int, base_sql: str, dialect: SqlDialect) -> str:
    u = unit.lower()
    if dialect == SqlDialect.DATABRICKS:
        return f"TIMESTAMPADD({u.upper()}, {amount}, {base_sql})"
    if dialect == SqlDialect.DUCKDB:
        return f"CAST(({base_sql} + ({amount}) * INTERVAL '1 {u}') AS DATE)"
    return f"DATEADD({u}, {amount}, {base_sql})"


def is_date_scalar(expr: object, model: object | None) -> bool:
    from semabridge.sir.scalar import ColumnRef, Literal, RelatedColumnRef

    if isinstance(expr, Literal):
        return expr.data_type in {SIRDataType.DATE, SIRDataType.DATETIME}
    if model is None:
        return False
    tmap = model.table_map()  # type: ignore[attr-defined]
    if isinstance(expr, ColumnRef):
        tbl = tmap.get(expr.table_id)
        col = tbl.get_column(expr.column_id) if tbl else None
        return bool(col and col.data_type in {SIRDataType.DATE, SIRDataType.DATETIME})
    if isinstance(expr, RelatedColumnRef):
        tbl = tmap.get(expr.target_table_id)
        col = tbl.get_column(expr.target_column_id) if tbl else None
        return bool(col and col.data_type in {SIRDataType.DATE, SIRDataType.DATETIME})
    return False


def render_date_binary_op(
    op: str,
    left_sql: str,
    right_sql: str,
    left_is_date: bool,
    right_is_date: bool,
    dialect: SqlDialect,
) -> str | None:
    """Lower DAX date arithmetic (Date1 - Date2 -> days; Date +/- N -> shifted date) per SQL dialect."""
    if op == "-" and left_is_date and right_is_date:
        l_dt, r_dt = safe_date_sql(left_sql, dialect), safe_date_sql(right_sql, dialect)
        if dialect == SqlDialect.DATABRICKS:
            return f"DATEDIFF({l_dt}, {r_dt})"
        return f"DATEDIFF('day', {r_dt}, {l_dt})"
    if op in {"+", "-"} and left_is_date and not right_is_date:
        l_dt = safe_date_sql(left_sql, dialect)
        signed = right_sql if op == "+" else f"(-({right_sql}))"
        if dialect == SqlDialect.DATABRICKS:
            return f"DATE_ADD({l_dt}, CAST({signed} AS INT))"
        if dialect == SqlDialect.DUCKDB:
            return f"({l_dt} + CAST({signed} AS INTEGER) * INTERVAL '1 day')"
        return f"DATEADD(day, {signed}, {l_dt})"
    return None


def render_scalar_func_sql(func_name: str, args: list[str], dialect: SqlDialect) -> str:
    """Render portable scalar functions including 2-arg DAX CEILING/FLOOR and VARCHAR-safe date funcs."""
    if func_name in {"ceil", "floor"} and len(args) >= 2:
        val, sig = args[0], args[1]
        fn_upper = func_name.upper()
        if sig.strip() in {"1", "1.0"}:
            return f"{fn_upper}({val})"
        return f"({fn_upper}(CAST({val} AS DOUBLE) / NULLIF(CAST({sig} AS DOUBLE), 0)) * {sig})"
    if func_name in {"year", "quarter", "month", "day"} and len(args) >= 1:
        return f"{func_name.upper()}({safe_date_sql(args[0], dialect)})"
    if func_name == "date_trunc" and len(args) >= 2:
        return f"DATE_TRUNC({args[0]}, {safe_date_sql(args[1], dialect)})"
    if func_name == "date_diff" and len(args) >= 3:
        unit, start, end = args[0].strip("'").upper(), safe_date_sql(args[1], dialect), safe_date_sql(args[2], dialect)
        if dialect == SqlDialect.DATABRICKS:
            return f"TIMESTAMPDIFF({unit}, {start}, {end})"
        return f"DATEDIFF('{unit.lower()}', {start}, {end})"
    if func_name == "date_add" and len(args) >= 3:
        unit, amount, base = args[0].strip("'").upper(), args[1], safe_date_sql(args[2], dialect)
        if dialect == SqlDialect.DATABRICKS:
            return f"TIMESTAMPADD({unit}, {amount}, {base})"
        if dialect == SqlDialect.DUCKDB:
            return f"({base} + ({amount}) * INTERVAL '1 {unit.lower()}')"
        return f"DATEADD({unit.lower()}, {amount}, {base})"
    return f"{func_name.upper()}({', '.join(args)})"

