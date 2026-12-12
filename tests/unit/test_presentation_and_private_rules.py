"""Unit tests for Item 9 (presentation layer) and Item 10 (PRIVATE by rule)."""

from __future__ import annotations

from semabridge.endpoints.bi.powerbi_fabric.pbix_extractor import _presentation, derive_name_synonyms
from semabridge.endpoints.data.databricks.plugin import compile_databricks_plan
from semabridge.endpoints.data.snowflake.compiler import compile_snowflake_plan
from semabridge.governance.ontology_generate import generate_ontology_descriptions
from semabridge.governance.preflight_review import apply_ontology_overrides
from semabridge.sir import (
    ColumnRef,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRHierarchy,
    SIRHierarchyLevel,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
)
from semabridge.sir.types import AggOp
from semabridge.store import ControlPlaneStore, SettingsService


def _fixture_model() -> SIRModel:
    fact = SIRTable(
        table_id="fact_orders",
        source_name="FactOrders",
        is_fact=True,
        columns=(
            SIRColumn(column_id="order_id", source_name="Order_ID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="cust_key", source_name="Cust_KEY", data_type=SIRDataType.INTEGER),
            SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.FLOAT),
        ),
    )
    dim = SIRTable(
        table_id="dim_cust",
        source_name="DimCust",
        is_fact=False,
        columns=(
            SIRColumn(column_id="cust_key", source_name="Cust_KEY", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="sort_seq", source_name="Sort_SEQ", data_type=SIRDataType.INTEGER),
            SIRColumn(column_id="region", source_name="Region", data_type=SIRDataType.STRING, presentation=SIRPresentation(label="Region")),
        ),
    )
    join = SIRJoin(
        join_id="j_orders_cust",
        from_table_id="fact_orders",
        to_table_id="dim_cust",
        keys=(SIRJoinKey(from_column_id="cust_key", to_column_id="cust_key"),),
    )
    hier = SIRHierarchy(
        hierarchy_id="h_geo",
        table_id="dim_cust",
        label="Geo",
        levels=(SIRHierarchyLevel(level_id="l_region", column_id="region", label="Region"),),
    )
    m = SIRMetric(
        metric_id="total_amt",
        source_name="Total Amount",
        home_table_id="fact_orders",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact_orders", expr=ColumnRef(table_id="fact_orders", column_id="amount")),
        presentation=_presentation({}, "Total Amount", (), ()),
    )
    return SIRModel(
        model_id="m_pres",
        name="Pres Model",
        tables=(fact, dim),
        joins=(join,),
        hierarchies=(hier,),
        metrics=(m,),
    )


def test_name_derived_synonyms_and_ontology_overrides_and_comments(tmp_path) -> None:
    assert derive_name_synonyms("AVG Tenure Months") == ("AVG Tenure Months", "AVG_TENURE_MONTHS", "avg tenure months")
    assert derive_name_synonyms("EmpCount") == ("EmpCount", "EMP_COUNT", "emp count")

    base = _fixture_model()
    before_ddl = compile_snowflake_plan(base, {"database": "DB", "schema": "SCH"}).artifacts["semantic_view.sql"]
    before_syn_count = before_ddl.count("WITH SYNONYMS")

    overridden = apply_ontology_overrides(
        base,
        {
            "synonyms": {"total_amt": ["Revenue", "Gross Sales"]},
            "descriptions": {"total_amt": "Sum of order amounts.", "dim_cust.region": "Customer region."},
        },
    )
    after_ddl = compile_snowflake_plan(overridden, {"database": "DB", "schema": "SCH"}).artifacts["semantic_view.sql"]
    assert after_ddl.count("WITH SYNONYMS") >= before_syn_count
    assert "TOTAL_AMOUNT" in after_ddl
    assert "Revenue" in after_ddl
    assert "Sum of order amounts." in after_ddl
    assert "Customer region." in after_ddl

    dbx_plan = compile_databricks_plan(overridden, {"catalog": "main", "schema": "sch", "staging_schema": "stg"})
    assert "Customer region." in dbx_plan.statements[1].sql

    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'ont.db'}")
    settings = SettingsService(store)
    proj = store.create_project(
        name="Pres Model", source_plugin="powerbi", target_plugin="snowflake", source_config={}, target_config={}, owner_id="u1"
    )
    staged = generate_ontology_descriptions(
        store,
        settings,
        project_id=proj["project_id"],
        model=base,
        actor="u1",
        llm_client=lambda _s, _u: '{"total_amt": "LLM staged description."}',
    )
    assert staged["total_amt"] == "LLM staged description."
    reloaded = store.get_project_dict(store.require_role(proj["project_id"], "u1"))
    assert reloaded["target_config"]["ontology_overrides"]["descriptions"]["total_amt"] == "LLM staged description."


def test_private_by_rule_and_explicit_visibility_override() -> None:
    base = _fixture_model()
    ruled = apply_ontology_overrides(base, {})
    cols = {f"{t.table_id}.{c.column_id}": c.presentation.is_hidden for t in ruled.tables for c in t.columns}
    assert cols["fact_orders.order_id"] is True   # _ID surrogate
    assert cols["fact_orders.cust_key"] is True   # _KEY + join-only
    assert cols["dim_cust.cust_key"] is True      # dimension PK + _KEY
    assert cols["dim_cust.sort_seq"] is True      # _SEQ sort column
    assert cols["dim_cust.region"] is False       # hierarchy dimension

    # Explicit override can flip a private column public and vice versa
    flipped = apply_ontology_overrides(
        base,
        {"visibility": {"fact_orders.order_id": "public", "dim_cust.region": "private"}},
    )
    fcols = {f"{t.table_id}.{c.column_id}": c.presentation.is_hidden for t in flipped.tables for c in t.columns}
    assert fcols["fact_orders.order_id"] is False
    assert fcols["dim_cust.region"] is True
