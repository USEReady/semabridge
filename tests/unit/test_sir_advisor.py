"""Unit tests for the SIR-native Enterprise Migration Advisor."""

from __future__ import annotations

from pathlib import Path

from semabridge.advisor.readiness import analyze_sir_workspace
from semabridge.advisor.store import AdvisorStore
from semabridge.store import ControlPlaneStore
from semabridge.sir.graph import SIRColumn, SIRMetric, SIRModel, SIRTable
from semabridge.sir.metrics import MetricConst


def _sample_sir(model_id: str, name: str, table_name: str, cols: list[str], metric_count: int) -> SIRModel:
    from semabridge.sir.metrics import ColumnRef, MeasureAgg
    from semabridge.sir.types import AggOp

    tbl = SIRTable(
        table_id=table_name.lower(),
        source_name=table_name,
        columns=tuple(SIRColumn(column_id=c.lower(), source_name=c) for c in cols),
    )
    metrics = tuple(
        SIRMetric(
            metric_id=f"m_{i}",
            source_name=f"Metric_{i}",
            home_table_id=tbl.table_id,
            expr=MeasureAgg(op=AggOp.SUM, table_id=tbl.table_id, expr=ColumnRef(table_id=tbl.table_id, column_id=cols[0].lower())),
            source_formula=f"SUM({table_name}[{cols[0]}])",
        )
        for i in range(1, metric_count + 1)
    )
    return SIRModel(model_id=model_id, name=name, source_kind="powerbi_fabric", tables=(tbl,), metrics=metrics)


def test_sir_advisor_full_measures_gaps_and_conflicts(tmp_path: Path) -> None:
    sir_a = _sample_sir("ds-a", "Executive Deposits", "FACT_DEPOSITS", ["AMOUNT", "BRANCH_ID"], 20)
    sir_b = _sample_sir("ds-b", "Lending Risk", "FACT_LOANS", ["LOAN_AMT", "RISK_BUCKET"], 3)

    assessment = analyze_sir_workspace(
        assessment_id="adv-sir-1",
        source_platform="powerbi_fabric",
        workspace_id="ws-1",
        workspace_name="Finance Workspace",
        source_account_id="acc-fb",
        target_platform="snowflake",
        target_database="SEMABRIDGE",
        target_schema="SEMABRIDGE_WORKSPACE",
        target_warehouse=None,
        target_account_id="acc-sf",
        usage_window_days=90,
        entries=[
            {"id": "ds-a", "name": "Executive Deposits", "sir_model": sir_a, "views_window": 400, "users_window": 25},
            {"id": "ds-b", "name": "Lending Risk", "sir_model": sir_b, "views_window": 100, "users_window": 8},
        ],
        target_schema_columns={
            "FACT_DEPOSITS": {"AMOUNT", "BRANCH_ID"},
            "FACT_LOANS": {"LOAN_AMT"},  # RISK_BUCKET missing
        },
        target_objects={"EXECUTIVE_DEPOSITS_SEMANTIC_VIEW"},
        deployed_metrics_by_model={
            "executive deposits": {
                "METRIC_1": "SUM(FACT_DEPOSITS.AMOUNT)",
                "METRIC_2": "COUNT(DISTINCT UNRELATED_COL)",  # Formula drift
            }
        },
        existing_projects={"executive deposits": "proj-1"},
    )

    assert assessment.summary.all_total == 23
    assert assessment.summary.all_synced == 2
    assert assessment.summary.all_pending == 21
    assert assessment.summary.blocked_models == 1
    assert assessment.summary.missing_columns_total == 1

    m_a = next(m for m in assessment.models if m.id == "ds-a")
    m_b = next(m for m in assessment.models if m.id == "ds-b")

    # Zero truncation: all 20 SIR metrics returned
    assert m_a.total_measures == 20
    assert len(m_a.all_measures) == 20
    assert m_a.deployed_measures == 2
    assert m_a.ready_to_sync is True
    assert any(c.type == "Formula Drift" for c in m_a.conflicts)
    assert any(c.type == "Cross-Model Overlap" for c in m_a.conflicts)

    # Missing column blocks Lending Risk
    assert m_b.ready_to_sync is False
    assert any(c.table == "FACT_LOANS" and c.column == "RISK_BUCKET" for c in m_b.missing_columns)

    # Persistence + conflict decision approval
    store = AdvisorStore(ControlPlaneStore(f"sqlite:///{tmp_path / 'advisor.db'}"))
    store.save(assessment)
    cf_id = m_a.conflicts[0].id
    updated = store.update_conflict_decision("adv-sir-1", cf_id, resolved=True)
    assert updated is not None
    assert updated.summary.open_conflicts == assessment.summary.open_conflicts - 1


