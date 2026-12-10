"""Cortex Analyst semantic model YAML (Snowflake semantic model / semantic view YAML specification).

Spec: https://docs.snowflake.com/en/user-guide/views-semantic/semantic-view-yaml-spec
* each logical table has ``base_table: {database, schema, table}``;
* ``dimensions`` / ``time_dimensions`` / ``facts`` / ``metrics`` live on the table that owns them;
* table-level expressions are SQL over that base table's own physical columns (metrics aggregate them)
  and may carry ``non_additive_dimensions`` (``table`` / ``dimension`` / ``sort_direction`` / ``null_order``);
* a metric aggregating its table's rows may also read related tables' logical dimensions / facts at equal
  or lower granularity with a single aggregate
  (https://docs.snowflake.com/en/user-guide/views-semantic/validation-rules), so it stays table-level;
* view-level (top-level ``metrics``) entries are derived metrics combining table-qualified metrics
  (``orders.total_revenue / customers.customer_count``); SemaBridge emits none (mixed-grain metrics are
  demoted before compiling) and never puts raw aggregate SQL there;
* ``relationships`` name ``left_table`` / ``right_table`` and ``relationship_columns`` pairs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

import yaml

from semabridge.sir import SIRColumn, SIRDataType
from semabridge.sql_ast import SqlDialect, quote_ident, render_data_type

_TEMPORAL = frozenset({SIRDataType.DATE, SIRDataType.DATETIME})


@dataclass
class CortexTable:
    name: str
    database: str
    schema: str
    table: str
    synonyms: Tuple[str, ...] = ()
    primary_key: List[str] = field(default_factory=list)
    dimensions: List[Dict[str, Any]] = field(default_factory=list)
    time_dimensions: List[Dict[str, Any]] = field(default_factory=list)
    facts: List[Dict[str, Any]] = field(default_factory=list)
    metrics: List[Dict[str, Any]] = field(default_factory=list)

    def add_column(self, logical_name: str, physical_name: str, col: SIRColumn, is_fact: bool) -> None:
        entry: Dict[str, Any] = {
            "name": logical_name,
            "expr": quote_ident(physical_name, SqlDialect.SNOWFLAKE),
            "data_type": render_data_type(col.data_type, SqlDialect.SNOWFLAKE),
        }
        if col.presentation.description:
            entry["description"] = col.presentation.description
        if col.presentation.synonyms:
            entry["synonyms"] = list(col.presentation.synonyms)
        if is_fact:
            self.facts.append(entry)
        elif col.data_type in _TEMPORAL:
            self.time_dimensions.append(entry)
        else:
            self.dimensions.append(entry)

    def add_metric(self, name: str, expr_sql: str, description: str, synonyms: Tuple[str, ...]) -> Dict[str, Any]:
        entry: Dict[str, Any] = {"name": name, "expr": expr_sql}
        if description:
            entry["description"] = description
        if synonyms:
            entry["synonyms"] = list(synonyms)
        self.metrics.append(entry)
        return entry

    def to_yaml_obj(self) -> Dict[str, Any]:
        obj: Dict[str, Any] = {
            "name": self.name,
            "base_table": {"database": self.database, "schema": self.schema, "table": self.table},
        }
        if self.synonyms:
            obj["synonyms"] = list(self.synonyms)
        if self.primary_key:
            obj["primary_key"] = {"columns": list(self.primary_key)}
        for key in ("dimensions", "time_dimensions", "facts", "metrics"):
            items = getattr(self, key)
            if items:
                obj[key] = items
        return obj


def build_cortex_yaml(
    view_name: str,
    description: str,
    tables: List[CortexTable],
    relationships: List[Dict[str, Any]],
    omitted_metrics: List[str],
) -> str:
    """``omitted_metrics`` (semi-additive metrics over several tables, which the YAML cannot express) are
    named in the description so Cortex Analyst users know they exist only in the semantic view."""
    if omitted_metrics:
        description = (
            f"{description}. Semi-additive metrics only in the semantic view (not in this YAML): "
            f"{', '.join(omitted_metrics)}"
        )
    doc: Dict[str, Any] = {
        "name": view_name,
        "description": description,
        "tables": [t.to_yaml_obj() for t in tables],
    }
    if relationships:
        doc["relationships"] = relationships
    return yaml.safe_dump(doc, sort_keys=False)
