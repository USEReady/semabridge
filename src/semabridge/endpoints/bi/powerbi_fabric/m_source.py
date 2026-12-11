"""Power Query (M) partition source -> physical warehouse location.

Only unambiguous single-object navigations, and native SQL queries that plainly read one table, are
recognised. Other native queries, merges of several sources or unknown connectors return ``None``;
parameterised name parts stay ``None`` so the target configuration supplies them instead of a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from semabridge.endpoints.bi.powerbi_fabric.native_sql import PlainTableRead, native_sql_text, parse_plain_table_read

_STRING = r'"((?:[^"]|"")*)"'
_SQL_DATABASE = re.compile(r"\bSql\.Databases?\s*\(\s*" + _STRING + r"(?:\s*,\s*" + _STRING + r")?", re.IGNORECASE)
_CONNECTOR = re.compile(r"\b(Sql\.Databases?|Snowflake\.Databases|Databricks\.Catalogs|DatabricksMultiCloud\.Catalogs)\s*\(")
_NAV_RECORD = re.compile(r"\{\s*\[([^\]]*)\]\s*\}")
_FIELD = re.compile(r"(\w+)\s*=\s*" + _STRING)


SNOWFLAKE, DATABRICKS, SQL_SERVER = "snowflake", "databricks", "sqlserver"


@dataclass(frozen=True)
class PhysicalLocation:
    """A source object plus the platform family it lives on (a SQL Server name is no Snowflake name)."""

    database: Optional[str]
    schema: Optional[str]
    table: str
    platform: str


def _unquote(raw: str) -> str:
    return raw.replace('""', '"')


def _nav_steps(expression: str) -> List[Dict[str, str]]:
    steps: List[Dict[str, str]] = []
    for record in _NAV_RECORD.finditer(expression):
        fields = {k.lower(): _unquote(v) for k, v in _FIELD.findall(record.group(1))}
        if fields:
            steps.append(fields)
    return steps


def _sql_server_location(expression: str, steps: List[Dict[str, str]]) -> Optional[PhysicalLocation]:
    match = _SQL_DATABASE.search(expression)
    if match is None:
        return None
    database = _unquote(match.group(2)) if match.group(2) is not None else None
    items = [s for s in steps if "item" in s]
    if database is None:
        db_steps = [s for s in steps if s.get("kind", "").lower() == "database" or set(s) == {"name"}]
        if len(db_steps) != 1:
            return None
        database = db_steps[0]["name"]
    if len(items) != 1:
        return None
    return PhysicalLocation(database=database, schema=items[0].get("schema"), table=items[0]["item"], platform=SQL_SERVER)


def _catalog_location(steps: List[Dict[str, str]], platform: str) -> Optional[PhysicalLocation]:
    by_kind: Dict[str, List[str]] = {}
    for step in steps:
        kind = step.get("kind", "").lower()
        if "name" in step and kind:
            by_kind.setdefault(kind, []).append(step["name"])
    tables = by_kind.get("table", []) + by_kind.get("view", [])
    databases = by_kind.get("database", []) + by_kind.get("catalog", [])
    schemas = by_kind.get("schema", [])
    if len(tables) != 1 or len(databases) > 1 or len(schemas) > 1:
        return None
    return PhysicalLocation(
        database=databases[0] if databases else None,
        schema=schemas[0] if schemas else None,
        table=tables[0],
        platform=platform,
    )


def _native_location(text: str, steps: List[Dict[str, str]], read: PlainTableRead, platform: str) -> PhysicalLocation:
    """Location of a plain native read: literal query parts first, then literal navigation / connector
    arguments for the missing database or schema; parameter-spliced parts stay None (target config)."""
    nav_db = next((s["name"] for s in steps if "name" in s and s.get("kind", "database").lower() in {"database", "catalog"}), None)
    nav_schema = next((s["name"] for s in steps if "name" in s and s.get("kind", "").lower() == "schema"), None)
    sql_db = _SQL_DATABASE.search(text)
    if platform == SQL_SERVER and sql_db and sql_db.group(2) is not None:
        nav_db = _unquote(sql_db.group(2))
    return PhysicalLocation(
        database=read.database or nav_db, schema=read.schema or nav_schema, table=read.table, platform=platform
    )


def parse_m_source_location(expression: str) -> Optional[PhysicalLocation]:
    """Return the physical object a partition's M expression reads, when it is unambiguous.

    A native SQL query counts only when it is a plain read of one table (``native_sql``)."""
    text = expression or ""
    connectors = _CONNECTOR.findall(text)
    if len(connectors) != 1:
        return None
    kind = connectors[0].lower()
    platform = SQL_SERVER if kind.startswith("sql.database") else SNOWFLAKE if kind.startswith("snowflake") else DATABRICKS
    steps = _nav_steps(text)
    uses_native, read = plain_native_read(text)
    if uses_native:
        return None if read is None else _native_location(text, steps, read, platform)
    if platform == SQL_SERVER:
        return _sql_server_location(text, steps)
    return _catalog_location(steps, platform)


# Power Query step classes (fail closed: any ``Table.*`` function not listed as row/value-preserving counts as
# changing rows or values, and so does a native SQL query).
# * Row/value-preserving: renames (mapped to physical columns), column selection / removal / reordering, row
#   order only (Sort, ReverseRows), Buffer, header promotion, lossless type annotations (see _LOSSY_TYPES)
#   and a native SQL query that is a plain read of one table (``native_sql``). Navigation and
#   Source steps (``Source{[Name=..]}[Data]``, connector calls) are not ``Table.*`` calls.
# * Everything else changes the row set (SelectRows, Distinct, FirstN, Skip, RemoveRows*, Group, Join,
#   NestedJoin, Combine, Expand*, Unpivot, Pivot, Transpose, InsertRows, ...) or values
#   (ReplaceValue, TransformColumns, FillDown/Up, AddColumn, SplitColumn, CombineColumns, ...).
_PRESERVING_STEPS = frozenset(
    {
        "Table.RenameColumns", "Table.SelectColumns", "Table.RemoveColumns", "Table.ReorderColumns",
        "Table.Sort", "Table.ReverseRows", "Table.Buffer", "Table.TransformColumnTypes",
        # Header handling when reading a sheet / CSV: the first row becomes column names, no data value changes.
        "Table.PromoteHeaders",
    }
)
# Casts that round or truncate (Int64.Type drops decimals, type date drops time, Currency.Type rounds to 4
# decimals). Other casts (text, number, logical, datetime, datetimezone, any, Percentage.Type) keep values.
# Over a typed relational source the physical column already has a type, and the cast is taken as the
# annotation Power Query adds for it; over untyped sources (CSV, Excel, Web, ...) a lossy cast changes values.
_LOSSY_TYPES = re.compile(
    r"\b(Int64\.Type|Int32\.Type|Int16\.Type|Int8\.Type|Byte\.Type|Currency\.Type|Date\.Type|Time\.Type|"
    r"type\s+date\b(?!time)|type\s+time\b)",
    re.IGNORECASE,
)
_TYPED_SOURCE = re.compile(
    r"\b(Sql\.Databases?|Snowflake\.Databases|Databricks\.Catalogs|DatabricksMultiCloud\.Catalogs|Oracle\.Database|"
    r"PostgreSQL\.Database|MySQL\.Database|AmazonRedshift\.Database|GoogleBigQuery\.Database|Teradata\.Database|"
    r"Sql\.DataWarehouse|Lakehouse\.Contents|Fabric\.Warehouse)\s*\(",
)
_TABLE_CALL = re.compile(r"\b(Table\.\w+)\s*\(")
_RENAME_CALL = re.compile(r"\bTable\.RenameColumns\s*\(")
_RENAME_PAIR = re.compile(r"\{\s*" + _STRING + r"\s*,\s*" + _STRING + r"\s*\}")
def _strip_m_comments(text: str) -> str:
    """Remove M ``//`` and ``/* ... */`` comments while preserving quoted string literals."""
    out: List[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            start = i
            i += 1
            while i < n:
                if text[i] == '"':
                    if i + 1 < n and text[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append(text[start:i])
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            out.append(" ")
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _mask_m_strings(text: str) -> str:
    """Replace contents of M string literals with spaces (preserving length and indices)."""
    out: List[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == '"':
            out.append('"')
            i += 1
            while i < n:
                if text[i] == '"':
                    if i + 1 < n and text[i + 1] == '"':
                        out.append("  ")
                        i += 2
                        continue
                    out.append('"')
                    i += 1
                    break
                out.append(" ")
                i += 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def plain_native_read(expression: str) -> Tuple[bool, Optional[PlainTableRead]]:
    """(uses native SQL, the table it reads when the query is a plain read; see ``native_sql``)."""
    uses_native, sql = native_sql_text(_strip_m_comments(expression or ""))
    return uses_native, parse_plain_table_read(sql) if sql else None


def m_transform_steps(expression: str) -> List[str]:
    """Distinct Power Query steps that change rows or values, in first-use order (empty when none)."""
    text = _strip_m_comments(expression or "")
    masked = _mask_m_strings(text)
    uses_native, plain_read = plain_native_read(text)
    has_native = uses_native and plain_read is None
    seen: List[str] = ["native SQL query"] if has_native else []
    typed_source = bool(_TYPED_SOURCE.search(masked))
    for call in _TABLE_CALL.finditer(masked):
        name = call.group(1)
        if name == "Table.TransformColumnTypes":
            lossy = None if typed_source else _LOSSY_TYPES.search(_call_body(text, call.end() - 1))
            name = f"{name} (to {lossy.group(1)})" if lossy else ""
        elif name in _PRESERVING_STEPS:
            name = ""
        if name and name not in seen:
            seen.append(name)
    return seen


def _call_body(text: str, open_paren: int) -> str:
    depth = 0
    i, n = open_paren, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            i += 1
            while i < n:
                if text[i] == '"':
                    if i + 1 < n and text[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_paren + 1 : i]
        i += 1
    return text[open_paren + 1 :]


def m_column_renames(expression: str) -> Dict[str, str]:
    """``{output column: source column}`` for ``Table.RenameColumns`` steps, chained renames resolved."""
    text = expression or ""
    inverse: Dict[str, str] = {}
    for call in _RENAME_CALL.finditer(text):
        for old, new in _RENAME_PAIR.findall(_call_body(text, call.end() - 1)):
            old, new = _unquote(old), _unquote(new)
            inverse[new] = inverse.pop(old, old)
    return inverse


def partition_m_expressions(partitions: Sequence[Mapping[str, Any]]) -> List[str]:
    """The Power Query (M) source expressions of a table's partitions."""
    out: List[str] = []
    for part in partitions:
        source = part.get("source") or {}
        if str(source.get("type") or "").lower() in {"m", "query", ""} and source.get("expression"):
            raw = source["expression"]
            out.append("\n".join(str(p) for p in raw) if isinstance(raw, list) else str(raw))
    return out


def with_physical_columns(tables: Mapping[str, Any], physical: Mapping[str, Mapping[str, str]]) -> Dict[str, Any]:
    """Point column ``source_name`` at the physical column once DAX is compiled (labels keep display names)."""
    out: Dict[str, Any] = {}
    for tid, tbl in tables.items():
        names = physical.get(tid, {})
        cols = tuple(
            c.model_copy(update={"source_name": names[c.presentation.label]})
            if names.get(c.presentation.label) and names[c.presentation.label] != c.source_name
            else c
            for c in tbl.columns
        )
        out[tid] = tbl.model_copy(update={"columns": cols})
    return out


def physical_column_names(columns: Sequence[Mapping[str, Any]], expressions: Sequence[str]) -> Dict[str, str]:
    """Display column name -> physical source column (``sourceColumn`` traced back through M renames)."""
    renames: Dict[str, str] = {}
    aliases: Dict[str, str] = {}
    for expr in expressions:
        renames.update(m_column_renames(expr))
        _, read = plain_native_read(expr)
        aliases.update(read.column_aliases if read else {})
    out: Dict[str, str] = {}
    for col in columns:
        name = str(col.get("name") or "").strip()
        if name and str(col.get("type") or "").lower() != "calculated":
            source = str(col.get("sourceColumn") or name).strip()
            output = renames.get(source, source)
            out[name] = aliases.get(output, output)
    return out


def with_physical_columns(tables: Mapping[str, Any], physical: Mapping[str, Mapping[str, str]]) -> Dict[str, Any]:
    """Point column ``source_name`` at the physical column once DAX is compiled (labels keep display names)."""
    out: Dict[str, Any] = {}
    for tid, tbl in tables.items():
        names = physical.get(tid, {})
        cols = tuple(
            c.model_copy(update={"source_name": names[c.presentation.label]})
            if names.get(c.presentation.label) and names[c.presentation.label] != c.source_name
            else c
            for c in tbl.columns
        )
        out[tid] = tbl.model_copy(update={"columns": cols})
    return out
