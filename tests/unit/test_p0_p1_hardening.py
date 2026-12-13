"""Comprehensive P0 Correctness, P0 Security, P1 Reliability & Golden SQL Test Suite."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from semabridge.advisor.models import WorkspaceAssessment, WorkspaceSummary
from semabridge.advisor.store import AdvisorStore
from semabridge.api.app import create_app
from semabridge.endpoints.data.databricks.genie import precheck_genie_space
from semabridge.endpoints.data.snowflake.compiler import compile_snowflake_plan
from semabridge.engine.worker import sweep_stale_runs
from semabridge.formula import FormulaToSirCompiler
from semabridge.formula.parser import DaxSyntaxError, tokenize_dax
from semabridge.formula.scalar import resolve_table
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ContextModifier,
    GrainLockedAgg,
    Literal,
    MeasureAgg,
    RelationshipScope,
    SIRColumn,
    SIRDataType,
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
    UnresolvedExpr,
)
from semabridge.spi import RunCredentials
from semabridge.sql_ast import SIRRenderError, SqlAstRenderer, SqlDialect
from semabridge.store import ControlPlaneStore, RunJobRow, SecretVault
from semabridge.store.vault import VaultDecryptionError


def _mini_model() -> SIRModel:
    return SIRModel(
        model_id="golden_sales",
        name="Golden Sales",
        tables=[
            SIRTable(
                table_id="sales",
                source_name="Sales",
                is_fact=True,
                columns=[
                    SIRColumn(column_id="amount", source_name="Amount", data_type=SIRDataType.DECIMAL),
                    SIRColumn(column_id="status", source_name="Status", data_type=SIRDataType.STRING),
                    SIRColumn(column_id="order_date", source_name="Order Date", data_type=SIRDataType.DATE),
                ],
            )
        ],
        metrics=[
            SIRMetric(
                metric_id="total_sales",
                source_name="Total Sales",
                home_table_id="sales",
                expr=MeasureAgg(op=AggOp.SUM, table_id="sales", expr=ColumnRef(table_id="sales", column_id="amount")),
                presentation=SIRPresentation(label="Total Sales", synonyms=("O'Brien's Rev",)),
            )
        ],
    )


def test_strict_tokenizer_and_table_resolution() -> None:
    with pytest.raises(DaxSyntaxError):
        tokenize_dax("SUM(Sales[Amount]) ; DROP TABLE")
    model = _mini_model()
    tmap = {"sales": model.tables[0]}
    with pytest.raises(ValueError, match="Unknown table"):
        resolve_table(tmap, "NonExistentTable", "sales")


def test_rankx_and_rolling_max_guess_are_rejected_as_unresolved() -> None:
    model = _mini_model()
    comp = FormulaToSirCompiler({"sales": model.tables[0]}, (), {"total sales": "total_sales"})
    r1 = comp.compile_measure("RANKX(ALL(Sales), [Total Sales])", "sales")
    assert isinstance(r1, UnresolvedExpr)
    r2 = comp.compile_measure(
        "CALCULATE(SUM(Sales[Amount]), FILTER(Sales, Sales[Order Date] >= MAX(Sales[Order Date]) - 30))",
        "sales",
    )
    assert isinstance(r2, UnresolvedExpr)


def test_renderer_raises_on_lossy_nodes_and_overrides_calculate_filters() -> None:
    model = _mini_model()
    r = SqlAstRenderer(SqlDialect.SNOWFLAKE, model=model)
    base = model.metrics[0].expr

    with pytest.raises(SIRRenderError):
        SqlAstRenderer(SqlDialect.DUCKDB, model=model).render_metric(ContextModifier(metric=base, clear_tables=("sales",)))
    with pytest.raises(SIRRenderError):
        r.render_metric(ContextModifier(metric=base, keep_columns=(ColumnRef(table_id="sales", column_id="status"),)))
    with pytest.raises(SIRRenderError):
        r.render_metric(RelationshipScope(metric=base, join_id="inactive_j"))
    with pytest.raises(SIRRenderError):
        r.render_metric(GrainLockedAgg(inner_metric=base, grain_dimensions=(ColumnRef(table_id="sales", column_id="status"),), outer_agg=AggOp.AVG))
    with pytest.raises(SIRRenderError):
        r.render_metric(TimeShift(metric=base, window=TimeWindowKind.YTD, date_column=ColumnRef(table_id="sales", column_id="order_date"), fiscal_year_end_month=3))

    # CALCULATE filter override must replace same-column outer filter, not AND them
    outer_f = ScalarOp(op=ScalarBinaryOperator.EQ, left=ColumnRef(table_id="sales", column_id="status"), right=Literal(value="Won", data_type=SIRDataType.STRING))
    inner_f = ScalarOp(op=ScalarBinaryOperator.EQ, left=ColumnRef(table_id="sales", column_id="status"), right=Literal(value="Pending", data_type=SIRDataType.STRING))
    # A DAX boolean filter is FILTER(ALL(col), pred): its column is cleared and re-filtered.
    status = ColumnRef(table_id="sales", column_id="status")
    sql = r.render_metric(ContextModifier(metric=base, add_filters=(inner_f,), clear_columns=(status,)), active_filters=(outer_f,))
    assert "'Pending'" in sql
    assert "'Won'" not in sql

    # Unanchored YTD / PY and SemiAdditive must raise SIRRenderError (never silently emit d <= d or MAX_BY)
    with pytest.raises(SIRRenderError):
        r.render_metric(TimeShift(metric=base, window=TimeWindowKind.YTD, date_column=ColumnRef(table_id="sales", column_id="order_date")))
    with pytest.raises(SIRRenderError):
        r.render_metric(TimeShift(metric=base, window=TimeWindowKind.PRIOR_YEAR, date_column=ColumnRef(table_id="sales", column_id="order_date"), offset=-1))
    with pytest.raises(SIRRenderError):
        r.render_metric(SemiAdditive(metric=base, time_column=ColumnRef(table_id="sales", column_id="order_date"), mode=SemiAdditiveMode.LAST_NON_BLANK))


def test_snowflake_opt_in_stubs_and_safe_synonym_escaping() -> None:
    model = _mini_model()
    cfg = {"database": "FIN", "schema": "GOLD", "staging_schema": "STG"}
    plan_off = compile_snowflake_plan(model, cfg)
    assert not any("CREATE TABLE IF NOT EXISTS" in s.sql for s in plan_off.statements)
    assert "'O''Brien''s Rev'" in plan_off.artifacts["semantic_view.sql"]

    plan_on = compile_snowflake_plan(model, {**cfg, "create_stub_tables": True})
    assert any("CREATE TABLE IF NOT EXISTS" in s.sql for s in plan_on.statements)


def test_security_prod_auth_easyauth_and_advisor_tenant_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(database_url=f"sqlite:///{tmp_path / 'sec.db'}")
    client = TestClient(app)

    monkeypatch.setenv("SEMABRIDGE_ENV", "production")
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "0")
    assert client.get("/api/projects").status_code == 401

    # Forged x-ms-client-principal MUST be rejected when EasyAuth proxy is not enabled
    principal = base64.b64encode(json.dumps({"userDetails": "alice@corp.com", "claims": [{"typ": "tid", "val": "t_corp"}]}).encode()).decode()
    assert client.get("/api/projects", headers={"x-ms-client-principal": principal}).status_code == 401

    # Forged unsigned JWT MUST be rejected
    fake_h = base64.urlsafe_b64encode(json.dumps({"alg": "HS256"}).encode()).rstrip(b"=").decode()
    fake_p = base64.urlsafe_b64encode(json.dumps({"sub": "hacker", "tid": "t_corp", "exp": time.time() + 300}).encode()).rstrip(b"=").decode()
    assert client.get("/api/projects", headers={"Authorization": f"Bearer {fake_h}.{fake_p}.forgedsig"}).status_code == 401

    # Valid EasyAuth when WEBSITE_AUTH_ENABLED=true succeeds
    monkeypatch.setenv("WEBSITE_AUTH_ENABLED", "true")
    assert client.get("/api/projects", headers={"x-ms-client-principal": principal}).status_code == 200
    monkeypatch.delenv("WEBSITE_AUTH_ENABLED")

    # Valid signed HS256 JWT succeeds
    monkeypatch.setenv("SEMABRIDGE_JWT_SECRET", "super-secret-signing-key")
    sig = base64.urlsafe_b64encode(hmac.new(b"super-secret-signing-key", f"{fake_h}.{fake_p}".encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    assert client.get("/api/projects", headers={"Authorization": f"Bearer {fake_h}.{fake_p}.{sig}"}).status_code == 200

    # Upload path traversal via forged tenant_id stays strictly inside uploads/
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    up = client.post("/api/uploads", files={"file": ("m.pbix", b"abc")}, headers={"x-semabridge-tenant": "../../etc"})
    assert up.status_code == 200
    assert "uploads" in up.json()["path"] and ".." not in up.json()["path"]

    # Advisor tenant isolation
    astore = AdvisorStore(ControlPlaneStore(f"sqlite:///{tmp_path / 'advisor.db'}"))
    a1 = WorkspaceAssessment(
        assessment_id="a1",
        created_at="2026-12-09T00:00:00Z",
        workspace_id="ws1",
        workspace_name="Sales WS",
        source_platform="fabric",
        target_platform="databricks",
        target_database="main",
        target_schema="gold",
        summary=WorkspaceSummary(),
        models=[],
    )
    astore.save(a1, tenant_id="tenant_a")
    assert astore.get("a1", tenant_id="tenant_a") is not None
    assert astore.get("a1", tenant_id="tenant_b") is None
    assert len(astore.list_all(tenant_id="tenant_b")) == 0


def test_vault_fails_loudly_on_wrong_key_and_stale_run_sweeper(tmp_path: Path) -> None:
    v1 = SecretVault(explicit_key=Fernet.generate_key().decode())
    v2 = SecretVault(explicit_key=Fernet.generate_key().decode())
    ct = v1.encrypt_dict({"token": "secret123"})
    assert v1.decrypt_dict(ct) == {"token": "secret123"}
    with pytest.raises(VaultDecryptionError):
        v2.decrypt_dict(ct)

    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'runs.db'}")
    with store.session("tenant_beta") as sess:
        sess.add(
            RunJobRow(
                run_id="run-stale-1",
                tenant_id="tenant_beta",
                project_id="p1",
                run_kind="sync",
                status="running",
                heartbeat_at=datetime.now(timezone.utc) - timedelta(minutes=20),
            )
        )
    # Multi-tenant stale sweeper must sweep non-"default" tenants too
    assert sweep_stale_runs(store, stale_seconds=600) == 1


def test_genie_precheck_paginates_next_page_token() -> None:
    model = _mini_model()
    pages = [
        SimpleNamespace(status_code=200, text="{}", json=lambda: {"spaces": [{"space_id": "s1", "title": "Other"}], "next_page_token": "tok2"}),
        SimpleNamespace(status_code=200, text="{}", json=lambda: {"spaces": [{"space_id": "s2", "title": "Golden Sales", "description": f"semabridge:project={model.model_id}"}]}),
    ]
    with patch("semabridge.endpoints.data.databricks.genie.httpx.get", side_effect=pages):
        res = precheck_genie_space(model, "main.gold.mv", {"host": "adb.net", "warehouse_id": "wh1"}, RunCredentials(access_token="dapi-x"))
    assert res["ready"] is True
    assert res["action"] == "update"
    assert res["existing_space_id"] == "s2"


def test_azure_header_forgery_pbix_containment_and_inline_run_no_double_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from semabridge.endpoints.bi.powerbi_fabric.plugin import PowerBIEndpointPlugin
    from semabridge.platform.runtime import extract_host_identity

    # 1. Forged Azure headers with idp='*' MUST be rejected when EasyAuth proxy is not enabled
    monkeypatch.setenv("SEMABRIDGE_DEPLOYMENT_PROFILE", "azure")
    monkeypatch.setenv("SEMABRIDGE_PLATFORM_AUTH", "1")
    monkeypatch.delenv("WEBSITE_AUTH_ENABLED", raising=False)
    monkeypatch.delenv("SEMABRIDGE_TRUST_EASYAUTH", raising=False)
    forged = {"x-ms-client-principal-name": "evil@x.com", "x-ms-client-principal-idp": "*"}
    assert extract_host_identity(forged) is None

    # Even with EasyAuth enabled, idp='*' is sanitized and never becomes '*'
    monkeypatch.setenv("WEBSITE_AUTH_ENABLED", "true")
    ident = extract_host_identity(forged)
    assert ident is not None and ident.tenant_id != "*"

    # 2. pbix_path blocks reading arbitrary host files or another tenant's uploads
    pbi = PowerBIEndpointPlugin()
    with pytest.raises(PermissionError):
        pbi.extract_to_sir({"pbix_path": "/etc/passwd"}, RunCredentials())
    with pytest.raises(PermissionError):
        pbi.extract_to_sir({"pbix_path": ".semabridge_runtime/uploads/other_tenant/secret.pbix", "_tenant_id": "tenant_a"}, RunCredentials())

    # 3. Inline run marks job 'running' immediately so a worker cannot double-claim it
    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'dbl.db'}")
    from semabridge.endpoints.bootstrap import register_builtin_endpoints
    from semabridge.engine import SyncEngine
    reg = register_builtin_endpoints()
    proj = store.create_project(name="P", source_plugin="powerbi", target_plugin="snowflake", source_config={}, target_config={})
    eng = SyncEngine(store=store, registry=reg)
    job = eng.enqueue_run(project_id=proj["project_id"], run_kind="dry_run", initial_status="running", worker_id="inline-http")
    assert job["status"] == "running"
    assert eng.claim_and_execute_next_job(worker_id="bg-worker") is None
