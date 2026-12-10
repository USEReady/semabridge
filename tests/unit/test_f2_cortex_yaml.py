"""F2: Cortex Analyst YAML metric placement per the semantic-view YAML spec
(https://docs.snowflake.com/en/user-guide/views-semantic/semantic-view-yaml-spec):
table-level metrics aggregate their own table; view-level (derived) metrics combine table-qualified metrics."""

from __future__ import annotations

from typing import Any, Dict

import yaml

from test_w2_numeric_oracle import _build_model

from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.engine.post_deploy import demote_for_target

PLUGIN = SnowflakeEndpointPlugin()


def _cortex(formulas: Dict[str, str]) -> Dict[str, Any]:
    model = demote_for_target(_build_model(formulas), "snowflake", PLUGIN)
    return yaml.safe_load(PLUGIN.compile_artifacts(model, {"database": "DB", "schema": "S"}).artifacts["cortex_model.yaml"])


def test_single_table_metrics_are_table_level_never_raw_view_metrics() -> None:
    doc = _cortex({"Total": "SUM(Sales[amount])", "ProdCount": "COUNTROWS(Product)", "PriceSum": "SUM(Product[price])"})
    tables = {t["name"]: t for t in doc["tables"]}
    assert {m["name"]: m["expr"] for m in tables["PRODUCT"]["metrics"]} == {
        "PRODCOUNT": "COUNT(*)",
        "PRICESUM": 'SUM(PRODUCT."PRICE")',
    }
    assert "metrics" not in doc  # nothing is genuinely cross-table


def test_cross_table_metric_is_table_level_on_its_owner_over_related_logical_columns() -> None:
    """A metric aggregating Sales rows that reads Product (the one side) is a Sales metric referencing related
    logical columns (allowed at equal/lower granularity with a single aggregate), never a raw view metric."""
    doc = _cortex(
        {
            "Total": "SUM(Sales[amount])",
            "Red": 'CALCULATE([Total], Product[color] = "Red")',
            "Rel": "SUMX(Sales, Sales[qty] * RELATED(Product[price]))",
        }
    )
    assert "metrics" not in doc
    sales = {m["name"]: m["expr"] for t in doc["tables"] if t["name"] == "SALES" for m in t["metrics"]}
    assert sales["RED"].startswith("SUM(CASE WHEN") and 'PRODUCT."COLOR"' in sales["RED"]  # related logical column
    assert sales["REL"] == 'SUM((SALES."QTY" * PRODUCT."PRICE"))'