def test_drop_ledger_unresolved_metrics_excluded_across_advisor_and_governance(tmp_path: Path) -> None:
    from semabridge.governance import detect_and_alert_drift, generate_bi_truth_cases, simulate_blast_radius
    from semabridge.sir import ColumnRef, DropLedger, MeasureAgg, SIRDataType, UnresolvedExpr
    from semabridge.sir.types import AggOp

    tbl = SIRTable(
        table_id="fact",
        source_name="FACT",
        is_fact=True,
        columns=(SIRColumn(column_id="amt", source_name="AMT", data_type=SIRDataType.FLOAT),),
    )
    m_ok = SIRMetric(
        metric_id="m_ok",
        source_name="Metric OK",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="amt")),
        source_formula="SUM(FACT[AMT])",
    )
    m_bad = SIRMetric(
        metric_id="m_bad",
        source_name="Metric Bad",
        home_table_id="fact",
        expr=UnresolvedExpr(
            source_dialect="dax",
            raw_formula="BAD()",
            reason_code="unsupported_dax_shape",
            referenced_columns=(ColumnRef(table_id="fact", column_id="amt"),),
        ),
        source_formula="BAD()",
    )
    sir = SIRModel(model_id="ds-dl", name="Ledger Model", source_kind="powerbi_fabric", tables=(tbl,), metrics=(m_ok, m_bad))
    ledger = DropLedger.from_model(sir).model_dump(mode="json")
    deployed = {"ledger model": {"METRIC_OK": "SUM(FACT.AMT)", "METRIC_BAD": "SUM(FACT.AMT)"}}

    before = analyze_sir_workspace(
        assessment_id="adv-before",
        source_platform="powerbi_fabric",
        workspace_id="ws-1",
        workspace_name="WS",
        source_account_id="acc-src",
        target_platform="snowflake",
        target_database="DB",
        target_schema="SCH",
        target_warehouse=None,
        target_account_id="acc-tgt",
        usage_window_days=90,
        entries=[{"id": "ds-dl", "name": "Ledger Model", "sir_model": sir.model_copy(update={"metrics": (m_ok, m_bad.model_copy(update={"expr": m_ok.expr}))})}],
        target_schema_columns={"FACT": {"AMT"}},
        target_objects={"LEDGER_MODEL_SEMANTIC_VIEW"},
        deployed_metrics_by_model=deployed,
        existing_projects={"ledger model": "proj-dl"},
    )
    after = analyze_sir_workspace(
        assessment_id="adv-after",
        source_platform="powerbi_fabric",
        workspace_id="ws-1",
        workspace_name="WS",
        source_account_id="acc-src",
        target_platform="snowflake",
        target_database="DB",
        target_schema="SCH",
        target_warehouse=None,
        target_account_id="acc-tgt",
        usage_window_days=90,
        entries=[{"id": "ds-dl", "name": "Ledger Model", "sir_model": sir, "drop_ledger": ledger}],
        target_schema_columns={"FACT": {"AMT"}},
        target_objects={"LEDGER_MODEL_SEMANTIC_VIEW"},
        deployed_metrics_by_model=deployed,
        existing_projects={"ledger model": "proj-dl"},
    )
    assert before.models[0].deployed_measures == 2
    assert after.models[0].deployed_measures == 1
    assert next(m for m in after.models[0].all_measures if m.name == "Metric Bad").status == "pending"

    br = simulate_blast_radius(sir, object_type="column", target_id="amt", table_id="fact", unresolved_metric_ids={"m_bad"})
    assert len(br.impacted_consumers) == 2
    assert br.impacted_consumers[0].name == "Metric OK"
    assert len(br.unresolved_consumers) == 1
    assert br.unresolved_consumers[0].impact_level == "unresolved"

    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'gov.db'}")
    proj = store.create_project(
        name="Ledger Model",
        source_plugin="powerbi_fabric",
        target_plugin="snowflake",
        source_config={},
        target_config={},
        owner_id="u1",
    )
    store.save_snapshot(
        project_id=proj["project_id"],
        model=sir,
        model_hash="h1",
        drop_ledger=ledger,
        artifacts={"semantic_view.sql": "SELECT 1"},
        actor="u1",
    )
    from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
    from semabridge.spi import EndpointRegistry

    reg = EndpointRegistry()
    reg.register(SnowflakeEndpointPlugin())
    cases = generate_bi_truth_cases(store, project_id=proj["project_id"], actor="u1", registry=reg)
    assert [c["metric_id"] for c in cases] == ["m_ok"]

    # Mutating only the unresolved metric must not report drift
    live_mutated = sir.model_copy(update={"metrics": (m_ok, m_bad.model_copy(update={"source_formula": "BAD2()"}))})
    drift = detect_and_alert_drift(store, project_id=proj["project_id"], live_model=live_mutated)
    assert drift["drifted"] is False


