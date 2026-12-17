"""Step-4 field renames name the deployed field only; the physical column read from the table never changes.

Regression: a rename used to overwrite ``SIRColumn.source_name`` (the physical column), so a deploy read a column
that does not exist (Databricks: ``states.states_location`` instead of ``states.location``).
"""

from __future__ import annotations

import hashlib
import json

import pytest

from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin, compile_databricks_plan
from semabridge.endpoints.data.snowflake.compiler import compile_snowflake_plan
from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.governance.ask_ai import _match_metrics_and_dims
from semabridge.sir import SIRModel, apply_field_overrides_to_sir, compute_merkle_snapshot
from semabridge.spi import bare_identifier
from test_f3_deployed_names import DBX_CFG, SF_CFG, _model

RENAMES = {"col::product.color": "Shade Name", "col::product.product_id": "Prod Key"}


def _renamed() -> SIRModel:
    return apply_field_overrides_to_sir(_model(), RENAMES)


def test_rename_sets_target_name_and_keeps_the_physical_column() -> None:
    color = _renamed().table_map()["product"].get_column("color")
    assert color.source_name == "Color"
    assert color.target_name == "Shade Name"


def test_databricks_renamed_field_reads_the_physical_column() -> None:
    yaml_text = compile_databricks_plan(_renamed(), DBX_CFG).artifacts["metric_view.yaml"]
    assert "- name: shade_name\n  expr: product.color" in yaml_text
    assert "- name: prod_key\n  expr: product.product_id" in yaml_text
    # The join still uses the physical key column, not the renamed field.
    assert "'on': source.product_id = product.product_id" in yaml_text
    assert "product.shade_name" not in yaml_text and "product.prod_key" not in yaml_text


def test_snowflake_renamed_field_reads_the_physical_column() -> None:
    sql = compile_snowflake_plan(_renamed(), SF_CFG).artifacts["semantic_view.sql"]
    assert 'PRODUCT."SHADE_NAME" AS PRODUCT."COLOR"' in sql
    assert 'PRODUCT."PROD_KEY" AS PRODUCT."PRODUCT_ID"' in sql
    # Table primary key and relationship stay on physical columns.
    assert 'PRIMARY KEY ("PRODUCT_ID")' in sql
    assert 'REFERENCES PRODUCT ("PRODUCT_ID")' in sql


@pytest.mark.parametrize(
    ("plugin", "cfg", "artifact", "compile_plan"),
    [
        (DatabricksEndpointPlugin(), DBX_CFG, "metric_view.yaml", compile_databricks_plan),
        (SnowflakeEndpointPlugin(), SF_CFG, "semantic_view.sql", compile_snowflake_plan),
    ],
)
def test_deployed_names_and_bi_truth_refs_point_at_the_renamed_field(plugin, cfg, artifact, compile_plan) -> None:
    model = _renamed()
    text = compile_plan(model, cfg).artifacts[artifact]
    ref = plugin.deployed_names(model, cfg).dimension_refs[("product", "color")]
    assert "shade_name" in ref.lower() and bare_identifier(ref) in text
    # Live results / BI-Truth pass the physical name; the target resolves its renamed field.
    assert plugin.qualify_dimension_ref(model, "product", "Color").lower().endswith(("shade_name", 'shade_name"'))


def test_models_without_renames_compile_exactly_as_before() -> None:
    plain = _model()
    assert apply_field_overrides_to_sir(plain, {}) is plain
    yaml_text = compile_databricks_plan(plain, DBX_CFG).artifacts["metric_view.yaml"]
    assert "- name: product_color\n  expr: product.color" in yaml_text
    assert 'PRODUCT."COLOR" AS PRODUCT."COLOR"' in compile_snowflake_plan(plain, SF_CFG).artifacts["semantic_view.sql"]


def test_snapshot_hashes_of_unrenamed_tables_are_unchanged() -> None:
    """Stored snapshots predate target_name: an unset target_name must not change a table hash."""
    plain = _model()
    for tbl in plain.tables:
        legacy = tbl.model_dump(mode="json", exclude={"physical_platform"})
        for col in legacy["columns"]:
            col.pop("target_name")
        expected = hashlib.sha256(json.dumps(legacy, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        assert compute_merkle_snapshot(plain).table_hashes[tbl.table_id] == expected
    renamed = compute_merkle_snapshot(_renamed()).table_hashes
    assert renamed["product"] != compute_merkle_snapshot(plain).table_hashes["product"]
    assert renamed["sales"] == compute_merkle_snapshot(plain).table_hashes["sales"]


def test_ask_ai_matches_a_renamed_field() -> None:
    _, dims = _match_metrics_and_dims("total sales by shade name", _renamed())
    assert dims == [("product", "Color")]
