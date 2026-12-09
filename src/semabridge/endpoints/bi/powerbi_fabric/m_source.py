"""Power Query (M) partition source -> physical warehouse location.

Only unambiguous single-object navigations are recognised. Native queries, merges of
several sources, parameterised names or unknown connectors return ``None`` so the
target configuration supplies the location instead of a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional

_STRING = r'"((?:[^"]|"")*)"'
_SQL_DATABASE = re.compile(r"\bSql\.Databases?\s*\(\s*" + _STRING + r"(?:\s*,\s*" + _STRING + r")?", re.IGNORECASE)
_CONNECTOR = re.compile(r"\b(Sql\.Databases?|Snowflake\.Databases|Databricks\.Catalogs|DatabricksMultiCloud\.Catalogs)\s*\(")
_NAV_RECORD = re.compile(r"\{\s*\[([^\]]*)\]\s*\}")
_FIELD = re.compile(r"(\w+)\s*=\s*" + _STRING)
_NATIVE_QUERY = re.compile(r"\bQuery\s*=|Value\.NativeQuery|\bNativeQuery\b", re.IGNORECASE)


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


def parse_m_source_location(expression: str) -> Optional[PhysicalLocation]:
    """Return the physical object a partition's M expression reads, when it is unambiguous."""
    text = expression or ""
    connectors = _CONNECTOR.findall(text)
    if len(connectors) != 1 or _NATIVE_QUERY.search(text):
        return None
    steps = _nav_steps(text)
    if connectors[0].lower().startswith("sql.database"):
        return _sql_server_location(text, steps)
    return _catalog_location(steps, SNOWFLAKE if connectors[0].lower().startswith("snowflake") else DATABRICKS)