def test_advisor_scanner_reads_target_plugin_and_warns_when_unsupported(tmp_path: Path) -> None:
    from semabridge.advisor.models import AdvisorScanRequest
    from semabridge.advisor.scanner import scan_workspace_sir
    from semabridge.api.deps import build_container
    from semabridge.sir import ColumnRef, MeasureAgg, SIRDataType
    from semabridge.sir.types import AggOp
    from semabridge.spi import EndpointCapabilities, EndpointRole

    tbl = SIRTable(
        table_id="fact",
        source_name="FACT",
        is_fact=True,
        columns=(SIRColumn(column_id="amt", source_name="AMT", data_type=SIRDataType.FLOAT),),
    )
    m_sql = SIRMetric(
        metric_id="m_1",
        source_name="Metric One",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="amt")),
        source_formula="SUM(FACT[AMT])",
    )
    m_missing = SIRMetric(
        metric_id="m_2",
        source_name="Metric Two",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.COUNT, table_id="fact", expr=ColumnRef(table_id="fact", column_id="amt")),
        source_formula="COUNT(FACT[AMT])",
    )
    src_sir = SIRModel(model_id="m-src", name="Target Test", source_kind="stub_bi", tables=(tbl,), metrics=(m_sql, m_missing))
    tgt_sir = SIRModel(
        model_id="m-tgt",
        name="Target Test",
        source_kind="stub_dw",
        tables=(tbl,),
        metrics=(m_sql.model_copy(update={"source_formula": "SUM(FACT.AMT)"}),),
    )

    class _Src:
        plugin_id = "stub_bi"
        display_name = "Stub BI"
        role = EndpointRole.BI

        def capabilities(self):
            return EndpointCapabilities(supports_extract=True)

        def discover_resources(self, cfg, creds):
            return [{"id": "m-src", "name": "Target Test", "config": {}}]

        def extract_to_sir(self, cfg, creds):
            return src_sir

    class _TgtWithExtract:
        plugin_id = "stub_dw_ext"
        display_name = "Stub DW"
        role = EndpointRole.DATA

        def capabilities(self):
            return EndpointCapabilities(supports_extract=True)

        def list_target_table_columns(self, cfg, creds):
            return {"FACT": {"AMT"}}

        def list_target_objects(self, cfg, creds):
            return {"TARGET_TEST_SEMANTIC_VIEW"}

        def extract_to_sir(self, cfg, creds):
            return tgt_sir

    class _TgtNoIntrospect:
        plugin_id = "stub_dw_none"
        display_name = "Stub No Introspect"
        role = EndpointRole.DATA

        def capabilities(self):
            return EndpointCapabilities(supports_extract=False)

    container = build_container(f"sqlite:///{tmp_path / 'adv_scan.db'}")
    container.registry.register(_Src())
    container.registry.register(_TgtWithExtract())
    container.registry.register(_TgtNoIntrospect())

    res = scan_workspace_sir(
        container,
        AdvisorScanRequest(
            source_platform="stub_bi",
            target_platform="stub_dw_ext",
            target_database="DB",
            target_schema="SCH",
        ),
        user_id="u1",
    )
    by_name = {m.name: m for m in res.models[0].all_measures}
    assert by_name["Metric One"].status == "synced"
    assert by_name["Metric One"].target_expression == "SUM(FACT.AMT)"
    assert by_name["Metric Two"].status == "pending"
    assert by_name["Metric Two"].target_expression is None

    res_warn = scan_workspace_sir(
        container,
        AdvisorScanRequest(
            source_platform="stub_bi",
            target_platform="stub_dw_none",
            target_database="DB",
            target_schema="SCH",
        ),
        user_id="u1",
    )
    assert any("neither list_target_table_columns nor list_target_objects" in w for w in res_warn.warnings)


def test_advisor_suffix_table_matching_and_ambiguity() -> None:
    sir_unique = _sample_sir("ds-suf", "Suffix Model", "BUSINESS_UNIT", ["BU_ID"], 1)
    a_unique = analyze_sir_workspace(
        assessment_id="adv-suf-1",
        source_platform="powerbi_fabric",
        workspace_id="ws-1",
        workspace_name="WS",
        source_account_id="acc-src",
        target_platform="snowflake",
        target_database="DB",
        target_schema="SCH",
        target_warehouse=None,
        target_account_id="acc-tgt",
        usage_window_days=90,
        entries=[{"id": "ds-suf", "name": "Suffix Model", "sir_model": sir_unique}],
        target_schema_columns={"PFX_BUSINESS_UNIT": {"BU_ID"}},
        target_objects=set(),
        deployed_metrics_by_model={},
        existing_projects={},
    )
    t_res = a_unique.models[0].tables[0]
    assert t_res.status == "present"
    assert t_res.target_table == "PFX_BUSINESS_UNIT"
    assert t_res.match_rule == "suffix"

    a_ambig = analyze_sir_workspace(
        assessment_id="adv-suf-2",
        source_platform="powerbi_fabric",
        workspace_id="ws-1",
        workspace_name="WS",
        source_account_id="acc-src",
        target_platform="snowflake",
        target_database="DB",
        target_schema="SCH",
        target_warehouse=None,
        target_account_id="acc-tgt",
        usage_window_days=90,
        entries=[{"id": "ds-suf", "name": "Suffix Model", "sir_model": sir_unique}],
        target_schema_columns={"A_BUSINESS_UNIT": {"BU_ID"}, "B_BUSINESS_UNIT": {"BU_ID"}},
        target_objects=set(),
        deployed_metrics_by_model={},
        existing_projects={},
    )
    t_amb = a_ambig.models[0].tables[0]
    assert t_amb.status == "ambiguous"
    assert t_amb.match_rule == "ambiguous"
    assert t_amb.ambiguous_candidates == ["A_BUSINESS_UNIT", "B_BUSINESS_UNIT"]


