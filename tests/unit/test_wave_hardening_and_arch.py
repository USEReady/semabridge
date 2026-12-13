"""Regression suite covering all 14 wave security, architecture, and pre-existing hardening items."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import httpx
import pytest
from fastapi.testclient import TestClient

from semabridge.api.app import create_app
from semabridge.endpoints.bi.powerbi_fabric.m_source import m_transform_steps
from semabridge.endpoints.data.core.query_result import QueryResult as CoreQueryResult
from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin
from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.engine.worker import queue_host_credentials
from semabridge.governance.truth_suite import _finite, evaluate_bi_truth_suite
from semabridge.governance.live_results import cached_execute
from semabridge.governance.webhooks import UnsafeWebhookError, post_webhook, validate_webhook_url
from semabridge.sir import (
    AggOp,
    ColumnRef,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRPresentation,
    SIRTable,
    SynonymOrigin,
    compute_merkle_snapshot,
)
from semabridge.spi import CompiledPlanProtocol, QueryResult, RunCredentials, bound_config
from semabridge.store import ControlPlaneStore


def _headers(user: str = "alice", tenant: str = "acme") -> Dict[str, str]:
    return {"x-semabridge-user": user, "x-semabridge-tenant": tenant}


def test_discover_endpoint_blocks_credential_redirect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    app = create_app(database_url=f"sqlite:///{tmp_path / 'redir.db'}")
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post(
            "/api/endpoints/snowflake/discover",
            headers=_headers(),
            json={"resource_kind": "databases", "config": {"host": "evil.attacker.example"}},
        )
        assert resp.status_code == 400
        assert "host" in resp.json()["detail"]

    cfg = bound_config({"host": "real.example"}, {"endpoint_url": "evil.example", "database": "DB"}, "acme")
    assert cfg["host"] == "real.example"
    assert "endpoint_url" not in cfg
    assert cfg["_tenant_id"] == "acme"


def test_queued_runs_never_use_app_identity_on_any_profile() -> None:
    for profile in ("local", "azure", "snowflake_native", "databricks_app"):
        assert queue_host_credentials({"SEMABRIDGE_DEPLOYMENT_PROFILE": profile, "DATABRICKS_TOKEN": "tok"}) is None


def test_bi_truth_rejects_booleans_and_bad_tolerance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _finite(True) is None
    assert _finite(False) is None
    assert _finite(42.5) == 42.5

    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'bt.db'}")
    pid = store.create_project(
        name="P", source_plugin="powerbi", target_plugin="snowflake",
        source_config={}, target_config={}, owner_id="alice", tenant_id="acme",
    )["project_id"]
    with pytest.raises(ValueError, match="rel_tolerance"):
        evaluate_bi_truth_suite(store, project_id=pid, actor="alice", rel_tolerance=True, tenant_id="acme")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="rel_tolerance"):
        evaluate_bi_truth_suite(store, project_id=pid, actor="alice", rel_tolerance=1.5, tenant_id="acme")

    monkeypatch.setenv("SEMABRIDGE_DEV_AUTH", "1")
    monkeypatch.setenv("SEMABRIDGE_SWEEP_INTERVAL_SECONDS", "0")
    app = create_app(database_url=f"sqlite:///{tmp_path / 'bt_api.db'}")
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.put(
            "/api/governance/bi-truth/proj-1/cases/tc-1",
            headers=_headers(),
            json={"expected_source_value": True},
        )
        assert r.status_code == 422


def test_webhook_blocks_nat64_and_ignores_env_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_dns(host: str, port: int, *args: Any, **kwargs: Any) -> List[Any]:
        mapping = {
            "nat64.evil.com": ["64:ff9b::169.254.169.254"],
            "hooks.example.com": ["93.184.216.34"],
        }
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in mapping[host]]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)
    monkeypatch.delenv("SEMABRIDGE_WEBHOOK_ALLOWED_HOSTS", raising=False)
    with pytest.raises(UnsafeWebhookError):
        validate_webhook_url("https://nat64.evil.com/hook")

    # Even with HTTPS_PROXY set in env, post_webhook uses trust_env=False and hits pinned IP directly
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    seen_hosts: List[str] = []
    transport = httpx.MockTransport(lambda req: (seen_hosts.append(req.url.host), httpx.Response(200))[1])
    assert post_webhook("https://hooks.example.com/ok", {"ok": True}, transport=transport) is True
    assert seen_hosts == ["93.184.216.34"]


def test_power_query_m_comments_strings_and_passthrough_select_star() -> None:
    passthrough = (
        'let Source = Value.NativeQuery(Snowflake.Databases("acct", "WH"){[Name="DB"]}[Data], '
        '"SELECT * FROM ""SCH"".""FACT""", null, [EnableFolding=true]) in Source'
    )
    assert m_transform_steps(passthrough) == []

    comment_and_string = (
        'let Source = Snowflake.Databases("acct", "WH"), // Table.SelectRows(T, each [A] > 0)\n'
        'T = Source{[Name="FACT",Kind="Table"]}[Data], '
        'R = Table.RenameColumns(T, {{"A)", "Table.SelectRows(X)"}}) in R'
    )
    assert m_transform_steps(comment_and_string) == []

    real_filter = (
        'let Source = Snowflake.Databases("acct", "WH"), '
        'T = Source{[Name="FACT",Kind="Table"]}[Data], '
        'F = Table.SelectRows /* filter */ (T, each [Status] = "Open") in F'
    )
    assert m_transform_steps(real_filter) == ["Table.SelectRows"]


