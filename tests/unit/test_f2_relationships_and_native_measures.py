"""F2: native semi-additive on Snowflake and relationship semantics (M:M, bidirectional, fan-out) through
the real target path: ``demote_for_target`` followed by the target plugin's ``compile_artifacts``."""

from __future__ import annotations

from typing import Dict, Tuple

import yaml

from test_w2_numeric_oracle import JOIN, PRODUCT, SALES, T, _build_model, _col

from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin
from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.engine.post_deploy import demote_for_target
from semabridge.formula.compiler import DaxToSirCompiler
from semabridge.sir import (
    CrossFilterDirection,
    DropLedger,
    JoinCardinality,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRTable,
)

SF_CFG = {"database": "DB", "schema": "S"}
DBX_CFG = {"catalog": "c", "schema": "s", "staging_schema": "stg"}
PLUGINS = {"snowflake": SnowflakeEndpointPlugin(), "databricks": DatabricksEndpointPlugin()}

LINES = SIRTable(
    table_id="lines",
    source_name="Lines",
    columns=(_col("line_id", T.INTEGER, key=True), _col("sale_id", T.INTEGER), _col("note"), _col("units", T.INTEGER)),
)
TAGS = SIRTable(table_id="tags", source_name="Tags", columns=(_col("color"), _col("tag")))
LINES_SALES = SIRJoin(
    join_id="lines_sales",
    from_table_id="lines",
    to_table_id="sales",
    keys=(SIRJoinKey(from_column_id="sale_id", to_column_id="sale_id"),),
    cardinality=JoinCardinality.MANY_TO_ONE,
)
PROD_TAGS = SIRJoin(
    join_id="prod_tags",
    from_table_id="product",
    to_table_id="tags",
    keys=(SIRJoinKey(from_column_id="color", to_column_id="color"),),
    cardinality=JoinCardinality.MANY_TO_MANY,
)


def _rel_model(formulas: Dict[str, Tuple[str, str]], lines_join: SIRJoin = LINES_SALES) -> SIRModel:
    tables = {"sales": SALES, "product": PRODUCT, "lines": LINES, "tags": TAGS}
    joins = (JOIN, lines_join, PROD_TAGS)
    compiler = DaxToSirCompiler(tables, joins, {k: k.lower() for k in formulas})
    metrics = tuple(
        SIRMetric(metric_id=k.lower(), source_name=k, home_table_id=home, expr=compiler.compile_measure(f, home), source_formula=f)
        for k, (f, home) in formulas.items()
    )
    return SIRModel(
        model_id="rel", name="rel", tables=tuple(tables.values()), joins=joins, metrics=metrics
    ).with_propagated_deployability()


def _demoted(model: SIRModel, target: str) -> Dict[str, str]:
    out = demote_for_target(model, target, PLUGINS[target])
    return {e.object_id: e.reason_code for e in DropLedger.from_model(out).unresolved_entries if e.object_type == "metric"}


# ---- 1. Snowflake semi-additive deploys natively through the pipeline path --------------------------------


def test_snowflake_semi_additive_survives_demotion_and_compiles_non_additive_by() -> None:
    model = _build_model(
        {
            "Total": "SUM(Sales[amount])",
            "Close": "CALCULATE([Total], LASTNONBLANK(Sales[order_date], [Total]))",
            "Ytd": "TOTALYTD([Total], Sales[order_date])",
        }
    )
    plugin = PLUGINS["snowflake"]
    demoted = demote_for_target(model, "snowflake", plugin)
    metrics = demoted.metric_map()
    assert metrics["close"].is_deployable
    # Window metrics stay refused on Snowflake for the documented reason.
    assert not metrics["ytd"].is_deployable
    assert metrics["ytd"].expr.reason_code == "target_window_unsupported"

    plan = plugin.compile_artifacts(demoted, SF_CFG)
    sv = plan.artifacts["semantic_view.sql"]
    assert 'SALES."CLOSE" NON ADDITIVE BY (SALES."ORDER_DATE" ASC NULLS FIRST) AS SALES."TOTAL"' in sv
    assert 'SALES."YTD" AS CAST(NULL AS DOUBLE)' in sv
    sales = next(t for t in yaml.safe_load(plan.artifacts["cortex_model.yaml"])["tables"] if t["name"] == "SALES")
    close = next(m for m in sales["metrics"] if m["name"] == "CLOSE")
    assert close["non_additive_dimensions"][0]["dimension"] == "ORDER_DATE"


# ---- 2. Relationship semantics ----------------------------------------------------------------------------


def test_filter_on_many_side_table_is_not_applied_to_the_one_side_measure() -> None:
    """DAX: a filter on Lines does not reach Sales through a single-direction Lines->Sales relationship."""
    model = _rel_model({"Total": ("SUM(Sales[amount])", "sales"), "Noted": ('CALCULATE([Total], Lines[note] = "n")', "sales")})
    for target in ("snowflake", "databricks"):
        assert _demoted(model, target) == {"noted": "filter_does_not_propagate"}, target
    plan = PLUGINS["snowflake"].compile_artifacts(demote_for_target(model, "snowflake", PLUGINS["snowflake"]), SF_CFG)
    assert 'SALES."NOTED" AS CAST(NULL AS DOUBLE)' in plan.artifacts["semantic_view.sql"]