def test_advisor_get_and_export_assessment_endpoints(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from semabridge.api.deps import build_container
    from semabridge.api.routers.advisor_router import router as advisor_router

    container = build_container(f"sqlite:///{tmp_path / 'adv_ep.db'}")
    sir = _sample_sir("ds-ep", "Export Model", "FACT_SALES", ["AMT"], 2)
    assessment = analyze_sir_workspace(
        assessment_id="adv-ep-1",
        source_platform="powerbi_fabric",
        workspace_id="ws-1",
        workspace_name="WS",
        source_account_id="acc-s",
        target_platform="snowflake",
        target_database="DB",
        target_schema="SCH",
        target_warehouse=None,
        target_account_id="acc-t",
        usage_window_days=90,
        entries=[{"id": "ds-ep", "name": "Export Model", "sir_model": sir}],
        target_schema_columns={"FACT_SALES": {"AMT"}},
        target_objects=set(),
        deployed_metrics_by_model={},
        existing_projects={},
    )
    container.advisor.save(assessment)

    app = FastAPI()
    app.include_router(advisor_router)
    app.state.container = container
    client = TestClient(app)

    g = client.get("/api/advisor/assessments/adv-ep-1")
    assert g.status_code == 200
    assert g.json()["assessment_id"] == "adv-ep-1"

    exp = client.get("/api/advisor/assessments/adv-ep-1/export")
    assert exp.status_code == 200
    assert "Export Model" in exp.text
    assert "`ds-ep`" in exp.text


def test_advisor_formula_drift_uses_sir_ast_not_token_overlap() -> None:
    from semabridge.sir.metrics import (
        ColumnRef,
        MeasureAgg,
        MetricCase,
        MetricOp,
        MetricWhenBranch,
        Ratio,
    )
    from semabridge.sir.types import AggOp, MetricBinaryOperator

    tbl = SIRTable(
        table_id="fact",
        source_name="FACT",
        columns=(
            SIRColumn(column_id="a", source_name="A"),
            SIRColumn(column_id="b", source_name="B"),
        ),
    )
    sum_a = MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="a"))
    sum_b = MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="b"))

    # 1. A/B vs B/A -> conflict
    src_ab = SIRMetric(
        metric_id="m_ab", source_name="M_AB", home_table_id="fact",
        expr=Ratio(numerator=sum_a, denominator=sum_b),
        source_formula="DIVIDE(SUM(FACT[A]), SUM(FACT[B]))",
    )
    tgt_ba = SIRMetric(
        metric_id="m_ab", source_name="M_AB", home_table_id="FACT",
        expr=Ratio(
            numerator=MeasureAgg(op=AggOp.SUM, table_id="FACT", expr=ColumnRef(table_id="FACT", column_id="B")),
            denominator=MeasureAgg(op=AggOp.SUM, table_id="FACT", expr=ColumnRef(table_id="FACT", column_id="A")),
        ),
        source_formula="SUM(FACT.B) / NULLIF(SUM(FACT.A), 0)",
    )

    # 2. SUM(x)-SUM(y) vs SUM(x)+SUM(y) -> conflict
    src_sub = SIRMetric(
        metric_id="m_diff", source_name="M_DIFF", home_table_id="fact",
        expr=MetricOp(op=MetricBinaryOperator.SUB, left=sum_a, right=sum_b),
        source_formula="SUM(FACT[A]) - SUM(FACT[B])",
    )
    tgt_add = SIRMetric(
        metric_id="m_diff", source_name="M_DIFF", home_table_id="FACT",
        expr=MetricOp(op=MetricBinaryOperator.ADD, left=sum_a, right=sum_b),
        source_formula="SUM(FACT.A) + SUM(FACT.B)",
    )

    # 3. IF(a>b) vs IF(a<b) -> conflict
    src_gt = SIRMetric(
        metric_id="m_if", source_name="M_IF", home_table_id="fact",
        expr=MetricCase(
            branches=(MetricWhenBranch(condition=MetricOp(op=MetricBinaryOperator.GT, left=sum_a, right=sum_b), result=MetricConst(value=1.0)),),
            else_expr=MetricConst(value=0.0),
        ),
        source_formula="IF(SUM(FACT[A]) > SUM(FACT[B]), 1, 0)",
    )
    tgt_lt = SIRMetric(
        metric_id="m_if", source_name="M_IF", home_table_id="FACT",
        expr=MetricCase(
            branches=(MetricWhenBranch(condition=MetricOp(op=MetricBinaryOperator.LT, left=sum_a, right=sum_b), result=MetricConst(value=1.0)),),
            else_expr=MetricConst(value=0.0),
        ),
        source_formula="CASE WHEN SUM(FACT.A) < SUM(FACT.B) THEN 1 ELSE 0 END",
    )

    # 4. DIVIDE(a, b) vs a / NULLIF(b, 0) -> same SIR Ratio AST -> NO conflict
    src_eq = SIRMetric(
        metric_id="m_eq", source_name="M_EQ", home_table_id="fact",
        expr=Ratio(numerator=sum_a, denominator=sum_b),
        source_formula="DIVIDE(SUM(FACT[A]), SUM(FACT[B]))",
    )
    tgt_eq = SIRMetric(
        metric_id="m_eq", source_name="M_EQ", home_table_id="FACT",
        expr=Ratio(
            numerator=MeasureAgg(op=AggOp.SUM, table_id="FACT", expr=ColumnRef(table_id="FACT", column_id="A")),
            denominator=MeasureAgg(op=AggOp.SUM, table_id="FACT", expr=ColumnRef(table_id="FACT", column_id="B")),
        ),
        source_formula="SUM(FACT.A) / NULLIF(SUM(FACT.B), 0)",
    )

    sir = SIRModel(model_id="ds-fd", name="FormulaDrift", tables=(tbl,), metrics=(src_ab, src_sub, src_gt, src_eq))
    assessment = analyze_sir_workspace(
        assessment_id="adv-fd-1",
        source_platform="powerbi_fabric",
        workspace_id="ws-1",
        workspace_name="WS",
        source_account_id="acc-s",
        target_platform="snowflake",
        target_database="DB",
        target_schema="SCH",
        target_warehouse=None,
        target_account_id="acc-t",
        usage_window_days=90,
        entries=[{"id": "ds-fd", "name": "FormulaDrift", "sir_model": sir}],
        target_schema_columns={"FACT": {"A", "B"}},
        target_objects={"FORMULADRIFT_SEMANTIC_VIEW"},
        deployed_metrics_by_model={
            "formuladrift": {
                "M_AB": {"formula": tgt_ba.source_formula, "sir_metric": tgt_ba},
                "M_DIFF": {"formula": tgt_add.source_formula, "sir_metric": tgt_add},
                "M_IF": {"formula": tgt_lt.source_formula, "sir_metric": tgt_lt},
                "M_EQ": {"formula": tgt_eq.source_formula, "sir_metric": tgt_eq},
            }
        },
        existing_projects={},
    )
    m = assessment.models[0]
    conflict_items = {c.item for c in m.conflicts if c.type == "Formula Drift"}
    assert conflict_items == {"M_AB", "M_DIFF", "M_IF"}


