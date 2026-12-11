"""Unit tests for shared Sync/Drift transform chain and bi_side vs data_side branching."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from fastapi import FastAPI
from fastapi.testclient import TestClient

from semabridge.api.deps import RequestActor, build_container, get_actor
from semabridge.api.routers.drift_history_router import router as drift_router
from semabridge.engine.model_build import build_comparable_model
from semabridge.governance import detect_and_alert_drift
from semabridge.sir import (
    ColumnRef,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRTable,
    compute_merkle_snapshot,
    diff_sir_models,
)
from semabridge.sir.types import AggOp
from semabridge.spi import EndpointCapabilities, EndpointRole, RunCredentials
from semabridge.store import ControlPlaneStore


class _StubPlugin:
    def __init__(self, plugin_id: str, role: EndpointRole, model: SIRModel) -> None:
        self.plugin_id = plugin_id
        self.display_name = plugin_id
        self.role = role
        self._model = model

    def capabilities(self) -> EndpointCapabilities:
        return EndpointCapabilities(supports_extract=True)

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        return self._model

    def undeployable_metrics(self, model: SIRModel):
        return {}


def _base_model(metric_val_col: str = "amt") -> SIRModel:
    tbl = SIRTable(
        table_id="fact",
        source_name="FACT",
        is_fact=True,
        columns=(
            SIRColumn(column_id="amt", source_name="AMT", data_type=SIRDataType.FLOAT),
            SIRColumn(column_id="alt_amt", source_name="ALT_AMT", data_type=SIRDataType.FLOAT),
        ),
    )
    m = SIRMetric(
        metric_id="m_total",
        source_name="M Total",
        home_table_id="fact",
        expr=MeasureAgg(op=AggOp.SUM, table_id="fact", expr=ColumnRef(table_id="fact", column_id=metric_val_col)),
    )
    return SIRModel(model_id="m", name="Drift Model", source_kind="stub_bi", tables=(tbl,), metrics=(m,))


def test_drift_after_clean_sync_is_clean_and_directions_branch(tmp_path, monkeypatch) -> None:
    src_model = _base_model("amt")
    tgt_model_drifted = _base_model("alt_amt")
    src_plugin = _StubPlugin("stub_bi", EndpointRole.BI, src_model)
    tgt_plugin = _StubPlugin("snowflake", EndpointRole.DATA, tgt_model_drifted)

    container = build_container(f"sqlite:///{tmp_path / 'drift.db'}")
    monkeypatch.setitem(container.registry._plugins, "stub_bi", src_plugin)
    monkeypatch.setitem(container.registry._plugins, "snowflake", tgt_plugin)
    store = container.store
    proj = store.create_project(
        name="Drift Model",
        source_plugin="stub_bi",
        target_plugin="snowflake",
        source_config={},
        target_config={"ontology_overrides": {"descriptions": {"metric::m_total": "Curated desc"}}},
        owner_id="u1",
    )

    # Simulate Sync using build_comparable_model
    synced_model, _ = build_comparable_model(
        proj, src_plugin, {}, RunCredentials(), target_plugin_obj=tgt_plugin
    )
    snap = compute_merkle_snapshot(synced_model)
    store.save_snapshot(
        project_id=proj["project_id"],
        model=synced_model,
        model_hash=snap.model_hash,
        drop_ledger={"entries": []},
        artifacts={"view.sql": "SELECT 1"},
        actor="u1",
    )
    from semabridge.store import ProjectRow
    with store.session("default", "u1") as sess:
        prow = sess.get(ProjectRow, proj["project_id"])
        prow.readiness_status = "deployed"
        prow.deployed_view_fqn = "DB.SCH.DRIFT_MODEL_SEMANTIC_VIEW"

    app = FastAPI()
    app.include_router(drift_router)
    app.state.container = container
    app.dependency_overrides[get_actor] = lambda: RequestActor(
        user_id="u1", display_name="u1", provider="local", creds=RunCredentials(), tenant_id="default"
    )
    client = TestClient(app)

    # 1. bi_side immediately after sync -> clean, 1 event written
    r_bi = client.post("/api/drift/check", json={"project_id": proj["project_id"], "direction": "bi_side"})
    assert r_bi.status_code == 200
    assert r_bi.json()["drifted"] is False

    # 2. data_side extracts from target plugin -> detects divergence on m_total
    r_dw = client.post("/api/drift/check", json={"project_id": proj["project_id"], "direction": "data_side"})
    assert r_dw.status_code == 200
    assert r_dw.json()["drifted"] is True
    assert "m_total" in r_dw.json()["details"]["dirty_metrics"]

    events = client.get(f"/api/drift/events?project_id={proj['project_id']}").json()
    assert len(events) == 2  # 1 per check

    ack = client.post(f"/api/drift/events/{events[0]['event_id']}/acknowledge")
    assert ack.status_code == 200
    assert ack.json()["status"] == "acknowledged"


def test_diff_no_baseline_distinguished(tmp_path) -> None:
    m = _base_model()
    diff = diff_sir_models(None, m)
    assert diff.has_baseline is False

    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'nobase.db'}")
    proj = store.create_project(
        name="No Base", source_plugin="stub_bi", target_plugin="stub_dw", source_config={}, target_config={}, owner_id="u1"
    )
    res = detect_and_alert_drift(store, project_id=proj["project_id"], live_model=m)
    assert res["drifted"] is False
    assert res["reason"] == "no_baseline_snapshot"