def test_many_to_many_relationship_is_never_emitted_with_a_fake_primary_key() -> None:
    model = _rel_model({"Total": ("SUM(Sales[amount])", "sales"), "Tagged": ('CALCULATE([Total], Tags[tag] = "x")', "sales")})
    for target in ("snowflake", "databricks"):
        assert _demoted(model, target) == {"tagged": "many_to_many_relationship"}, target
    demoted = demote_for_target(model, "snowflake", PLUGINS["snowflake"])
    issues = {(i.object_id, i.reason_code) for i in demoted.extraction_issues}
    assert ("prod_tags", "many_to_many_relationship_not_deployed") in issues
    sv = PLUGINS["snowflake"].compile_artifacts(demoted, SF_CFG).artifacts["semantic_view.sql"]
    assert "PROD_TAGS" not in sv
    assert 'TAGS AS "DB"."S"."TAGS",' in sv or 'TAGS AS "DB"."S"."TAGS"\n' in sv  # no inferred PRIMARY KEY
    # Re-running the demotion does not duplicate the relationship issue.
    again = demote_for_target(demoted, "snowflake", PLUGINS["snowflake"])
    assert len(again.extraction_issues) == len(demoted.extraction_issues)


def test_bidirectional_cross_filter_is_surfaced_and_dependent_metrics_fail_closed() -> None:
    both = LINES_SALES.model_copy(update={"cross_filter": CrossFilterDirection.BOTH})
    model = _rel_model({"Total": ("SUM(Sales[amount])", "sales"), "Noted": ('CALCULATE([Total], Lines[note] = "n")', "sales")}, both)
    assert _demoted(model, "snowflake") == {"noted": "bidirectional_cross_filter"}
    demoted = demote_for_target(model, "snowflake", PLUGINS["snowflake"])
    entry = next(e for e in DropLedger.from_model(demoted).entries if e.object_id == "lines_sales")
    assert entry.reason_code == "bidirectional_cross_filter_not_supported"


def test_many_side_measure_filtered_by_one_side_deploys() -> None:
    model = _rel_model(
        {"Units": ("SUM(Lines[units])", "lines"), "UnitsA": ('CALCULATE([Units], Sales[customer] = "a")', "lines")}
    )
    assert _demoted(model, "snowflake") == {}
    sv = PLUGINS["snowflake"].compile_artifacts(demote_for_target(model, "snowflake", PLUGINS["snowflake"]), SF_CFG).artifacts[
        "semantic_view.sql"
    ]
    clause = next(line for line in sv.splitlines() if 'LINES."UNITSA" AS' in line)
    assert 'SALES."CUSTOMER"' in clause and 'THEN LINES."UNITS"' in clause


def test_databricks_metric_view_joins_only_to_one_tables() -> None:
    model = _rel_model({"Total": ("SUM(Sales[amount])", "sales"), "Color": ('CALCULATE([Total], Product[color] = "Red")', "sales")})
    demoted = demote_for_target(model, "databricks", PLUGINS["databricks"])
    doc = yaml.safe_load(PLUGINS["databricks"].compile_artifacts(demoted, DBX_CFG).artifacts["metric_view.yaml"])
    assert [j["name"] for j in doc.get("joins", [])] == ["product"]  # Lines (many side) is never joined


def test_dimension_table_aggregate_is_owned_by_its_table_or_fails_closed() -> None:
    """COUNTROWS(Product) stored on Sales must count products, never sales rows."""
    model = _build_model(
        {"Total": "SUM(Sales[amount])", "ProdCount": "COUNTROWS(Product)", "Mixed": "DIVIDE([Total], [ProdCount])"}
    )
    assert _demoted(model, "snowflake") == {"mixed": "mixed_grain_aggregation"}
    sv = PLUGINS["snowflake"].compile_artifacts(demote_for_target(model, "snowflake", PLUGINS["snowflake"]), SF_CFG).artifacts[
        "semantic_view.sql"
    ]
    assert 'PRODUCT."PRODCOUNT" AS COUNT(*)' in sv and 'SALES."PRODCOUNT"' not in sv
    # The metric view's source is the fact: a Product-grain aggregate cannot be expressed there.
    dbx = _demoted(model, "databricks")
    assert dbx["prodcount"] == "unreachable_join_path" and dbx["mixed"] == "mixed_grain_aggregation"


def test_metrics_filtering_or_joining_through_a_transformed_table_fail_closed() -> None:
    from semabridge.sir import SIRExtractionIssue

    base = _rel_model(
        {
            "Total": ("SUM(Sales[amount])", "sales"),
            "Red": ('CALCULATE([Total], Product[color] = "Red")', "sales"),
            "Units": ("SUM(Lines[units])", "lines"),
            "UnitsRed": ('CALCULATE([Units], Product[color] = "Red")', "lines"),  # joins Lines->Sales->Product
        }
    )
    issue = SIRExtractionIssue(
        object_type="table", object_id="product", source_name="Product", disposition="unresolved",
        reason_code="power_query_transform_not_migrated", reason_detail="Power Query step(s) Table.SelectRows ...",
    )
    model = base.model_copy(update={"extraction_issues": (issue,)})
    demoted = _demoted(model, "snowflake")
    assert demoted == {"red": "power_query_transform_not_migrated", "unitsred": "power_query_transform_not_migrated"}
