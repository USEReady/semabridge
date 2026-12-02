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

