"""Databricks deployed names (metric view, measure/dimension fields, base tables) for governance predictions.

Built from the same layout (``build_metric_view_layout``) and measure naming (``build_measure_entries``)
the compiler uses, so predictions equal what ``compile_databricks_plan`` deploys.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional

from semabridge.endpoints.data.core import plan_target_names, to_snake_identifier
from semabridge.endpoints.data.databricks.layout import build_metric_view_layout
from semabridge.endpoints.data.databricks.measures import build_measure_entries
from semabridge.endpoints.data.databricks.stubs import databricks_location, normalize_databricks_namespace
from semabridge.sir import SIRModel
from semabridge.spi import DeployedNames
from semabridge.sql_ast import SIRRenderError, SqlAstRenderer, SqlDialect, qualify_table

logger = logging.getLogger(__name__)


def databricks_deployed_names(
    model: SIRModel,
    config: Mapping[str, Any],
    active_names: Optional[Mapping[str, str]] = None,
) -> DeployedNames:
    catalog, schema = normalize_databricks_namespace(str(config.get("catalog") or ""), str(config.get("schema") or ""))
    src_catalog, src_schema = normalize_databricks_namespace(
        str(config.get("source_catalog") or catalog),
        str(config.get("source_schema") or schema),
        default_catalog=catalog,
        default_schema=schema,
    )
    view_name = to_snake_identifier(str(config.get("view_name") or f"{model.name}_metric_view"))
    view_fqn = qualify_table(catalog, schema, view_name, SqlDialect.DATABRICKS)
    layout = build_metric_view_layout(model)
    if layout is None:
        return DeployedNames(view_fqn=view_fqn, view_kind="metric_view", sql_dialect=SqlDialect.DATABRICKS.value, target_namespace=f"{catalog}.{schema}")

    deployable = [m for m in model.metrics if m.is_deployable]
    planned = plan_target_names(
        [(m.metric_id, m.source_name) for m in deployable],
        case_style="snake",
        prior_active_names=active_names,
        overrides=active_names,
    ).active_names
    renderer = SqlAstRenderer(
        SqlDialect.DATABRICKS, model=model, table_aliases=layout.table_aliases, column_names=layout.column_names
    )
    try:
        _, measure_names = build_measure_entries(model, layout, renderer, deployable, planned)
    except (SIRRenderError, ValueError) as exc:
        logger.info("Databricks measure naming fell back to the name plan: %s", exc)
        measure_names = planned

    return DeployedNames(
        view_fqn=view_fqn,
        view_kind="metric_view", sql_dialect=SqlDialect.DATABRICKS.value,
        target_namespace=f"{catalog}.{schema}",
        metric_refs={m.metric_id: measure_names.get(m.metric_id, planned.get(m.metric_id, m.metric_id)) for m in deployable},
        dimension_refs=dict(layout.dimension_names),
        physical_tables={
            t.table_id: qualify_table(
                *databricks_location(t, src_catalog, src_schema),
                to_snake_identifier(t.physical_table or t.source_name),
                SqlDialect.DATABRICKS,
            )
            for t in layout.physical_tables
        },
        physical_columns=dict(layout.column_names),
    )