def test_advisor_scanner_deployed_view_fqn_priority_and_missing_warning() -> None:
    from semabridge.advisor.scanner import _extract_target_deployed_metrics
    from semabridge.spi import EndpointCapabilities, RunCredentials

    seen_fqns: list[str] = []

    class _StubTarget:
        def capabilities(self):
            return EndpointCapabilities(supports_extract=True)

        def extract_to_sir(self, cfg, creds):
            seen_fqns.append(cfg["semantic_view"])
            return _sample_sir("tgt", "Tgt", "FACT", ["A"], 1)

    warnings: list[str] = []
    res = _extract_target_deployed_metrics(
        _StubTarget(),
        {"database": "DB", "schema": "SCH"},
        RunCredentials(),
        target_objects={"OTHER_VIEW"},
        entries=[
            {"id": "ds-1", "name": "Custom Named Model"},
            {"id": "ds-2", "name": "Unmatched Model"},
        ],
        warnings=warnings,
        existing_deployed_fqns={"custom named model": "DB.CUSTOM_SCH.CUSTOM_DEPLOYED_VIEW"},
    )
    assert seen_fqns == ["DB.CUSTOM_SCH.CUSTOM_DEPLOYED_VIEW"]
    assert "custom named model" in res
    assert len(warnings) == 1
    assert "Unmatched Model" in warnings[0]
    assert "UNMATCHED_MODEL_SEMANTIC_VIEW" in warnings[0]


