"""End-to-End Tests for Slices 3, 4 & 5:
- Real Power BI .pbix + TMSL -> SIR -> Snowflake Semantic View & Databricks Metric View v1.1
- Tableau FIXED / EXCLUDE LODs -> SIR -> Snowflake & Databricks (zero core changes!)
- Bidirectional Data -> BI reverse sync (Snowflake / Databricks -> Power BI TMSL & Tableau .tds)
- Guarded Neuro-Symbolic AI Lifter (UnresolvedExpr -> SIR JSON + DuckDB gate)
- SPI BI <-> Data pair enforcement (rejects BI <-> BI and Data <-> Data)
"""

from __future__ import annotations

import json
import pathlib
import pytest

from semabridge.ai_lifter import CallableLLMClient, lift_unresolved_metrics
from semabridge.endpoints.bootstrap import register_builtin_endpoints
from semabridge.engine.post_deploy import demote_unrenderable_metrics
from semabridge.sir import DropLedger, ExcludedByDesign, GrainLockedAgg, UnresolvedExpr
from semabridge.spi import EndpointRegistry, InvalidSyncPairError, RunCredentials
from semabridge.verifier import verify_model_symbolically

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_spi_registry_enforces_bidirectional_bi_data_boundary() -> None:
    reg = register_builtin_endpoints(EndpointRegistry())
    assert set(reg.list_ids()) == {"databricks", "fabric", "powerbi", "snowflake", "tableau"}

    # Valid BI -> Data and Data -> BI pairs
    reg.validate_sync_pair("powerbi", "snowflake")
    reg.validate_sync_pair("tableau", "databricks")
    reg.validate_sync_pair("snowflake", "fabric")
    reg.validate_sync_pair("databricks", "tableau")

    # Invalid BI -> BI and Data -> Data pairs
    with pytest.raises(InvalidSyncPairError):
        reg.validate_sync_pair("powerbi", "tableau")
    with pytest.raises(InvalidSyncPairError):
        reg.validate_sync_pair("snowflake", "databricks")


