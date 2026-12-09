"""Snowflake Semantic View SQL Builder for Metric Comparison."""
from __future__ import annotations

from typing import Any, Dict, Optional

from semabridge.ai.metric_execution.sql_builders.base import TargetSQLBuilder
from semabridge.ai.sql_builders.snowflake_builder import SnowflakeTruthSQLBuilder
from semabridge.ai.window_builders.snowflake_windows import insert_semantic_view_filter


class SnowflakeMetricSQLBuilder(TargetSQLBuilder):
    """Generates Snowflake SEMANTIC_VIEW syntax for metric execution."""

    platform: str = "SNOWFLAKE"

    def __init__(self) -> None:
        self._builder = SnowflakeTruthSQLBuilder()

    def build_metric_query(
        self,
        view: str,
        metric: str,
        slice_filters: Optional[Dict[str, Any]] = None,
        candidate_tables: Optional[Dict[str, Any]] = None,
    ) -> str:
        clean_view = self._builder.quote_identifier(view)
        clean_metric = self._builder.quote_identifier(metric)
        base_query = f"SELECT * FROM SEMANTIC_VIEW({clean_view} METRICS {clean_metric});"

        if not slice_filters:
            return base_query

        where_clauses = []
        for col, val in slice_filters.items():
            if "." in col:
                parts = col.split(".", 1)
                col_ident = f"{self._builder.quote_identifier(parts[0])}.{self._builder.quote_identifier(parts[1])}"
            elif " -> " in col:
                parts = col.split(" -> ", 1)
                col_ident = f"{self._builder.quote_identifier(parts[0])}.{self._builder.quote_identifier(parts[1])}"
            else:
                tables = (candidate_tables or {}).get(col)
                cand_msg = (
                    f" Candidate tables: {', '.join(str(t) for t in tables)}."
                    if tables
                    else " Specify the entity/table name (e.g. 'TABLE.COLUMN') to disambiguate."
                )
                raise ValueError(
                    f"Snowflake SEMANTIC_VIEW filter requires table-qualified column 'TABLE.COLUMN', received unqualified '{col}'.{cand_msg}"
                )

            if val is None:
                where_clauses.append(f"{col_ident} IS NULL")
            elif isinstance(val, (int, float)):
                where_clauses.append(f"{col_ident} = {val}")
            else:
                escaped = str(val).replace("'", "''")
                where_clauses.append(f"{col_ident} = '{escaped}'")

        where_str = " AND ".join(where_clauses)
        built = insert_semantic_view_filter(base_query.rstrip(";"), where_str)
        if built:
            return f"{built};"
        return base_query