def test_advisor_skips_non_physical_table_kinds_and_sets_usage_tracked_false() -> None:
    from semabridge.sir.types import TableKind

    t_phys = SIRTable(
        table_id="t_phys", source_name="FACT_SALES", kind=TableKind.PHYSICAL,
        columns=(SIRColumn(column_id="amt", source_name="AMT"),),
    )
    t_calc = SIRTable(
        table_id="t_calc", source_name="Analysis DAX", kind=TableKind.CALCULATED,
        columns=(SIRColumn(column_id="c1", source_name="C1"),),
    )
    t_fp = SIRTable(
        table_id="t_fp", source_name="Segmented by", kind=TableKind.FIELD_PARAMETER,
        columns=(SIRColumn(column_id="p1", source_name="P1"),),
    )
    sir = SIRModel(
        model_id="ds-tk", name="Sales Sample", source_kind="powerbi_fabric",
        tables=(t_phys, t_calc, t_fp),
        metrics=(SIRMetric(metric_id="m1", source_name="M1", home_table_id="t_phys", expr=MetricConst(value=1.0)),),
    )
    assessment = analyze_sir_workspace(
        assessment_id="adv-tk-1",
        source_platform="powerbi_fabric",
        workspace_id="ws-1",
        workspace_name="WS",
        source_account_id="acc-s",
        target_platform="snowflake",
        target_database="DB",
        target_schema="SCH",
        target_warehouse=None,
        target_account_id="acc-t",
        usage_window_days=90,
        entries=[{"id": "ds-tk", "name": "Sales Sample", "sir_model": sir}],
        target_schema_columns={"FACT_SALES": {"AMT"}},
        target_objects={"SALES_SAMPLE_SEMANTIC"},
        deployed_metrics_by_model={"sales sample": {"M1": "SUM(FACT_SALES.AMT)"}},
        existing_projects={},
    )
    assert assessment.usage_tracked is False
    assert assessment.summary.usage_tracked is False
    m = assessment.models[0]
    assert m.usage_tracked is False
    assert m.missing_tables == []
    assert m.ready_to_sync is True
    assert m.deployed_measures == 1
    assert m.target_view_name == "DB.SCH.SALES_SAMPLE_SEMANTIC"
    statuses = {t.name: t.status for t in m.tables}
    assert statuses == {"Analysis DAX": "non_physical", "FACT_SALES": "present", "Segmented by": "non_physical"}


