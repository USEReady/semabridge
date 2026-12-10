"""Snowflake deployed names (view, metric/dimension refs, base tables) for governance predictions.

Built only from the compiler's own naming pieces (``plan_target_names``, ``to_upper_identifier``,
the topology alias/home-table resolution) so predictions equal what ``compile_snowflake_plan`` deploys.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Tuple

from semabridge.endpoints.data.core import plan_target_names, to_upper_identifier
from semabridge.endpoints.data.snowflake.topology import resolve_snowflake_dim_ref, resolve_snowflake_metric_ref
from semabridge.sir import SIRModel, TableKind
from semabridge.spi import DeployedNames
from semabridge.sql_ast import SqlDialect, qualify_table


def snowflake_deployed_names(
    model: SIRModel,
    config: Mapping[str, Any],
    active_names: Optional[Mapping[str, str]] = None,
) -> DeployedNames:
    """Names exactly as ``compile_snowflake_plan`` and the topology helpers deploy them."""
    database = str(config.get("database") or "ANALYTICS").strip().strip('"')
    schema = str(config.get("schema") or "PUBLIC").strip().strip('"')
    view_name = to_upper_identifier(str(config.get("view_name") or f"{model.name}_SEMANTIC_VIEW"))
    deployable = [m for m in model.metrics if m.is_deployable]
    names = plan_target_names(
        [(m.metric_id, m.source_name) for m in deployable],
        case_style="upper",
        prior_active_names=active_names,
        overrides=active_names,
    ).active_names
    tables: Dict[str, str] = {}
    columns: Dict[Tuple[str, str], str] = {}
    dims: Dict[Tuple[str, str], str] = {}
    for t in model.tables:
        if t.kind == TableKind.FIELD_PARAMETER:
            continue
        native = (t.physical_platform or "").strip().lower() == "snowflake"
        tables[t.table_id] = qualify_table(
            (t.physical_database if native else None) or database,
            (t.physical_schema if native else None) or schema,
            to_upper_identifier(t.physical_table or t.source_name),
            SqlDialect.SNOWFLAKE,
        )
        for c in t.columns:
            columns[(t.table_id, c.column_id)] = to_upper_identifier(c.source_name)
            dims[(t.table_id, c.column_id)] = resolve_snowflake_dim_ref(model, t.table_id, c.source_name)
    return DeployedNames(
        view_fqn=qualify_table(database, schema, view_name, SqlDialect.SNOWFLAKE),
        view_kind="semantic_view", sql_dialect=SqlDialect.SNOWFLAKE.value,
        target_namespace=f"{database}.{schema}",
        metric_refs={m.metric_id: resolve_snowflake_metric_ref(model, m.metric_id, names.get(m.metric_id, m.metric_id)) for m in deployable},
        dimension_refs=dims,
        physical_tables=tables,
        physical_columns=columns,
    )