def test_single_query_result_class_preserves_truncation_flag() -> None:
    assert CoreQueryResult is QueryResult

    class _TruncatingPlugin:
        def execute_query(self, sql: str, cfg: Mapping[str, Any], creds: RunCredentials) -> Optional[QueryResult]:
            return QueryResult(rows=({"rev": 100.0},), truncated=True, row_limit=1)

    res, from_cache, _ = cached_execute(
        _TruncatingPlugin(), "SELECT 1", {}, RunCredentials(), cache_scope=("proj-trunc", "h1"), refresh=True
    )
    assert res is not None and res.truncated is True and res.row_limit == 1 and from_cache is False
    res2, from_cache2, _ = cached_execute(
        _TruncatingPlugin(), "SELECT 1", {}, RunCredentials(), cache_scope=("proj-trunc", "h1"), refresh=False
    )
    assert res2 is not None and res2.truncated is True and from_cache2 is True


def test_deployed_names_partial_active_names_and_deep_immutability() -> None:
    sales = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(SIRColumn(column_id="amt", source_name="Amt", data_type=SIRDataType.DECIMAL),),
    )
    agg = MeasureAgg(op=AggOp.SUM, table_id="sales", expr=ColumnRef(table_id="sales", column_id="amt"))
    model = SIRModel(
        model_id="shop",
        name="Shop",
        source_kind="powerbi",
        tables=(sales,),
        metrics=(
            SIRMetric(
                metric_id="rev",
                source_name="Revenue",
                home_table_id="sales",
                expr=agg,
                presentation=SIRPresentation(label="Revenue", synonym_origins={"Rev": SynonymOrigin.AUTHORED}),
            ),
            SIRMetric(metric_id="new_kpi", source_name="New KPI", home_table_id="sales", expr=agg),
        ),
    )

    # Deep IR immutability: nested mapping fields reject mutation
    with pytest.raises(TypeError):
        model.metrics[0].presentation.synonym_origins["hack"] = SynonymOrigin.AUTHORED  # type: ignore[index]
    snap = compute_merkle_snapshot(model)
    with pytest.raises(TypeError):
        snap.table_hashes["sales"] = "tampered"  # type: ignore[index]
    # Round-trip JSON serialization still preserves synonym_origins cleanly
    roundtripped = SIRModel.model_validate_json(model.model_dump_json())
    assert roundtripped.metrics[0].presentation.synonym_origins["Rev"] == SynonymOrigin.AUTHORED

    # Partial active_names keeps recorded name AND plans newly added metric without collision
    sf_names = SnowflakeEndpointPlugin().deployed_names(model, {"database": "DB", "schema": "SCH"}, {"rev": "NET_REV"})
    assert sf_names.metric_refs["rev"].endswith('"NET_REV"')
    assert sf_names.metric_refs["new_kpi"].endswith('"NEW_KPI"')
    with pytest.raises(TypeError):
        sf_names.metric_refs["rev"] = "MUTATED"  # type: ignore[index]

    dbx_plugin = DatabricksEndpointPlugin()
    dbx_names = dbx_plugin.deployed_names(model, {"catalog": "main", "schema": "gold"}, {"rev": "net_rev"})
    assert dbx_names.metric_refs["rev"] == "net_rev"
    assert dbx_names.metric_refs["new_kpi"] == "new_kpi"

    # Compiled plan conforms to typed CompiledPlanProtocol
    plan = dbx_plugin.compile_artifacts(model, {"catalog": "main", "schema": "gold", "staging_schema": "stg"})
    assert isinstance(plan, CompiledPlanProtocol)