def test_powerbi_tmsl_compiles_to_snowflake_and_databricks_and_roundtrips_to_bi() -> None:
    reg = register_builtin_endpoints(EndpointRegistry())
    pbi = reg.get("powerbi")
    sf = reg.get("snowflake")
    dbx = reg.get("databricks")

    tmsl = {
        "name": "Corporate Revenue",
        "model": {
            "tables": [
                {
                    "name": "Orders",
                    "columns": [
                        {"name": "OrderID", "dataType": "int64", "isKey": True},
                        {"name": "CustomerID", "dataType": "int64"},
                        {"name": "OrderDate", "dataType": "dateTime"},
                        {"name": "Amount", "dataType": "decimal", "synonyms": ["Gross Dollars"]},
                        {"name": "Cost", "dataType": "decimal"},
                        {"name": "Channel", "dataType": "string"},
                        {
                            "type": "calculated",
                            "name": "NetAmount",
                            "dataType": "decimal",
                            "expression": "Orders[Amount] - Orders[Cost]",
                        },
                    ],
                    "measures": [
                        {"name": "Total Revenue", "expression": "SUM(Orders[Amount])", "synonyms": ["Bookings"]},
                        {"name": "Total Cost", "expression": "SUM(Orders[Cost])"},
                        {
                            "name": "Gross Margin %",
                            "expression": "VAR rev = [Total Revenue] VAR cst = [Total Cost] RETURN DIVIDE(rev - cst, rev, 0)",
                        },
                        {
                            "name": "Direct Channel Revenue",
                            "expression": 'CALCULATE([Total Revenue], Orders[Channel] = "Direct")',
                        },
                        {
                            "name": "YTD Revenue",
                            "expression": 'TOTALYTD([Total Revenue], Orders[OrderDate], "03/31")',
                        },
                        {
                            "name": "Dynamic Header",
                            "expression": '"Report for " & SELECTEDVALUE(Orders[Channel])',
                        },
                    ],
                },
                {
                    "name": "Customers",
                    "columns": [
                        {"name": "CustomerID", "dataType": "int64", "isKey": True},
                        {"name": "Segment", "dataType": "string"},
                    ],
                },
            ],
            "relationships": [
                {
                    "name": "Orders_Customers",
                    "fromTable": "Orders",
                    "fromColumn": "CustomerID",
                    "toTable": "Customers",
                    "toColumn": "CustomerID",
                }
            ],
        },
    }

    sir_model = pbi.extract_to_sir({"tmsl": tmsl, "model_name": "Corporate Revenue"}, RunCredentials())
    sym = verify_model_symbolically(sir_model)
    assert any(r.metric_id == "ytd_revenue" and not r.passed and "Fiscal-year" in (r.error or "") for r in sym.metric_results)
    assert all(r.passed for r in sym.metric_results if r.metric_id != "ytd_revenue")

    # UI helper is ExcludedByDesign, never broken SQL
    dyn = sir_model.metric_map()["dynamic_header"]
    assert isinstance(dyn.expr, ExcludedByDesign)
    ledger = DropLedger.from_model(sir_model)
    assert len(ledger.excluded_entries) == 1
    assert len(ledger.unresolved_entries) == 0

    # Demote unrenderable metrics cleanly into DropLedger before compiling warehouse plans
    clean_sir = demote_unrenderable_metrics(sir_model, "snowflake")
    sf_plan = sf.compile_artifacts(clean_sir, {"database": "FIN_DB", "schema": "GOLD", "project_id": "p_corp"})
    sf_ddl = sf_plan.artifacts["semantic_view.sql"]
    assert "CREATE OR REPLACE SEMANTIC VIEW" in sf_ddl
    assert "ORDERS_ENRICHED" in sf_ddl
    assert "WITH SYNONYMS = ('Bookings'" in sf_ddl
    assert "SEMANTIC_VIEW(" in sf.build_metric_query("FIN_DB.GOLD.CORPORATE_REVENUE_SEMANTIC_VIEW", ["ORDERS.TOTAL_REVENUE"])

    # Compile Databricks Unity Catalog Metric View v1.1 Plan
    dbx_plan = dbx.compile_artifacts(
        clean_sir,
        {"catalog": "main", "schema": "gold", "staging_schema": "semabridge_staging", "project_id": "p_corp"},
    )
    mv_yaml = dbx_plan.artifacts["metric_view.yaml"]
    assert "version: 1.1" in mv_yaml
    assert "MEASURE(" not in mv_yaml
    assert "SUM(`source`.`amount`)" in mv_yaml
    assert "MEASURE(`total_revenue`)" in dbx.build_metric_query("main.gold.corporate_revenue_metric_view", ["total_revenue"])

    # Reverse Data -> BI: Databricks Metric View YAML -> SIR -> Power BI TMSL model.bim
    reverse_sir = dbx.extract_to_sir({"metric_view_yaml": mv_yaml, "view_name": "corp_mv"}, RunCredentials())
    bim_artifacts = pbi.compile_artifacts(reverse_sir, {"model_name": "FromDatabricks"})
    bim_json = json.loads(bim_artifacts["model.bim"])
    assert bim_json["name"] == "FromDatabricks"
    assert len(bim_json["model"]["tables"]) >= 1


def test_tableau_lod_compiles_to_snowflake_and_databricks_and_reverse_tds() -> None:
    reg = register_builtin_endpoints(EndpointRegistry())
    tab = reg.get("tableau")
    sf = reg.get("snowflake")
    dbx = reg.get("databricks")

    twb_xml = """
    <workbook>
      <datasources>
        <datasource name="SalesDS">
          <connection>
            <relation type="table" name="[Orders]" />
          </connection>
          <column caption="Region" datatype="string" name="[Region]" role="dimension" />
          <column caption="Sales" datatype="real" name="[Sales]" role="measure" />
          <column caption="Regional Fixed Sales" datatype="real" name="[Calculation_1]" role="measure">
            <calculation formula="{ FIXED [Region] : SUM([Sales]) }" />
          </column>
          <column caption="Safe Sales" datatype="real" name="[Calculation_2]" role="measure">
            <calculation formula="ZN(SUM([Sales]))" />
          </column>
        </datasource>
      </datasources>
      <worksheets>
        <worksheet name="Executive Summary">
          <table-view>
            <datasource-dependencies>
              <column-instance column="[Region]" />
              <column-instance column="[Calculation_1]" />
            </datasource-dependencies>
          </table-view>
        </worksheet>
      </worksheets>
    </workbook>
    """

    sir_model = tab.extract_to_sir({"twb_xml": twb_xml, "model_name": "TableauSales"}, RunCredentials())
    assert isinstance(sir_model.metric_map()["regional_fixed_sales"].expr, GrainLockedAgg)
    assert len(sir_model.visual_bindings) == 1
    sym_tab = verify_model_symbolically(sir_model)
    assert any(not r.passed and "Grain-locked" in (r.error or "") for r in sym_tab.metric_results)

    clean_tab = demote_unrenderable_metrics(sir_model, "snowflake")
    sf_plan = sf.compile_artifacts(clean_tab, {"database": "BI_DB", "schema": "MART"})
    dbx_plan = dbx.compile_artifacts(clean_tab, {"catalog": "main", "schema": "mart", "staging_schema": "sb_stage"})
    assert "REGIONAL_FIXED_SALES\" AS CAST(NULL AS DOUBLE)" in sf_plan.artifacts["semantic_view.sql"]
    assert "CAST(NULL AS DOUBLE)" in dbx_plan.artifacts["metric_view.yaml"]

    tds = tab.compile_artifacts(sir_model, {})["datasource.tds"]
    assert "FIXED [Region]" in tds


