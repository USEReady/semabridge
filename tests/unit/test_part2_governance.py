"""Tests for Part 2 governance modules: webhook SSRF, description diff, gate, SIR linter, security policies."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from semabridge.api.deps import RequestActor, build_container, get_actor
from semabridge.api.routers.drift_history_router import router as drift_router
from semabridge.api.routers.governance_ext_router import router as governance_ext_router
from semabridge.api.routers.ops_router import router as ops_router
from semabridge.governance.bi_truth_gate import evaluate_bi_truth_gate
from semabridge.governance.drift.description_diff import classify_description_change
from semabridge.governance.webhooks import validate_webhook_url
from semabridge.governance.linter import lint_sir_model
from semabridge.sir import (
    ColumnRef,
    Literal,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRSecurityPolicy,
    SIRTable,
    ScalarOp,
)
from semabridge.sir.types import AggOp, ScalarBinaryOperator
from semabridge.spi import RunCredentials


def test_webhook_ssrf_validation(monkeypatch) -> None:
    import socket
    orig_getaddrinfo = socket.getaddrinfo
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]
        if host == "hooks.example.com"
        else orig_getaddrinfo(host, port, *a, **kw),
    )
    validate_webhook_url("https://hooks.example.com/services/T00/B00/XXX")
    for bad in (
        "http://hooks.example.com/abc",
        "https://user:pass@hooks.example.com/abc",
        "https://localhost/hook",
        "https://127.0.0.1/hook",
        "https://10.0.0.1/hook",
    ):
        with pytest.raises(ValueError):
            validate_webhook_url(bad)


def test_description_diff_classification() -> None:
    assert classify_description_change("a", "a").kind == "UNCHANGED"
    assert classify_description_change("", "Added").kind == "TEXT_ADDED"
    assert classify_description_change("Old", "").kind == "TEXT_REMOVED"
    assert classify_description_change("Old", "New").kind == "TEXT_REWORDED"


def test_sir_linter_and_gate_and_security_endpoints(tmp_path) -> None:
    tbl = SIRTable(
        table_id="fact",
        source_name="Fact",
        is_fact=True,
        columns=(SIRColumn(column_id="amt", source_name="Amt", data_type=SIRDataType.FLOAT),),
    )
    m1 = SIRMetric(
        metric_id="m_one",
        source_name="Total Amt",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="amt")),
        presentation=SIRPresentation(description="Sum of amt", business_owner="Finance"),
    )
    m2 = SIRMetric(
        metric_id="m_two",
        source_name="Total_Amt",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.COUNT, table_id="fact", expr=ColumnRef(table_id="fact", column_id="amt")),
    )
    sir = SIRModel(
        model_id="m",
        name="Lint Model",
        tables=(tbl,),
        metrics=(m1, m2),
        security_policies=(
            SIRSecurityPolicy(
                role_name="Region_Mgr",
                table_id="fact",
                predicate=ScalarOp(
                    op=ScalarBinaryOperator.GT,
                    left=ColumnRef(table_id="fact", column_id="amt"),
                    right=Literal(value=0.0, data_type=SIRDataType.FLOAT),
                ),
            ),
        ),
    )
    lint = lint_sir_model(sir)
    assert lint["passed"] is False
    assert lint["error_count"] == 1

    container = build_container(f"sqlite:///{tmp_path / 'p2.db'}")
    proj = container.store.create_project(
        name="P2", source_plugin="powerbi", target_plugin="snowflake", source_config={}, target_config={}, owner_id="u1"
    )
    container.store.save_snapshot(
        project_id=proj["project_id"],
        model=sir,
        model_hash="h1",
        drop_ledger={"entries": []},
        artifacts={"view.sql": "SELECT 1"},
        actor="u1",
    )

    assert evaluate_bi_truth_gate(container.store, project_id=proj["project_id"])["verdict"] == "NOT_RUN"

    app = FastAPI()
    app.include_router(ops_router)
    app.include_router(governance_ext_router)
    app.include_router(drift_router)
    app.state.container = container
    app.dependency_overrides[get_actor] = lambda: RequestActor(
        user_id="u1", display_name="u1", provider="local", creds=RunCredentials(), tenant_id="default"
    )
    client = TestClient(app)

    assert client.get(f"/api/governance/bi-truth/{proj['project_id']}/gate").json()["verdict"] == "NOT_RUN"
    assert client.get(f"/api/governance/linter/{proj['project_id']}").json()["error_count"] == 1
    assert len(client.get(f"/api/governance/security/{proj['project_id']}").json()["policies"]) == 1
    bad_sched = client.post(
        "/api/drift/schedules",
        json={"project_id": proj["project_id"], "webhook_url": "http://127.0.0.1/hook"},
    )
    assert bad_sched.status_code == 400

    # Windowed BI-Truth case + explicit Verified Query injection
    wc = client.post(
        f"/api/governance/bi-truth/{proj['project_id']}/window-case",
        json={"metric_id": "m_one", "time_window": "QTD", "expected_source_value": 100.0, "expected_sql": "SELECT 100"},
    )
    assert wc.status_code == 200
    assert "[QTD]" in wc.json()["question"]
    inj = client.post(
        f"/api/governance/bi-truth/{proj['project_id']}/inject",
        json={"case_ids": [wc.json()["case_id"]]},
    )
    assert inj.status_code == 200
    assert inj.json()["injected_count"] == 1

    # Drift schedule runner updates last_run_at
    ok_sched = client.post(
        "/api/drift/schedules",
        json={"project_id": proj["project_id"], "direction": "bi_side"},
    )
    assert ok_sched.status_code == 200
    run_res = client.post(f"/api/drift/schedules/run-due?project_id={proj['project_id']}")
    assert run_res.status_code == 200
    assert run_res.json()["executed_count"] == 1
    scheds = client.get(f"/api/drift/schedules?project_id={proj['project_id']}").json()
    assert scheds[0]["last_run_at"] is not None

    # AI Impact on description change
    imp = client.post(
        "/api/governance/ai-impact",
        json={"project_id": proj["project_id"], "metric_id": "m_one", "new_description": "Updated desc"},
    )
    assert imp.status_code == 200
    assert imp.json()["description_diff"]["kind"] == "TEXT_REWORDED"

    # Cross-platform live number comparison
    from semabridge.governance.parity_and_truth import compare_deployed_projects
    from semabridge.spi import EndpointCapabilities, EndpointRole

    class _FakeDW:
        def __init__(self, pid: str, val: float) -> None:
            self.plugin_id = pid
            self.display_name = pid
            self.role = EndpointRole.DATA
            self._val = val

        def capabilities(self):
            return EndpointCapabilities()

        def build_metric_query(self, view_fqn, metric_refs, dimensions=()):
            return f"SELECT {metric_refs[0]}"

        def execute_query(self, sql, cfg, creds):
            return [{"VAL": self._val}]

    container.registry.register(_FakeDW("dw_a", 100.0))
    container.registry.register(_FakeDW("dw_b", 105.0))
    pa = container.store.create_project(name="PA", source_plugin="powerbi", target_plugin="dw_a", source_config={}, target_config={}, owner_id="u1")
    pb = container.store.create_project(name="PB", source_plugin="powerbi", target_plugin="dw_b", source_config={}, target_config={}, owner_id="u1")
    from semabridge.store.models import ProjectRow
    with container.store.session("default", "u1") as sess:
        sess.get(ProjectRow, pa["project_id"]).deployed_view_fqn = "DB.SCH.VIEW_A"
        sess.get(ProjectRow, pb["project_id"]).deployed_view_fqn = "DB.SCH.VIEW_B"
    for p in (pa, pb):
        container.store.save_snapshot(project_id=p["project_id"], model=sir, model_hash="h", drop_ledger={"entries": []}, artifacts={"v": "1"}, actor="u1")
    cc = compare_deployed_projects(
        container.store,
        left_project_id=pa["project_id"],
        right_project_id=pb["project_id"],
        actor="u1",
        registry=container.registry,
        include_live=True,
        settings=container.settings,
        actor_creds=RunCredentials(),
    )
    assert cc["comparisons"][0]["live_verdict"] == "FAIL"
    assert cc["comparisons"][0]["left_value"] == 100.0
    assert cc["comparisons"][0]["right_value"] == 105.0

    # Without deployed_view_fqn, no fabricated left_view/right_view SQL is built
    pc = container.store.create_project(name="PC", source_plugin="powerbi", target_plugin="dw_a", source_config={}, target_config={}, owner_id="u1")
    container.store.save_snapshot(project_id=pc["project_id"], model=sir, model_hash="h", drop_ledger={"entries": []}, artifacts={"v": "1"}, actor="u1")
    cc_undeployed = compare_deployed_projects(
        container.store,
        left_project_id=pc["project_id"],
        right_project_id=pb["project_id"],
        actor="u1",
        registry=container.registry,
    )
    assert cc_undeployed["left_deployed"] is False
    assert cc_undeployed["right_deployed"] is True
    assert cc_undeployed["comparisons"][0]["left_query"] == ""
    assert cc_undeployed["comparisons"][0]["reason"] == "not_deployed"

    # E7: Same SIRMetric.expr AST with different presentation/description is mathematically equivalent (not diverged)
    sir_meta_diff = sir.model_copy(
        update={
            "metrics": (
                sir.metrics[0].model_copy(
                    update={"presentation": sir.metrics[0].presentation.model_copy(update={"description": "Modified description"})}
                ),
            )
        }
    )
    pd = container.store.create_project(name="PD", source_plugin="powerbi", target_plugin="dw_b", source_config={}, target_config={}, owner_id="u1")
    container.store.save_snapshot(project_id=pd["project_id"], model=sir_meta_diff, model_hash="h2", drop_ledger={"entries": []}, artifacts={"v": "1"}, actor="u1")
    cc_ast = compare_deployed_projects(
        container.store, left_project_id=pa["project_id"], right_project_id=pd["project_id"],
        actor="u1", registry=container.registry,
    )
    assert cc_ast["equivalent_count"] == 1
    assert cc_ast["metadata_diff_count"] == 1
    assert cc_ast["comparisons"][0]["status"] == "equivalent"
    assert cc_ast["comparisons"][0]["metadata_differs"] is True

    # Merge suggestions report both project names and deployable metric counts
    from semabridge.governance.drift_and_ontology import suggest_merging_views
    merges = suggest_merging_views(container.store, user_id="u1")
    assert any({m["left_project_name"], m["right_project_name"]} == {"PA", "PC"} for m in merges)


def test_dry_run_does_not_demote_deployed_project(tmp_path) -> None:
    from semabridge.engine.readiness import record_dry_run_readiness
    from semabridge.store import ControlPlaneStore, ProjectRow

    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'ready.db'}")
    p = store.create_project(name="Dep", source_plugin="powerbi", target_plugin="snowflake", source_config={}, target_config={}, owner_id="u1")
    with store.session("default", "u1") as sess:
        row = sess.get(ProjectRow, p["project_id"])
        row.readiness_status = "deployed"
        row.deployed_view_fqn = "DB.SCH.V"
    state = record_dry_run_readiness(store, p["project_id"], "default", "u1", True, "fp-new")
    assert state == "deployed"
    reloaded = store.get_project_dict(store.require_role(p["project_id"], "u1"))
    assert reloaded["readiness_status"] == "deployed"
    assert reloaded["deployed_view_fqn"] == "DB.SCH.V"


def test_evidence_pdf_export_endpoint(tmp_path) -> None:
    container = build_container(f"sqlite:///{tmp_path / 'pdf.db'}")
    app = FastAPI()
    app.include_router(governance_ext_router)
    app.state.container = container
    app.dependency_overrides[get_actor] = lambda: RequestActor(
        user_id="u1", display_name="u1", provider="local", creds=RunCredentials(), tenant_id="default"
    )
    client = TestClient(app)
    proj = container.store.create_project(
        name="PDFProj",
        source_plugin="powerbi",
        target_plugin="snowflake",
        source_config={},
        target_config={},
        owner_id="u1",
    )
    sir = SIRModel(
        model_id="m1",
        name="M1",
        tables=(
            SIRTable(
                table_id="ds",
                source_name="ds",
                is_fact=True,
                columns=(SIRColumn(column_id="col", source_name="col", data_type=SIRDataType.FLOAT),),
            ),
        ),
        metrics=(
            SIRMetric(
                metric_id="m_one",
                source_name="One",
                home_table_id="ds",
                expr=MeasureAgg(op=AggOp.SUM, table_id="ds", expr=ColumnRef(table_id="ds", column_id="col")),
            ),
        ),
    )
    container.store.save_snapshot(
        project_id=proj["project_id"],
        model=sir,
        model_hash="h_pdf",
        drop_ledger={"entries": []},
        artifacts={"v": "1"},
        actor="u1",
    )
    res = client.get(f"/api/governance/evidence/{proj['project_id']}/export.pdf")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("application/pdf")
    assert res.content.startswith(b"%PDF-1.4")
    assert b"SemaBridge Governance Evidence Pack" in res.content
    assert b"%%EOF" in res.content


def test_ask_ai_refuses_unresolved_metric(tmp_path) -> None:
    from semabridge.governance.ask_ai import execute_semantic_ai_question
    from semabridge.sir import UnresolvedExpr

    container = build_container(f"sqlite:///{tmp_path / 'askai.db'}")
    proj = container.store.create_project(
        name="AskProj",
        source_plugin="powerbi",
        target_plugin="snowflake",
        source_config={},
        target_config={},
        owner_id="u1",
    )
    sir = SIRModel(
        model_id="m1",
        name="M1",
        tables=(
            SIRTable(
                table_id="ds",
                source_name="ds",
                is_fact=True,
                columns=(SIRColumn(column_id="col", source_name="col", data_type=SIRDataType.FLOAT),),
            ),
        ),
        metrics=(
            SIRMetric(
                metric_id="m_ok",
                source_name="OK Metric",
                home_table_id="ds",
                expr=MeasureAgg(op=AggOp.SUM, table_id="ds", expr=ColumnRef(table_id="ds", column_id="col")),
            ),
            SIRMetric(
                metric_id="empcount",
                source_name="EmpCount",
                home_table_id="ds",
                expr=UnresolvedExpr(source_dialect="dax", raw_formula="COUNTROWS(ds)", reason_code="unsupported", reason_detail="test"),
            ),
        ),
    )
    container.store.save_snapshot(
        project_id=proj["project_id"],
        model=sir,
        model_hash="h_ask",
        drop_ledger={"entries": []},
        artifacts={"v": "1"},
        actor="u1",
    )
    res = execute_semantic_ai_question(
        store=container.store,
        lifecycle=container.lifecycle,
        settings=container.settings,
        registry=container.registry,
        project_id=proj["project_id"],
        question="What is empcount?",
        allow_local_fallback=True,
        actor_id="u1",
        tenant_id="default",
        actor_creds=RunCredentials(),
    )
    assert res["answered"] is False
    assert res["execution_status"] == "refused"
    assert res["generated_sql"] == ""
    assert "unresolved" in res["explanation"].lower()


def test_generate_bi_truth_cases_uses_qualify_metric_ref(tmp_path) -> None:
    from semabridge.governance.parity_and_truth import generate_bi_truth_cases

    container = build_container(f"sqlite:///{tmp_path / 'bt.db'}")
    proj = container.store.create_project(
        name="BTProj",
        source_plugin="powerbi",
        target_plugin="snowflake",
        source_config={},
        target_config={},
        owner_id="u1",
    )
    sir = SIRModel(
        model_id="m1",
        name="M1",
        tables=(
            SIRTable(
                table_id="date",
                source_name="Date",
                is_fact=False,
                columns=(SIRColumn(column_id="d", source_name="d", data_type=SIRDataType.DATE),),
            ),
        ),
        metrics=(
            SIRMetric(
                metric_id="count_of_date",
                source_name="Count of Date",
                home_table_id="date",
                expr=MeasureAgg(op=AggOp.COUNT, table_id="date", expr=ColumnRef(table_id="date", column_id="d")),
            ),
        ),
    )
    container.store.save_snapshot(
        project_id=proj["project_id"],
        model=sir,
        model_hash="h_bt",
        drop_ledger={"entries": []},
        artifacts={"v": "1"},
        actor="u1",
    )
    from semabridge.store import ProjectRow

    with container.store.session("default") as sess:
        prow = sess.get(ProjectRow, proj["project_id"])
        prow.deployed_view_fqn = "DB.SCH.M1_VIEW"
        sess.commit()
    cases = generate_bi_truth_cases(
        container.store,
        project_id=proj["project_id"],
        actor="u1",
        source_values={"count_of_date": 10.0},
        tenant_id="default",
        registry=container.registry,
    )
    assert len(cases) == 1
    assert 'TBL_DATE."COUNT_OF_DATE"' in cases[0]["expected_sql"]


def test_deployed_status_clears_on_dropped_view_and_target_change(tmp_path, monkeypatch) -> None:
    from semabridge.engine.readiness import clear_deployed_state
    from semabridge.store import ProjectRow

    container = build_container(f"sqlite:///{tmp_path / 'dep_clear.db'}")
    app = FastAPI()
    app.include_router(drift_router)
    app.state.container = container
    app.dependency_overrides[get_actor] = lambda: RequestActor(
        user_id="u1", display_name="u1", provider="local", creds=RunCredentials(), tenant_id="default"
    )
    client = TestClient(app)

    proj = container.store.create_project(
        name="DepClear",
        source_plugin="powerbi",
        target_plugin="snowflake",
        source_config={},
        target_config={"database": "DB", "schema": "SCH"},
        owner_id="u1",
    )
    with container.store.session("default", "u1") as sess:
        row = sess.get(ProjectRow, proj["project_id"])
        row.readiness_status = "deployed"
        row.deployed_view_fqn = "DB.SCH.MY_VIEW"

    # Simulate warehouse view dropped -> data_side drift raises "does not exist"
    import semabridge.engine.model_build as mb

    def _missing_view(*args, **kwargs):
        raise RuntimeError("002003 (42S02): Semantic view 'DB.SCH.MY_VIEW' does not exist")

    monkeypatch.setattr(mb, "build_comparable_model", _missing_view)
    res = client.post("/api/drift/check", json={"project_id": proj["project_id"], "direction": "data_side"})
    assert res.status_code == 400
    after_drop = container.store.get_project_dict(container.store.require_role(proj["project_id"], "u1"))
    assert after_drop["readiness_status"] != "deployed"
    assert after_drop["deployed_view_fqn"] == ""

    # Re-mark deployed then change target config -> clears deployed_view_fqn and demotes
    with container.store.session("default", "u1") as sess:
        row = sess.get(ProjectRow, proj["project_id"])
        row.readiness_status = "deployed"
        row.deployed_view_fqn = "DB.SCH.MY_VIEW"
    updated = container.lifecycle.update_project(
        proj["project_id"],
        name="DepClear",
        description="",
        source_plugin="powerbi",
        target_plugin="snowflake",
        source_account_id="",
        target_account_id="",
        source_model_key="depclear",
        source_config={},
        target_config={"database": "DB", "schema": "NEW_SCH"},
        actor="u1",
        tenant_id="default",
    )
    assert updated["readiness_status"] == "draft"
    assert updated["deployed_view_fqn"] == ""
    _ = clear_deployed_state


def test_drift_schedule_runner_executes_without_human_action(tmp_path, monkeypatch) -> None:
    import time
    from semabridge.api.background import background_lifespan

    container = build_container(f"sqlite:///{tmp_path / 'drift_bg.db'}")
    proj = container.store.create_project(
        name="AutoDrift",
        source_plugin="powerbi",
        target_plugin="snowflake",
        source_config={"pbix_path": "Examples/powerbi/Employee Hiring and History.pbix"},
        target_config={"database": "DB", "schema": "SCH"},
        owner_id="u1",
    )
    sir = SIRModel(
        model_id="m1",
        name="M1",
        tables=(
            SIRTable(
                table_id="ds",
                source_name="ds",
                is_fact=True,
                columns=(SIRColumn(column_id="col", source_name="col", data_type=SIRDataType.FLOAT),),
            ),
        ),
        metrics=(
            SIRMetric(
                metric_id="m_one",
                source_name="One",
                home_table_id="ds",
                expr=MeasureAgg(op=AggOp.SUM, table_id="ds", expr=ColumnRef(table_id="ds", column_id="col")),
            ),
        ),
    )
    container.store.save_snapshot(
        project_id=proj["project_id"],
        model=sir,
        model_hash="h_bg",
        drop_ledger={"entries": []},
        artifacts={"v": "1"},
        actor="u1",
    )
    container.lifecycle.save_drift_schedule(
        project_id=proj["project_id"],
        cron_expr="* * * * *",
        direction="bi_side",
        tenant_id="default",
    )

    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("SEMABRIDGE_DRIFT_INTERVAL_SECONDS", "0.1")

    app = FastAPI(lifespan=background_lifespan)
    app.include_router(drift_router)
    app.state.container = container
    app.dependency_overrides[get_actor] = lambda: RequestActor(
        user_id="u1", display_name="u1", provider="local", creds=RunCredentials(), tenant_id="default"
    )
    with TestClient(app) as client:
        # Wait briefly with NO manual /run-due call
        for _ in range(80):
            scheds = client.get(f"/api/drift/schedules?project_id={proj['project_id']}").json()
            if scheds and scheds[0]["last_run_at"] is not None:
                break
            time.sleep(0.1)
        scheds = client.get(f"/api/drift/schedules?project_id={proj['project_id']}").json()
        events = client.get(f"/api/drift/events?project_id={proj['project_id']}").json()
        assert scheds[0]["last_run_at"] is not None
        assert len(events) >= 1


def test_blast_radius_ai_consumer_lookup_and_unknown_fallback() -> None:
    from semabridge.governance.blast_radius import simulate_blast_radius

    tbl = SIRTable(
        table_id="fact",
        source_name="Fact",
        is_fact=True,
        columns=(SIRColumn(column_id="amt", source_name="Amt", data_type=SIRDataType.FLOAT),),
    )
    m1 = SIRMetric(
        metric_id="m_one",
        source_name="Total Amt",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="amt")),
    )
    sir = SIRModel(model_id="m", name="M", tables=(tbl,), metrics=(m1,))

    class _UnknownPlugin:
        def list_ai_consumers(self, view_fqn, config, creds=None):
            return None

    class _KnownPlugin:
        def list_ai_consumers(self, view_fqn, config, creds=None):
            return [{"name": "Genie Space (Sales)", "consumer_type": "genie_space", "detail": "Uses view"}]

    r_unknown = simulate_blast_radius(
        sir,
        object_type="metric",
        target_id="m_one",
        project_target_plugin="databricks",
        target_config={"genie_space_id": "sp-123"},
        deployed_view_fqn="main.sch.v",
        target_plugin_obj=_UnknownPlugin(),
    )
    assert all(c.consumer_type != "genie_space" for c in r_unknown.impacted_consumers)
    assert any(c.impact_level == "unknown" for c in r_unknown.unresolved_consumers)

    r_known = simulate_blast_radius(
        sir,
        object_type="metric",
        target_id="m_one",
        project_target_plugin="databricks",
        deployed_view_fqn="main.sch.v",
        target_plugin_obj=_KnownPlugin(),
    )
    assert any(c.name == "Genie Space (Sales)" and c.impact_level == "transitive" for c in r_known.impacted_consumers)


def test_golden_dataset_capture_pin_and_compare(tmp_path) -> None:
    from semabridge.governance.golden_dataset import compare_golden_dataset

    container = build_container(f"sqlite:///{tmp_path / 'golden.db'}")
    app = FastAPI()
    app.include_router(governance_ext_router)
    app.state.container = container
    app.dependency_overrides[get_actor] = lambda: RequestActor(
        user_id="u1", display_name="u1", provider="local", creds=RunCredentials(), tenant_id="default"
    )
    client = TestClient(app)

    proj = container.store.create_project(
        name="GoldenProj",
        source_plugin="powerbi",
        target_plugin="snowflake",
        source_config={},
        target_config={"database": "DB", "schema": "SCH"},
        owner_id="u1",
    )
    sir = SIRModel(
        model_id="m1",
        name="M1",
        tables=(
            SIRTable(
                table_id="fact",
                source_name="Fact",
                is_fact=True,
                columns=(
                    SIRColumn(column_id="region", source_name="Region", data_type=SIRDataType.STRING),
                    SIRColumn(column_id="amt", source_name="Amt", data_type=SIRDataType.FLOAT),
                ),
            ),
        ),
        metrics=(
            SIRMetric(
                metric_id="total_amt",
                source_name="Total Amt",
                home_table_id="fact",
                expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="amt")),
            ),
        ),
    )
    container.store.save_snapshot(
        project_id=proj["project_id"],
        model=sir,
        model_hash="h_gd_1",
        drop_ledger={"entries": []},
        artifacts={"v": "1"},
        actor="u1",
    )

    cap = client.post(
        f"/api/governance/golden-dataset/{proj['project_id']}/capture",
        json={
            "metric_id": "total_amt",
            "dimension_key": "fact.Region",
            "raw_content": "Region,Total Amt\nNorth,100.0\nSouth,250.5\n",
        },
    )
    assert cap.status_code == 200
    gd = cap.json()
    assert gd["version"] == 1
    assert gd["snapshot_hash"] == "h_gd_1"
    assert gd["total_rows"] == 2

    listed = client.get(f"/api/governance/golden-dataset/{proj['project_id']}").json()
    assert len(listed) == 1

    from semabridge.store import ProjectRow

    with container.store.session("default") as sess:
        prow = sess.get(ProjectRow, proj["project_id"])
        prow.deployed_view_fqn = "DB.SCH.GD_VIEW"
        sess.commit()
    # Compare against matching live executor
    res_pass = compare_golden_dataset(
        container.store,
        container.settings,
        container.registry,
        project_id=proj["project_id"],
        dataset_id=gd["dataset_id"],
        actor="u1",
        target_executor=lambda sql: [{"REGION": "North", "TOTAL_AMT": 100.0}, {"REGION": "South", "TOTAL_AMT": 250.5}],
    )
    assert res_pass["verdict"] == "PASS"
    assert res_pass["matched_rows"] == 2
    assert "SEMANTIC_VIEW" in res_pass["executed_sql"]

    # Compare against mismatched live executor
    res_fail = compare_golden_dataset(
        container.store,
        container.settings,
        container.registry,
        project_id=proj["project_id"],
        dataset_id=gd["dataset_id"],
        actor="u1",
        target_executor=lambda sql: [{"REGION": "North", "TOTAL_AMT": 999.0}, {"REGION": "South", "TOTAL_AMT": 250.5}],
    )
    assert res_fail["verdict"] == "FAIL"
    assert res_fail["mismatched_rows"] == 1


def test_blast_radius_excludes_seed_metric_from_consumers() -> None:
    from semabridge.governance.blast_radius import simulate_blast_radius
    from semabridge.sir import MetricConst, MetricOp, MetricRef
    from semabridge.sir.types import MetricBinaryOperator

    tbl = SIRTable(
        table_id="fact",
        source_name="Fact",
        is_fact=True,
        columns=(SIRColumn(column_id="amt", source_name="Amt", data_type=SIRDataType.FLOAT),),
    )
    m_lonely = SIRMetric(
        metric_id="m_lonely",
        source_name="Lonely Metric",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="amt")),
    )
    m_base = SIRMetric(
        metric_id="m_base",
        source_name="Base Metric",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id="amt")),
    )
    m_derived = SIRMetric(
        metric_id="m_derived",
        source_name="Derived Metric",
        home_table_id="fact",
        expr=MetricOp(
            op=MetricBinaryOperator.MUL,
            left=MetricRef(metric_id="m_base"),
            right=MetricConst(value=2.0),
        ),
    )
    sir = SIRModel(model_id="m", name="BR", tables=(tbl,), metrics=(m_lonely, m_base, m_derived))

    res_lonely = simulate_blast_radius(sir, target_id="m_lonely", object_type="metric")
    assert res_lonely.severity == "safe"
    assert len(res_lonely.impacted_consumers) == 0

    res_base = simulate_blast_radius(sir, target_id="m_base", object_type="metric")
    assert res_base.severity == "moderate"
    assert len(res_base.impacted_consumers) == 1
    assert res_base.impacted_consumers[0].name == "Derived Metric"


def test_ask_ai_stale_000904_explanation_and_verified_query_refuses_failed_sql(tmp_path, monkeypatch) -> None:
    from semabridge.governance.ask_ai import execute_semantic_ai_question
    from semabridge.store import ProjectRow

    container = build_container(f"sqlite:///{tmp_path / 'ask_stale.db'}")
    proj = container.store.create_project(
        name="AskStale", source_plugin="powerbi", target_plugin="snowflake",
        source_config={}, target_config={"database": "DB", "schema": "SCH"}, owner_id="u1",
    )
    tbl = SIRTable(
        table_id="bu", source_name="BU", is_fact=True,
        columns=(SIRColumn(column_id="bu", source_name="BU", data_type=SIRDataType.STRING),),
    )
    m1 = SIRMetric(
        metric_id="count_of_bu", source_name="Count of BU", home_table_id="bu",
        expr=MeasureAgg(op=AggOp.COUNT, table_id="bu", expr=ColumnRef(table_id="bu", column_id="bu")),
    )
    sir = SIRModel(model_id="m", name="AskStale", tables=(tbl,), metrics=(m1,))
    container.store.save_snapshot(
        project_id=proj["project_id"], model=sir, model_hash="h1",
        drop_ledger={"entries": []}, artifacts={"v.sql": "SELECT 1"}, actor="u1",
    )
    with container.store.session("default", "u1") as sess:
        row = sess.get(ProjectRow, proj["project_id"])
        row.readiness_status = "deployed"
        row.deployed_view_fqn = "DB.SCH.ASKSTALE_SEMANTIC_VIEW"

    sf_plugin = container.registry.get("snowflake")
    monkeypatch.setattr(
        sf_plugin, "execute_query",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("000904 (42000): invalid identifier 'BU.BU_BU'")),
    )
    res = execute_semantic_ai_question(
        store=container.store,
        lifecycle=container.lifecycle,
        settings=container.settings,
        registry=container.registry,
        project_id=proj["project_id"],
        question="What is Count of BU?",
        allow_local_fallback=True,
        actor_id="u1",
        tenant_id="default",
        actor_creds=RunCredentials(),
    )
    assert res["execution_status"] == "error"
    assert "000904" in res["explanation"]
    assert "OAuth" not in res["explanation"]
    after = container.store.get_project_dict(container.store.require_role(proj["project_id"], "u1"))
    assert after["readiness_status"] != "deployed"
    assert after["deployed_view_fqn"] == ""

    app = FastAPI()
    app.include_router(drift_router)
    app.state.container = container
    app.dependency_overrides[get_actor] = lambda: RequestActor(
        user_id="u1", display_name="u1", provider="local", creds=RunCredentials(), tenant_id="default"
    )
    client = TestClient(app)
    bad_save = client.post("/api/ai/verified-queries", json={
        "project_id": proj["project_id"],
        "question": "What is Count of BU?",
        "sql_text": res["generated_sql"],
        "execution_status": "error",
        "execution_error": res["execution_error"],
    })
    assert bad_save.status_code == 400

    # Once deployed_view_fqn was cleared, Ask AI must not execute live SQL against an unqualified draft view
    res_undeployed = execute_semantic_ai_question(
        store=container.store,
        lifecycle=container.lifecycle,
        settings=container.settings,
        registry=container.registry,
        project_id=proj["project_id"],
        question="What is Count of BU?",
        allow_local_fallback=True,
        actor_id="u1",
        tenant_id="default",
        actor_creds=RunCredentials(),
    )
    assert res_undeployed["execution_status"] == "not_deployed"
    assert "not deployed" in res_undeployed["explanation"].lower()

    # F8: generate_bi_truth_cases replaces prior cases by default, and clear_bi_truth_cases deletes all
    from semabridge.governance.parity_and_truth import clear_bi_truth_cases, generate_bi_truth_cases
    first = generate_bi_truth_cases(container.store, project_id=proj["project_id"], actor="u1", registry=container.registry)
    second = generate_bi_truth_cases(container.store, project_id=proj["project_id"], actor="u1", registry=container.registry)
    assert len(first) == len(second) == 1
    cleared = clear_bi_truth_cases(container.store, project_id=proj["project_id"], actor="u1")
    assert cleared["deleted_count"] == 1
