"""C2 tests: semi-additive measures, Cortex Analyst YAML spec, and warehouse-as-source reverse parsers."""

from __future__ import annotations

import yaml

from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin
from semabridge.endpoints.data.databricks.introspect import parse_metric_view_yaml_to_sir
from semabridge.endpoints.data.snowflake.compiler import compile_snowflake_plan
from semabridge.endpoints.data.snowflake.plugin import parse_cortex_yaml_to_sir
from semabridge.formula import FormulaToSirCompiler
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ContextModifier,
    Literal,
    MeasureAgg,
    MetricRef,
    Ratio,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    ScalarBinaryOperator,
    ScalarOp,
    SemiAdditive,
    SemiAdditiveMode,
    TimeShift,
    TimeWindowKind,
)
from semabridge.sql_ast import SqlDialect, native_window_spec


def _inventory_model() -> SIRModel:
    inv = SIRTable(
        table_id="inventory",
        source_name="Inventory",
        physical_database="ANALYTICS",
        physical_schema="CORE",
        physical_table="INVENTORY",
        is_fact=True,
        columns=(
            SIRColumn(column_id="sku_id", source_name="SKU_ID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="as_of_date", source_name="AsOfDate", data_type=SIRDataType.DATE),
            SIRColumn(column_id="on_hand", source_name="OnHand", data_type=SIRDataType.DECIMAL),
            SIRColumn(column_id="warehouse_code", source_name="WarehouseCode", data_type=SIRDataType.STRING),
        ),
    )
    dim_date = SIRTable(
        table_id="dim_date",
        source_name="DimDate",
        physical_database="ANALYTICS",
        physical_schema="CORE",
        physical_table="DIM_DATE",
        is_fact=False,
        columns=(
            SIRColumn(column_id="date_key", source_name="Date", data_type=SIRDataType.DATE, is_key=True),
            SIRColumn(column_id="fiscal_month", source_name="FiscalMonth", data_type=SIRDataType.STRING),
        ),
    )
    join = SIRJoin(
        join_id="j_inv_date",
        from_table_id="inventory",
        to_table_id="dim_date",
        keys=(SIRJoinKey(from_column_id="as_of_date", to_column_id="date_key"),),
    )
    sum_qty = MeasureAgg(op=AggOp.SUM, table_id="inventory", expr=ColumnRef(table_id="inventory", column_id="on_hand"))
    west_qty = ContextModifier(
        metric=sum_qty,
        add_filters=(
            ScalarOp(
                op=ScalarBinaryOperator.EQ,
                left=ColumnRef(table_id="inventory", column_id="warehouse_code"),
                right=Literal(value="WEST", data_type=SIRDataType.STRING),
            ),
        ),
    )
    metrics = (
        SIRMetric(metric_id="total_on_hand", source_name="Total On Hand", home_table_id="inventory", expr=sum_qty),
        SIRMetric(metric_id="west_on_hand", source_name="West On Hand", home_table_id="inventory", expr=west_qty),
        SIRMetric(
            metric_id="west_share",
            source_name="West Share",
            home_table_id="inventory",
            expr=Ratio(numerator=MetricRef(metric_id="west_on_hand"), denominator=MetricRef(metric_id="total_on_hand")),
        ),
        SIRMetric(
            metric_id="ending_inventory",
            source_name="Ending Inventory",
            home_table_id="inventory",
            expr=SemiAdditive(
                metric=sum_qty,
                time_column=ColumnRef(table_id="inventory", column_id="as_of_date"),
                mode=SemiAdditiveMode.LAST_NON_BLANK,
            ),
            presentation=SIRPresentation(label="Ending Inventory", description="Latest snapshot balance"),
        ),
        SIRMetric(
            metric_id="opening_inventory",
            source_name="Opening Inventory",
            home_table_id="inventory",
            expr=SemiAdditive(
                metric=sum_qty,
                time_column=ColumnRef(table_id="inventory", column_id="as_of_date"),
                mode=SemiAdditiveMode.FIRST_NON_BLANK,
            ),
        ),
    )
    return SIRModel(
        model_id="inventory_analytics",
        name="Inventory Analytics",
        source_kind="powerbi",
        tables=(inv, dim_date),
        joins=(join,),
        metrics=metrics,
    )


def test_dax_semi_additive_compilation_and_calendar_refusals() -> None:
    model = _inventory_model()
    compiler = FormulaToSirCompiler(
        model.table_map(),
        model.joins,
        {m.source_name: m.metric_id for m in model.metrics},
    )
    dax_ok = compiler.compile_measure(
        "CALCULATE(SUM(Inventory[OnHand]), LASTNONBLANK(Inventory[AsOfDate], SUM(Inventory[OnHand])))",
        "inventory",
    )
    assert isinstance(dax_ok, SemiAdditive)
    assert dax_ok.mode == SemiAdditiveMode.LAST_NON_BLANK
    assert dax_ok.time_column == ColumnRef(table_id="inventory", column_id="as_of_date")

    first_val = compiler.compile_measure("FIRSTNONBLANKVALUE(Inventory[AsOfDate], SUM(Inventory[OnHand]))", "inventory")
    assert isinstance(first_val, SemiAdditive)
    assert first_val.mode == SemiAdditiveMode.FIRST_NON_BLANK

    last_date_fact = compiler.compile_measure("CALCULATE(SUM(Inventory[OnHand]), LASTDATE(Inventory[AsOfDate]))", "inventory")
    assert isinstance(last_date_fact, SemiAdditive)
    assert last_date_fact.mode == SemiAdditiveMode.LAST_VALUE
    assert native_window_spec(model, last_date_fact, SqlDialect.SNOWFLAKE) is not None

    # LASTDATE over a joined calendar table is resolved through SIRModel.joins -> eligible for native_window_spec
    last_date_cal = compiler.compile_measure("CALCULATE(SUM(Inventory[OnHand]), LASTDATE(DimDate[Date]))", "inventory")
    assert isinstance(last_date_cal, SemiAdditive)
    assert native_window_spec(model, last_date_cal, SqlDialect.SNOWFLAKE) is not None
    assert native_window_spec(model, last_date_cal, SqlDialect.DATABRICKS) is not None

    # Calendar period boundaries and mismatched LASTNONBLANK are refused at compile time
    for formula, expected_code in (
        ("CLOSINGBALANCEMONTH(SUM(Inventory[OnHand]), DimDate[Date])", "semi_additive_calendar_semantics"),
        ("OPENINGBALANCEYEAR(SUM(Inventory[OnHand]), DimDate[Date])", "semi_additive_calendar_semantics"),
        ("CALCULATE(SUM(Inventory[OnHand]), ENDOFMONTH(DimDate[Date]))", "semi_additive_calendar_semantics"),
        ("CALCULATE(SUM(Inventory[OnHand]), LASTNONBLANK(Inventory[AsOfDate], [West On Hand]))", "semi_additive_unsupported_shape"),
    ):
        expr = compiler.compile_measure(formula, "inventory")
        assert expr.kind == "unresolved_expr", f"Expected refusal for {formula}, got {expr}"
        assert expr.reason_code == expected_code


def test_snowflake_semi_additive_ddl_cortex_yaml_and_roundtrip() -> None:
    model = _inventory_model()
    plan = compile_snowflake_plan(model, {"database": "ANALYTICS", "schema": "CORE"})
    ddl = plan.artifacts["semantic_view.sql"]
    cortex_yaml = plan.artifacts["cortex_model.yaml"]

    # DDL uses NON ADDITIVE BY with ASC for LAST_NON_BLANK and DESC for FIRST_NON_BLANK
    assert 'NON ADDITIVE BY (INVENTORY."ASOFDATE" ASC NULLS FIRST)' in ddl
    assert 'NON ADDITIVE BY (INVENTORY."ASOFDATE" DESC NULLS FIRST)' in ddl

    doc = yaml.safe_load(cortex_yaml)
    assert doc["tables"][0]["base_table"] == {"database": "ANALYTICS", "schema": "CORE", "table": "INVENTORY"}
    assert doc["tables"][0]["primary_key"] == {"columns": ["SKU_ID"]}
    assert any(r["left_table"] == "INVENTORY" and r["right_table"] == "DIM_DATE" for r in doc["relationships"])

    inv_metrics = {m["name"]: m for m in doc["tables"][0]["metrics"]}
    assert inv_metrics["ENDING_INVENTORY"]["non_additive_dimensions"] == [
        {"table": "INVENTORY", "dimension": "ASOFDATE", "sort_direction": "ascending", "null_order": "first"}
    ]
    assert inv_metrics["OPENING_INVENTORY"]["non_additive_dimensions"] == [
        {"table": "INVENTORY", "dimension": "ASOFDATE", "sort_direction": "descending", "null_order": "first"}
    ]

    # Reverse Data -> SIR parsing via SqlToSirTranslator preserves semi-additive directions, filtered aggs, ratios & joins
    parsed = parse_cortex_yaml_to_sir(cortex_yaml, model_id="inventory_roundtrip")
    assert parsed.tables[0].physical_database == "ANALYTICS"
    assert parsed.tables[0].physical_schema == "CORE"
    assert parsed.tables[0].physical_table == "INVENTORY"
    assert len(parsed.joins) == 1

    pm = parsed.metric_map()
    assert isinstance(pm["ending_inventory"].expr, SemiAdditive)
    assert pm["ending_inventory"].expr.mode == SemiAdditiveMode.LAST_NON_BLANK
    assert isinstance(pm["opening_inventory"].expr, SemiAdditive)
    assert pm["opening_inventory"].expr.mode == SemiAdditiveMode.FIRST_NON_BLANK
    assert isinstance(pm["west_on_hand"].expr, ContextModifier)
    assert isinstance(pm["west_share"].expr, Ratio)


def test_databricks_semi_additive_ytd_yaml_and_roundtrip() -> None:
    base = _inventory_model()
    ytd = SIRMetric(
        metric_id="ytd_on_hand",
        source_name="YTD On Hand",
        home_table_id="inventory",
        expr=TimeShift(
            window=TimeWindowKind.YTD,
            metric=MeasureAgg(op=AggOp.SUM, table_id="inventory", expr=ColumnRef(table_id="inventory", column_id="on_hand")),
            date_column=ColumnRef(table_id="inventory", column_id="as_of_date"),
        ),
    )
    model = base.model_copy(update={"metrics": (*base.metrics, ytd)})
    plugin = DatabricksEndpointPlugin()
    dbx_cfg = {"catalog": "analytics", "schema": "core", "staging_schema": "semabridge_staging"}
    plan = plugin.compile_artifacts(model, dbx_cfg)
    mv_yaml = plan.artifacts["metric_view.yaml"]
    doc = yaml.safe_load(mv_yaml)

    by_name = {m["name"]: m for m in doc["measures"]}
    assert by_name["ending_inventory"]["window"] == [{"order": "asofdate", "range": "current", "semiadditive": "last"}]
    assert by_name["opening_inventory"]["window"] == [{"order": "asofdate", "range": "current", "semiadditive": "first"}]
    assert by_name["ytd_on_hand"]["window"][0]["range"] == "cumulative"
    assert by_name["ytd_on_hand"]["window"][1]["range"] == "current"

    # Reverse Data -> SIR parsing via SqlToSirTranslator
    parsed = parse_metric_view_yaml_to_sir(mv_yaml, model_id="dbx_roundtrip")
    fact = parsed.table_map()["inventory"]
    assert (fact.physical_database, fact.physical_schema, fact.physical_table) == ("analytics", "core", "inventory")
    # Helper DATE_TRUNC dimension must NOT become a fake physical column
    assert all("date_trunc" not in c.column_id for c in fact.columns)
    assert len(parsed.joins) == 1

    pm = parsed.metric_map()
    assert isinstance(pm["ending_inventory"].expr, SemiAdditive)
    assert pm["ending_inventory"].expr.mode == SemiAdditiveMode.LAST_NON_BLANK
    assert isinstance(pm["opening_inventory"].expr, SemiAdditive)
    assert pm["opening_inventory"].expr.mode == SemiAdditiveMode.FIRST_NON_BLANK
    assert isinstance(pm["ytd_on_hand"].expr, TimeShift)
    assert pm["ytd_on_hand"].expr.window == TimeWindowKind.YTD
    assert isinstance(pm["west_on_hand"].expr, ContextModifier)
    assert isinstance(pm["west_share"].expr, Ratio)

    # Round-tripped SIR compiles cleanly again for both targets
    recompiled_dbx = plugin.compile_artifacts(parsed, dbx_cfg)
    assert "ending_inventory" in recompiled_dbx.artifacts["metric_view.yaml"]


def test_reverse_parsers_fail_closed_on_unsupported_sql_and_windows() -> None:
    dbx_yaml = """
version: 1.1
source: main.sales.orders
dimensions:
  - name: order_date
    expr: source.order_date
measures:
  - name: p95_amount
    expr: PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY source.amount)
  - name: rolling_7d
    expr: SUM(source.amount)
    window:
      - order: order_date
        range: trailing 7 day
"""
    parsed_dbx = parse_metric_view_yaml_to_sir(dbx_yaml, "bad_dbx")
    pm_dbx = parsed_dbx.metric_map()
    assert not pm_dbx["p95_amount"].is_deployable
    assert pm_dbx["p95_amount"].expr.kind == "unresolved_expr"
    assert not pm_dbx["rolling_7d"].is_deployable
    assert pm_dbx["rolling_7d"].expr.reason_code == "unsupported_window_spec"

    sf_yaml = """
name: BAD_SF
tables:
  - name: ORDERS
    base_table: {database: DB, schema: SCH, table: ORDERS}
    time_dimensions:
      - name: ORDER_DATE
        expr: ORDER_DATE
        data_type: DATE
    dimensions:
      - name: REGION
        expr: REGION
        data_type: VARCHAR
    facts:
      - name: AMOUNT
        expr: AMOUNT
        data_type: NUMBER
    metrics:
      - name: MULTI_NON_ADD
        expr: SUM(AMOUNT)
        non_additive_dimensions:
          - {table: ORDERS, dimension: ORDER_DATE, sort_direction: ascending}
          - {table: ORDERS, dimension: REGION, sort_direction: ascending}
"""
    parsed_sf = parse_cortex_yaml_to_sir(sf_yaml, "bad_sf")
    m_sf = parsed_sf.metric_map()["multi_non_add"]
    assert not m_sf.is_deployable
    assert m_sf.expr.reason_code == "multi_non_additive_dimensions"


def test_handwritten_max_date_semi_additive_shapes_and_ddl() -> None:
    base = _inventory_model()
    compiler = FormulaToSirCompiler(
        base.table_map(),
        base.joins,
        {m.source_name: m.metric_id for m in base.metrics},
    )
    shapes = (
        "CALCULATE(SUM(Inventory[OnHand]), Inventory[WarehouseCode] = \"WEST\", FILTER(ALL(Inventory), Inventory[AsOfDate] = MAX(Inventory[AsOfDate])))",
        "CALCULATE(SUM(Inventory[OnHand]), FILTER(ALLSELECTED(Inventory), Inventory[AsOfDate] = MAX(Inventory[AsOfDate])))",
        "CALCULATE(SUM(Inventory[OnHand]), KEEPFILTERS(FILTER(ALL(Inventory), Inventory[AsOfDate] = MAX(Inventory[AsOfDate]))))",
        "IF(HASONEVALUE(Inventory[AsOfDate]), CALCULATE(SUM(Inventory[OnHand]), FILTER(ALL(Inventory), Inventory[AsOfDate] = MAX(Inventory[AsOfDate]))), BLANK())",
    )
    for formula in shapes:
        expr = compiler.compile_measure(formula, "inventory")
        assert isinstance(expr, SemiAdditive), f"Expected SemiAdditive for {formula}, got {expr}"
        assert expr.mode == SemiAdditiveMode.LAST_VALUE
        assert expr.time_column == ColumnRef(table_id="inventory", column_id="as_of_date")

    snap_expr = compiler.compile_measure(shapes[0], "inventory")
    dep_compiler = FormulaToSirCompiler(
        base.table_map(),
        base.joins,
        {**{m.source_name: m.metric_id for m in base.metrics}, "West Snapshot": "west_snapshot"},
    )
    dep_expr = dep_compiler.compile_measure("DIVIDE([West Snapshot], [Total On Hand])", "inventory")
    assert dep_expr.kind != "unresolved_expr"

    extended = base.model_copy(
        update={
            "metrics": (
                *base.metrics,
                SIRMetric(
                    metric_id="west_snapshot",
                    source_name="West Snapshot",
                    home_table_id="inventory",
                    expr=snap_expr,
                ),
                SIRMetric(
                    metric_id="west_ratio",
                    source_name="West Ratio",
                    home_table_id="inventory",
                    expr=dep_expr,
                ),
            )
        }
    )
    from semabridge.engine.post_deploy import demote_unrenderable_metrics
    from semabridge.verifier import verify_model_symbolically

    demoted = demote_unrenderable_metrics(extended, "snowflake")
    assert demoted.metric_map()["west_ratio"].is_deployable is True
    assert verify_model_symbolically(demoted).passed is True
    plan = compile_snowflake_plan(demoted, {"database": "ANALYTICS", "schema": "CORE"})
    ddl = plan.artifacts["semantic_view.sql"]
    assert 'INVENTORY."WEST_SNAPSHOT" NON ADDITIVE BY (INVENTORY."ASOFDATE" ASC NULLS FIRST)' in ddl
    assert 'INVENTORY."WEST_RATIO" AS (CAST(INVENTORY."WEST_SNAPSHOT" AS DOUBLE) / NULLIF(CAST(INVENTORY."TOTAL_ON_HAND" AS DOUBLE), 0))' in ddl