def test_neuro_symbolic_ai_lifter_accepts_valid_sir_and_rejects_bad_candidates() -> None:
    reg = register_builtin_endpoints(EndpointRegistry())
    pbi = reg.get("powerbi")
    tmsl = {
        "name": "LifterTest",
        "model": {
            "tables": [
                {
                    "name": "Sales",
                    "columns": [{"name": "Amount", "dataType": "decimal"}],
                    "measures": [{"name": "CustomMetric", "expression": "UNSUPPORTEDFUNC(Sales[Amount])"}],
                }
            ]
        },
    }
    base_model = pbi.extract_to_sir({"tmsl": tmsl}, RunCredentials())
    assert isinstance(base_model.metrics[0].expr, UnresolvedExpr)

    # 1. Valid structured SIR JSON returned by Host LLM -> Verified in DuckDB & accepted!
    good_llm = CallableLLMClient(
        provider_name="snowflake_cortex_complete",
        fn=lambda _sys, _usr: json.dumps(
            {
                "kind": "measure_agg",
                "op": "sum",
                "table_id": "sales",
                "expr": {"kind": "column_ref", "table_id": "sales", "column_id": "amount"},
            }
        ),
    )
    lifted_model, outcomes = lift_unresolved_metrics(base_model, good_llm)
    assert outcomes[0].lifted is True
    assert lifted_model.metrics[0].is_deployable is True

    # 2. Hallucinated nonexistent column returned by LLM -> Rejected by DuckDB symbolic check!
    bad_llm = CallableLLMClient(
        provider_name="hallucinating_llm",
        fn=lambda _sys, _usr: json.dumps(
            {
                "kind": "measure_agg",
                "op": "sum",
                "table_id": "sales",
                "expr": {"kind": "column_ref", "table_id": "sales", "column_id": "ghost_col"},
            }
        ),
    )
    rejected_model, bad_outcomes = lift_unresolved_metrics(base_model, bad_llm)
    assert bad_outcomes[0].lifted is False
    assert isinstance(rejected_model.metrics[0].expr, UnresolvedExpr)


def test_real_pbix_fixture_extracts_into_sir_and_builds_warehouse_plans() -> None:
    pbix_file = REPO_ROOT / "Examples" / "Competitive Marketing Analysis (More Synonyms) (1).pbix"
    if not pbix_file.exists():
        pytest.skip("Sample .pbix fixture not present in Examples/")
    reg = register_builtin_endpoints(EndpointRegistry())
    pbi = reg.get("powerbi")
    sf = reg.get("snowflake")
    dbx = reg.get("databricks")

    sir_model = pbi.extract_to_sir({"pbix_path": str(pbix_file)}, RunCredentials())
    assert len(sir_model.tables) >= 3
    assert len(sir_model.metrics) >= 5

    clean_pbix = demote_unrenderable_metrics(sir_model, "snowflake")
    sf_plan = sf.compile_artifacts(clean_pbix, {"database": "MKT_DB", "schema": "GOLD"})
    dbx_plan = dbx.compile_artifacts(
        clean_pbix,
        {"catalog": "main", "schema": "marketing", "staging_schema": "semabridge_staging"},
    )
    assert "CREATE OR REPLACE SEMANTIC VIEW" in sf_plan.artifacts["semantic_view.sql"]
    assert "WITH METRICS" in dbx_plan.artifacts["metric_view.sql"]