def test_snowflake_describe_semantic_view_to_sir_and_renamed_table_alias() -> None:
    from semabridge.endpoints.data.snowflake.live_extract import describe_rows_to_sir
    from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
    from semabridge.spi import RunCredentials

    rows = [
        {"object_kind": "TABLE", "object_name": "FACT_TBL", "parent_entity": None, "property": "BASE_TABLE_DATABASE_NAME", "property_value": "DB_A"},
        {"object_kind": "TABLE", "object_name": "FACT_TBL", "parent_entity": None, "property": "BASE_TABLE_SCHEMA_NAME", "property_value": "SCH_SRC"},
        {"object_kind": "TABLE", "object_name": "FACT_TBL", "parent_entity": None, "property": "BASE_TABLE_NAME", "property_value": "FACT_PHYS"},
        {"object_kind": "TABLE", "object_name": "FACT_TBL", "parent_entity": None, "property": "PRIMARY_KEY", "property_value": '["ID"]'},
        {"object_kind": "TABLE", "object_name": "DIM_TBL", "parent_entity": None, "property": "BASE_TABLE_DATABASE_NAME", "property_value": "DB_A"},
        {"object_kind": "TABLE", "object_name": "DIM_TBL", "parent_entity": None, "property": "BASE_TABLE_SCHEMA_NAME", "property_value": "SCH_SRC"},
        {"object_kind": "TABLE", "object_name": "DIM_TBL", "parent_entity": None, "property": "BASE_TABLE_NAME", "property_value": "DIM_TBL"},
        {"object_kind": "DIMENSION", "object_name": "ID", "parent_entity": "FACT_TBL", "property": "DATA_TYPE", "property_value": "VARCHAR"},
        {"object_kind": "FACT", "object_name": "AMT", "parent_entity": "FACT_TBL", "property": "DATA_TYPE", "property_value": "NUMBER"},
        {"object_kind": "RELATIONSHIP", "object_name": "REL_1", "parent_entity": "FACT_TBL", "property": "TABLE", "property_value": "FACT_TBL"},
        {"object_kind": "RELATIONSHIP", "object_name": "REL_1", "parent_entity": "FACT_TBL", "property": "REF_TABLE", "property_value": "DIM_TBL"},
        {"object_kind": "RELATIONSHIP", "object_name": "REL_1", "parent_entity": "FACT_TBL", "property": "FOREIGN_KEY", "property_value": '["ID"]'},
        {"object_kind": "RELATIONSHIP", "object_name": "REL_1", "parent_entity": "FACT_TBL", "property": "REF_KEY", "property_value": '["ID"]'},
        {"object_kind": "METRIC", "object_name": "M_PUB", "parent_entity": "FACT_TBL", "property": "EXPRESSION", "property_value": "COUNT(FACT_TBL.ID)"},
        {"object_kind": "METRIC", "object_name": "M_PUB", "parent_entity": "FACT_TBL", "property": "ACCESS_MODIFIER", "property_value": "PUBLIC"},
        {"object_kind": "METRIC", "object_name": "M_PRIV", "parent_entity": "FACT_TBL", "property": "EXPRESSION", "property_value": "SUM(FACT_TBL.AMT)"},
        {"object_kind": "METRIC", "object_name": "M_PRIV", "parent_entity": "FACT_TBL", "property": "ACCESS_MODIFIER", "property_value": "PRIVATE"},
    ]
    tgt_sir = describe_rows_to_sir(rows, model_id="VIEW_A")
    assert tgt_sir.tables[0].physical_database == "DB_A"
    assert tgt_sir.tables[0].physical_schema == "SCH_SRC"
    assert tgt_sir.tables[0].physical_table == "FACT_PHYS"
    assert len(tgt_sir.joins) == 1
    m_map = {m.source_name: m for m in tgt_sir.metrics}
    assert m_map["M_PUB"].is_deployable is True
    assert m_map["M_PRIV"].is_deployable is True
    assert m_map["M_PRIV"].presentation.is_hidden is True

    # Missing both cortex_yaml and semantic_view raises explicit non-misleading error
    sf = SnowflakeEndpointPlugin()
    try:
        sf.extract_to_sir({}, RunCredentials())
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "semantic_view" in str(exc)

    # Renamed physical table (Employee -> EMPLOYEE_ENRICHED) resolves via deployed alias
    src_sir = _sample_sir("ds-hr", "HR", "Employee", ["EMPLID"], 1)
    assessment = analyze_sir_workspace(
        assessment_id="adv-hr-alias",
        source_platform="powerbi_fabric",
        workspace_id="ws-1",
        workspace_name="WS",
        source_account_id="acc-s",
        target_platform="snowflake",
        target_database="SEMABRIDGE",
        target_schema="TESTING_SEMABRIDGE",
        target_warehouse=None,
        target_account_id="acc-t",
        usage_window_days=90,
        entries=[{"id": "ds-hr", "name": "HR", "sir_model": src_sir}],
        target_schema_columns={"EMPLOYEE_ENRICHED": {"EMPLID"}},
        target_objects={"HR_SEMANTIC"},
        deployed_metrics_by_model={"hr": {"METRIC_1": "SUM(EMPLOYEE.EMPLID)"}},
        existing_projects={"hr": "proj-hr"},
        deployed_table_aliases_by_model={"hr": {"EMPLOYEE": "EMPLOYEE_ENRICHED"}},
    )
    m = assessment.models[0]
    assert m.missing_tables == []
    assert m.tables[0].status == "present"
    assert m.tables[0].target_table == "EMPLOYEE_ENRICHED"


