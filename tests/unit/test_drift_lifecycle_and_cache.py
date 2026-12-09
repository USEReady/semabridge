"""Comprehensive SIR-native tests for drift counts, lifecycle, baselines, cache, and edge cases."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from semabridge.api.deps import RequestActor, build_container, get_actor
from semabridge.api.routers.drift_findings_router import router as findings_router
from semabridge.api.routers.drift_history_router import router as drift_router
from semabridge.engine.deploy_bookkeeping import record_deployment
from semabridge.governance.drift.counts import count_drift_categories, format_drift_summary
from semabridge.governance.drift.introspection_cache import (
    IntrospectionCache,
    clear_cache,
    derive_connection_identity,
    get_introspection_cache,
    invalidate_project_cache,
)
from semabridge.governance.drift_and_ontology import detect_and_alert_drift
from semabridge.sir import (
    ColumnRef,
    JoinCardinality,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRJoin,
    SIRJoinKey,
    SIRMetric,
    SIRModel,
    SIRTable,
    compute_merkle_snapshot,
)
from semabridge.sir.types import AggOp
from semabridge.spi import RunCredentials
from semabridge.store import ControlPlaneStore, DriftEventRow, DriftFindingRow, ProjectRow


def _make_model(
    *,
    col_name: str = "amt",
    extra_metric_id: str | None = None,
    metric_id: str = "m_one",
    with_join: bool = False,
) -> SIRModel:
    t_fact = SIRTable(
        table_id="tbl_fact",
        source_name="FACT",
        is_fact=True,
        columns=(
            SIRColumn(column_id="col_id", source_name="ID", data_type=SIRDataType.FLOAT),
            SIRColumn(column_id=col_name, source_name=col_name.upper(), data_type=SIRDataType.FLOAT),
        ),
    )
    t_dim = SIRTable(
        table_id="tbl_dim",
        source_name="DIM",
        columns=(SIRColumn(column_id="col_id", source_name="ID", data_type=SIRDataType.FLOAT),),
    )
    joins = (
        (SIRJoin(
            join_id="j_fact_dim",
            from_table_id="tbl_fact",
            to_table_id="tbl_dim",
            keys=(SIRJoinKey(from_column_id="col_id", to_column_id="col_id"),),
            cardinality=JoinCardinality.MANY_TO_ONE,
        ),)
        if with_join
        else ()
    )
    metrics = [
        SIRMetric(
            metric_id=metric_id,
            source_name="Metric One",
            home_table_id="tbl_fact",
            expr=MeasureAgg(op=AggOp.SUM, table_id="tbl_fact", expr=ColumnRef(table_id="tbl_fact", column_id=col_name)),
        )
    ]
    if extra_metric_id:
        metrics.append(
            SIRMetric(
                metric_id=extra_metric_id,
                source_name="Metric Two",
                home_table_id="tbl_fact",
                expr=MeasureAgg(op=AggOp.COUNT, table_id="tbl_fact", expr=ColumnRef(table_id="tbl_fact", column_id="col_id")),
            )
        )
    return SIRModel(model_id="m1", name="Generic Model", source_kind="powerbi", tables=(t_fact, t_dim), joins=joins, metrics=tuple(metrics))


def _seed_baseline(store: ControlPlaneStore, project_id: str, model: SIRModel, view_fqn: str = "DB.SCH.VIEW_A", drop_ledger=None):
    snap = compute_merkle_snapshot(model)
    return record_deployment(
        store,
        project_id=project_id,
        tenant_id="default",
        actor="u1",
        model=model,
        model_hash=snap.model_hash,
        drop_ledger=drop_ledger or {"entries": []},
        artifacts={"view.sql": "SELECT 1"},
        fingerprint="fp-1",
        view_fqn=view_fqn,
        active_names={},
    )


def test_count_agreement_between_summary_and_formatter() -> None:
    details = {
        "dirty_metrics": ["m1", "m2"],
        "removed_metrics": ["m3"],
        "changed_tables": ["t1", "t2", "t3"],
        "removed_tables": ["t4"],
        "changed_joins": ["j1", "j2"],
    }
    counts = count_drift_categories(details)
    summary = format_drift_summary("bi_side", details)
    nums = [int(n) for n in re.findall(r"(\d+)\s+(?:changed|removed|altered)", summary)]
    assert len(nums) == 5
    assert sum(nums) == counts["total"] == 9


def test_no_baseline_and_bookkeeping_failure(tmp_path) -> None:
    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'nb.db'}")
    proj = store.create_project(name="NoBase", source_plugin="powerbi", target_plugin="snowflake", source_config={}, target_config={}, owner_id="u1")
    live = _make_model()

    res = detect_and_alert_drift(store, project_id=proj["project_id"], live_model=live, direction="bi_side")
    assert res["has_baseline"] is False
    assert res["drifted"] is False
    assert res["status"] == "NO_DEPLOY_BASELINE"
    assert res["severity"] == "no_deploy_baseline"

    # Simulate bookkeeping failure: snapshot not saved -> still NO_DEPLOY_BASELINE, never clean
    class _BrokenStore:
        def save_snapshot(self, **kwargs):
            raise RuntimeError("db write failed")

    _, err = record_deployment(
        _BrokenStore(),  # type: ignore[arg-type]
        project_id=proj["project_id"], tenant_id="default", actor="u1",
        model=live, model_hash="h", drop_ledger={"entries": []}, artifacts={},
        fingerprint="fp", view_fqn="DB.S.V", active_names={},
    )
    assert "WAS deployed" in err
    res2 = detect_and_alert_drift(store, project_id=proj["project_id"], live_model=live, direction="bi_side")
    assert res2["status"] == "NO_DEPLOY_BASELINE"


def test_undeployed_data_side_and_webhook_failure_persists(tmp_path, monkeypatch) -> None:
    clear_cache()
    container = build_container(f"sqlite:///{tmp_path / 'wh.db'}")
    proj = container.store.create_project(name="Undep", source_plugin="powerbi", target_plugin="snowflake", source_config={}, target_config={}, owner_id="u1")

    app = FastAPI()
    app.include_router(drift_router)
    app.include_router(findings_router)
    app.state.container = container
    app.dependency_overrides[get_actor] = lambda: RequestActor(
        user_id="u1", display_name="u1", provider="local", creds=RunCredentials(), tenant_id="default"
    )
    client = TestClient(app)

    # 1. data_side on undeployed project -> NOT_DEPLOYED, not 400 or 500
    r_undep = client.post("/api/drift/check", json={"project_id": proj["project_id"], "direction": "data_side"})
    assert r_undep.status_code == 200
    assert r_undep.json()["status"] == "NOT_DEPLOYED"

    # 2. SSRF URL rejected with 400
    r_ssrf = client.post("/api/drift/check", json={
        "project_id": proj["project_id"], "direction": "data_side", "webhook_url": "http://127.0.0.1/hook"
    })
    assert r_ssrf.status_code == 400

    # 3. Baseline exists + live extraction raises -> 400, NOT zero drift
    base = _make_model()
    _seed_baseline(container.store, proj["project_id"], base)
    import semabridge.engine.model_build as mb
    monkeypatch.setattr(mb, "build_comparable_model", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("wh down")))
    r_fail = client.post("/api/drift/check", json={"project_id": proj["project_id"], "direction": "data_side"})
    assert r_fail.status_code == 400
    assert "wh down" in r_fail.json()["detail"]

    # 4. Failing webhook does NOT lose the drift event or findings
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("timed out")))
    drifted = _make_model(col_name="amt_v2")
    res = detect_and_alert_drift(
        container.store,
        project_id=proj["project_id"],
        live_model=drifted,
        direction="bi_side",
        webhook_url="https://hooks.example.com/ok",
    )
    assert res["drifted"] is True
    assert res["alert_sent"] is False
    assert res["alert_results"]["webhook"]["sent"] is False
    with container.store.session("default") as sess:
        assert len(sess.query(DriftEventRow).all()) >= 1
        assert len(sess.query(DriftFindingRow).all()) >= 1


def test_lifecycle_10_runs_autoclose_reopen_review_paging_and_clear_history(tmp_path) -> None:
    container = build_container(f"sqlite:///{tmp_path / 'lc.db'}")
    proj = container.store.create_project(name="LC", source_plugin="powerbi", target_plugin="snowflake", source_config={}, target_config={}, owner_id="u1")
    base = _make_model(with_join=True, extra_metric_id="m_two")
    _seed_baseline(container.store, proj["project_id"], base)

    # Finding with object_id containing characters needing quoting
    drifted = _make_model(col_name="amt_v2", with_join=True, extra_metric_id='m.rev "net" / 100')
    for _ in range(10):
        detect_and_alert_drift(container.store, project_id=proj["project_id"], live_model=drifted, direction="data_side")

    app = FastAPI()
    app.include_router(drift_router)
    app.include_router(findings_router)
    app.state.container = container
    app.dependency_overrides[get_actor] = lambda: RequestActor(
        user_id="u1", display_name="u1", provider="local", creds=RunCredentials(), tenant_id="default"
    )
    client = TestClient(app)

    f_res = client.get(f"/api/drift/findings?project_id={proj['project_id']}&limit=2&offset=0").json()
    f_page2 = client.get(f"/api/drift/findings?project_id={proj['project_id']}&limit=2&offset=2").json()
    f_past = client.get(f"/api/drift/findings?project_id={proj['project_id']}&limit=2&offset=999").json()
    assert f_res["total"] >= 3
    ids1 = {x["finding_id"] for x in f_res["items"]}
    ids2 = {x["finding_id"] for x in f_page2["items"]}
    assert ids1.isdisjoint(ids2)
    assert f_past["items"] == []
    assert f_res["by_kind"]
    assert f_res["grouped_findings"]

    # Reviewer approves m_one (MODIFIED) -> stays closed while live_hash unchanged -> re-opens when live_hash changes
    all_f = client.get(f"/api/drift/findings?project_id={proj['project_id']}&limit=50").json()
    metric_f = next(x for x in all_f["items"] if x["object_kind"] == "metric" and x["object_id"] == "m_one")
    r_app = client.post(f"/api/drift/findings/{metric_f['finding_id']}/approve-warehouse-change", json={"note": "ok"})
    assert r_app.status_code == 200
    assert r_app.json()["state"] == "approved"
    assert r_app.json()["review_actor"] == "u1"

    detect_and_alert_drift(container.store, project_id=proj["project_id"], live_model=drifted, direction="data_side")
    after_same = client.get(f"/api/drift/findings?project_id={proj['project_id']}&state=approved").json()
    assert any(x["finding_id"] == metric_f["finding_id"] for x in after_same["items"])

    drifted_v3 = _make_model(col_name="amt_v3", with_join=True, extra_metric_id='m.rev "net" / 100')
    detect_and_alert_drift(container.store, project_id=proj["project_id"], live_model=drifted_v3, direction="data_side")
    reopened = client.get(f"/api/drift/findings?project_id={proj['project_id']}&state=pending").json()
    assert any(x["finding_id"] == metric_f["finding_id"] for x in reopened["items"])

    # Clean run auto-closes open findings as resolved
    detect_and_alert_drift(container.store, project_id=proj["project_id"], live_model=base, direction="data_side")
    resolved = client.get(f"/api/drift/findings?project_id={proj['project_id']}&state=resolved").json()
    assert len(resolved["items"]) >= 1

    # Clearing drift history deletes events & findings ONLY, never baselines
    clr = client.delete(f"/api/drift/history?project_id={proj['project_id']}").json()
    assert clr["deleted_findings"] >= 1
    assert container.store.get_latest_snapshot(proj["project_id"], "default") is not None


def test_unresolved_exclusion_tenant_isolation_and_concurrency(tmp_path) -> None:
    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'iso.db'}")
    p_a = store.create_project(name="ProjA", source_plugin="powerbi", target_plugin="snowflake", source_config={"database": "DB1"}, target_config={"schema": "S1"}, owner_id="u1", tenant_id="t1")
    p_b = store.create_project(name="ProjB", source_plugin="powerbi", target_plugin="snowflake", source_config={"database": "DB2"}, target_config={"schema": "S2"}, owner_id="u1", tenant_id="t2")

    base = _make_model(extra_metric_id="m_unres")
    snap = compute_merkle_snapshot(base)
    store.save_snapshot(
        project_id=p_a["project_id"], model=base, model_hash=snap.model_hash,
        drop_ledger={"entries": [{"object_id": "m_unres", "object_type": "metric", "disposition": "unresolved"}]},
        artifacts={}, actor="u1", tenant_id="t1",
    )
    # Only m_unres changed (same metric_id, different expr) -> excluded by drop_ledger -> clean!
    live_unres = _make_model(extra_metric_id="m_unres")
    live_unres = live_unres.model_copy(update={
        "metrics": tuple(
            m.model_copy(update={"expr": MeasureAgg(op=AggOp.MAX, table_id="tbl_fact", expr=ColumnRef(table_id="tbl_fact", column_id="amt"))})
            if m.metric_id == "m_unres" else m
            for m in live_unres.metrics
        )
    })
    res_clean = detect_and_alert_drift(store, project_id=p_a["project_id"], live_model=live_unres, direction="bi_side", tenant_id="t1")
    assert res_clean["drifted"] is False

    # Concurrent drift checks on p_a -> no duplicate findings, no deadlock
    drifted = _make_model(col_name="amt_v2")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(detect_and_alert_drift, store, project_id=p_a["project_id"], live_model=drifted, direction="bi_side", tenant_id="t1")
            for _ in range(4)
        ]
        for fut in futs:
            assert fut.result()["drifted"] is True

    # Tenant isolation: t2 cannot see t1 findings
    from semabridge.governance.drift.findings_lifecycle import query_drift_findings
    assert query_drift_findings(store, tenant_id="t2", project_id=p_a["project_id"])["total"] == 0
    assert query_drift_findings(store, tenant_id="t1", project_id=p_a["project_id"])["total"] >= 1
    assert p_b["project_id"] != p_a["project_id"]


def test_introspection_cache_lru_ttl_and_invalidation() -> None:
    cache = IntrospectionCache(ttl_seconds=0.02, max_size=2)
    m = _make_model()
    c1 = derive_connection_identity({"account": "A1", "database": "DB1", "schema": "S1"})
    c2 = derive_connection_identity({"account": "A1", "database": "DB2", "schema": "S2"})
    assert c1 != c2

    cache.put("snowflake", c1, "V1", m, project_id="p1")
    cache.put("snowflake", c2, "V1", m, project_id="p2")
    assert cache.get("snowflake", c1, "V1") is not None
    cache.put("snowflake", c2, "V2", m, project_id="p3")  # evicts LRU (c2, V1)
    assert len(cache) == 2
    assert cache.get("snowflake", c2, "V1") is None

    time.sleep(0.08)
    assert cache.get("snowflake", c1, "V1") is None  # TTL expired

    gcache = get_introspection_cache()
    clear_cache()
    gcache.put("snowflake", c1, "V1", m, project_id="p_dep")
    assert invalidate_project_cache("p_dep") == 1
    assert gcache.get("snowflake", c1, "V1") is None


def test_addition_description_drift_ai_impact_and_removed_join_counts(tmp_path) -> None:
    from semabridge.governance.drift.findings_lifecycle import query_drift_findings
    from semabridge.sir import SIRPresentation

    store = ControlPlaneStore(f"sqlite:///{tmp_path / 'add_desc.db'}")
    proj = store.create_project(name="AddDesc", source_plugin="powerbi", target_plugin="snowflake", source_config={}, target_config={}, owner_id="u1")

    t_dim_base = SIRTable(
        table_id="tbl_dim", source_name="Dim",
        columns=(
            SIRColumn(column_id="vp", source_name="VP", data_type=SIRDataType.STRING,
                      presentation=SIRPresentation(description="Original VP description")),
        ),
    )
    t_fact_base = SIRTable(
        table_id="tbl_fact", source_name="Fact", is_fact=True,
        columns=(SIRColumn(column_id="age", source_name="Age", data_type=SIRDataType.FLOAT),),
    )
    m_avg_base = SIRMetric(
        metric_id="avg_age", source_name="Avg Age", home_table_id="tbl_fact",
        expr=MeasureAgg(op=AggOp.AVG, table_id="tbl_fact", expr=ColumnRef(table_id="tbl_fact", column_id="age")),
        presentation=SIRPresentation(description="Original avg age"),
    )
    base = SIRModel(model_id="m", name="M", tables=(t_dim_base, t_fact_base), metrics=(m_avg_base,))
    _seed_baseline(store, proj["project_id"], base)

    # Live model: 2 additions (dimension + metric) and 2 description drifts (dimension + metric)
    t_dim_live = SIRTable(
        table_id="tbl_dim", source_name="Dim",
        columns=(
            SIRColumn(column_id="vp", source_name="VP", data_type=SIRDataType.STRING,
                      presentation=SIRPresentation(description="TEST DRIFT: VP dimension description modified")),
            SIRColumn(column_id="region_vp", source_name="Region VP", data_type=SIRDataType.STRING,
                      presentation=SIRPresentation(description="Added dimension")),
        ),
    )
    m_avg_live = SIRMetric(
        metric_id="avg_age", source_name="Avg Age", home_table_id="tbl_fact",
        expr=MeasureAgg(op=AggOp.AVG, table_id="tbl_fact", expr=ColumnRef(table_id="tbl_fact", column_id="age")),
        presentation=SIRPresentation(description="TEST DRIFT: Average age description modified"),
    )
    m_added = SIRMetric(
        metric_id="headcount_extra", source_name="Headcount Extra", home_table_id="tbl_fact",
        expr=MeasureAgg(op=AggOp.COUNT, table_id="tbl_fact", expr=ColumnRef(table_id="tbl_fact", column_id="age")),
    )
    live = SIRModel(model_id="m", name="M", tables=(t_dim_live, t_fact_base), metrics=(m_avg_live, m_added))

    res = detect_and_alert_drift(store, project_id=proj["project_id"], live_model=live, direction="data_side")
    assert res["drifted"] is True
    assert res["details"]["added_metrics"] == ["headcount_extra"]
    assert res["details"]["added_columns"] == ["Dim.Region VP"]
    assert sorted(res["details"]["description_drifts"]) == ["Avg Age", "Dim.VP"]
    assert res["details"]["dirty_metrics"] == []  # description-only metric drift not misclassified as expression drift

    findings = query_drift_findings(store, tenant_id="default", project_id=proj["project_id"])["items"]
    add_rows = [f for f in findings if f["category"] == "ADDITION"]
    desc_rows = [f for f in findings if f["category"] == "DESCRIPTION_DRIFT"]
    assert {(f["object_kind"], f["object_id"]) for f in add_rows} == {
        ("dimension", "tbl_dim.region_vp"),
        ("metric", "headcount_extra"),
    }
    assert {(f["object_kind"], f["object_id"]) for f in desc_rows} == {
        ("dimension", "tbl_dim.vp"),
        ("metric", "avg_age"),
    }
    assert all("ai_impact" in f["detail"] for f in desc_rows)

    # removed_joins counted in counts.py and summary
    c = count_drift_categories({"removed_joins": ["j_old"]})
    assert c["removed_joins"] == 1 and c["total"] == 1
    assert "1 removed join(s)" in format_drift_summary("data_side", {"removed_joins": ["j_old"]})