def test_cross_model_overlap_uses_sir_ast_five_cases() -> None:
    from semabridge.sir.metrics import ColumnRef, ContextModifier, MeasureAgg, MetricOp, MetricRef, Ratio
    from semabridge.sir.types import AggOp, MetricBinaryOperator

    tbl = SIRTable(
        table_id="t", source_name="T",
        columns=(SIRColumn(column_id="x", source_name="X"), SIRColumn(column_id="y", source_name="Y")),
    )
    ref_a = MetricRef(metric_id="m_seps")
    ref_b = MetricRef(metric_id="m_sply")
    sum_x = MeasureAgg(op=AggOp.SUM, table_id="t", expr=ColumnRef(table_id="t", column_id="x"))
    sum_y = MeasureAgg(op=AggOp.SUM, table_id="t", expr=ColumnRef(table_id="t", column_id="y"))

    sir_a = SIRModel(
        model_id="mod-a", name="Model A", source_kind="powerbi", tables=(tbl,),
        metrics=(
            SIRMetric(metric_id="c1", source_name="Sub Spacing", home_table_id="t",
                      expr=MetricOp(op=MetricBinaryOperator.SUB, left=ref_a, right=ref_b),
                      source_formula="[Seps] - [Seps SPLY]"),
            SIRMetric(metric_id="c2", source_name="Calc Newline", home_table_id="t",
                      expr=ContextModifier(metric=ref_a),
                      source_formula="CALCULATE(\n [Seps]\n)"),
            SIRMetric(metric_id="c3", source_name="Divide Spacing", home_table_id="t",
                      expr=Ratio(numerator=ref_a, denominator=ref_b),
                      source_formula="DIVIDE([A],[B])"),
            SIRMetric(metric_id="c4", source_name="Divide Vs Slash", home_table_id="t",
                      expr=Ratio(numerator=ref_a, denominator=ref_b),
                      source_formula="DIVIDE([A],[B])"),
            SIRMetric(metric_id="c5", source_name="Diff Column", home_table_id="t",
                      expr=sum_x, source_formula="SUM(T[X])"),
        ),
    )
    sir_b = SIRModel(
        model_id="mod-b", name="Model B", source_kind="powerbi", tables=(tbl,),
        metrics=(
            SIRMetric(metric_id="c1", source_name="Sub Spacing", home_table_id="t",
                      expr=MetricOp(op=MetricBinaryOperator.SUB, left=ref_a, right=ref_b),
                      source_formula="[Seps]-[Seps SPLY]"),
            SIRMetric(metric_id="c2", source_name="Calc Newline", home_table_id="t",
                      expr=ContextModifier(metric=ref_a),
                      source_formula="CALCULATE([Seps])"),
            SIRMetric(metric_id="c3", source_name="Divide Spacing", home_table_id="t",
                      expr=Ratio(numerator=ref_a, denominator=ref_b),
                      source_formula="DIVIDE([A], [B])"),
            SIRMetric(metric_id="c4", source_name="Divide Vs Slash", home_table_id="t",
                      expr=Ratio(numerator=ref_a, denominator=ref_b),
                      source_formula="[A] / [B]"),
            SIRMetric(metric_id="c5", source_name="Diff Column", home_table_id="t",
                      expr=sum_y, source_formula="SUM(T[Y])"),
        ),
    )
    assessment = analyze_sir_workspace(
        assessment_id="adv-cmo", source_platform="powerbi", workspace_id="w", workspace_name="w",
        source_account_id="", target_platform="snowflake", target_database="DB", target_schema="SCH",
        target_warehouse=None, target_account_id="", usage_window_days=90,
        entries=[{"id": "mod-a", "name": "Model A", "sir_model": sir_a}, {"id": "mod-b", "name": "Model B", "sir_model": sir_b}],
        target_schema_columns={"T": {"X", "Y"}}, target_objects=set(), deployed_metrics_by_model={}, existing_projects={},
    )
    for m in assessment.models:
        items = {c.item for c in m.conflicts if c.type == "Cross-Model Overlap"}
        assert items == {"Diff Column"}


def test_describe_rows_wrong_shape_raises_and_unresolved_never_overlap() -> None:
    import pytest
    from semabridge.endpoints.data.snowflake.live_extract import describe_rows_to_sir
    from semabridge.sir.metrics import UnresolvedExpr

    # 1. Non-empty rows with unexpected keys raise ValueError naming actual keys
    with pytest.raises(ValueError, match="unexpected row keys"):
        describe_rows_to_sir([{"kind": "TABLE", "name": "EMP", "val": "x"}], model_id="bad_shape")

    # 2. Two UnresolvedExpr metrics with different formatting never produce Cross-Model Overlap
    tbl = SIRTable(table_id="t", source_name="T", columns=(SIRColumn(column_id="x", source_name="X"),))
    u1 = SIRMetric(
        metric_id="m_u", source_name="Actives", home_table_id="t",
        expr=UnresolvedExpr(source_dialect="dax", raw_formula="[A] - [B]", reason_code="target_window_unsupported", reason_detail="window"),
        source_formula="[A] - [B]",
    )
    u2 = SIRMetric(
        metric_id="m_u", source_name="Actives", home_table_id="t",
        expr=UnresolvedExpr(source_dialect="dax", raw_formula="[A]-[B]", reason_code="target_window_unsupported", reason_detail="window"),
        source_formula="[A]-[B]",
    )
    a = analyze_sir_workspace(
        assessment_id="adv-unres", source_platform="powerbi", workspace_id="w", workspace_name="w",
        source_account_id="", target_platform="snowflake", target_database="DB", target_schema="SCH",
        target_warehouse=None, target_account_id="", usage_window_days=90,
        entries=[
            {"id": "m1", "name": "M1", "sir_model": SIRModel(model_id="m1", name="M1", tables=(tbl,), metrics=(u1,))},
            {"id": "m2", "name": "M2", "sir_model": SIRModel(model_id="m2", name="M2", tables=(tbl,), metrics=(u2,))},
        ],
        target_schema_columns={"T": {"X"}}, target_objects=set(), deployed_metrics_by_model={}, existing_projects={},
    )
    assert all(c.type != "Cross-Model Overlap" for m in a.models for c in m.conflicts)
    assert all(m.all_measures[0].comparison_status == "not_comparable" for m in a.models)
