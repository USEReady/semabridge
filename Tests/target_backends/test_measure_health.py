"""Per-measure health (Databricks): conversion, deployment and numbers stay independent;
BI-Truth keeps direct SQL and Genie apart, shows the newest result per context, and
goes stale only when the measure's deployed definition changed (or can't be confirmed).
Plus the read-only "Run in Databricks" query."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from semabridge.ontology.measure_health import measure_health, run_measure_sql
from semabridge.ontology.targets.base import ItemFacts, Occurrence, OccurrenceState, TargetFacts, item_key

VIEW = "workspace.sb.sales_metrics"


def _occ(name="total_sales", planned="SUM(a)", approx=False, verified="SUM(a)", rev=3, status="verified"):
    return Occurrence(occurrence_id=f"sales_metrics/{name}", view=VIEW, name=name,
                      planned=OccurrenceState(revision=7, expression=planned, approximate=approx) if planned else None,
                      verified=OccurrenceState(revision=rev, expression=verified, status=status) if status else None)


class Adapter:
    def __init__(self, items):
        self.facts_obj = TargetFacts(target="databricks", available=True,
                                     items={item_key(i.kind, i.table, i.name): i for i in items})

    def _model_keys(self, project_id, model_key):
        return [model_key]

    def facts(self, project_id, model_key=""):
        return self.facts_obj


def _bundle(root: Path, rev: int, expr: str) -> str:
    d = root / "views" / str(rev)
    d.mkdir(parents=True, exist_ok=True)
    (d / "sales_metrics.yaml").write_text(yaml.safe_dump({"measures": [{"name": "total_sales", "expr": expr}]}),
                                          encoding="utf-8")
    return str(root)


def _result(qk="q1", kind="total", sem="pass", ai="pass", question="What is the total Total Sales?"):
    return {"question_key": qk, "kind": kind, "question": question, "view": "sales_metrics", "measure": "total_sales",
            "measure_label": "Total Sales", "semantic": {"outcome": sem}, "ai": {"outcome": ai}}


def _health(items, runs, folders=None):
    return measure_health("p", "", adapter=Adapter(items), runs_for=lambda p, m, plat: runs,
                          bundle_dirs_for=lambda p, m: folders or {})


def test_conversion_and_deployment_are_separate_answers():
    items = [
        ItemFacts("measure", "", "Total Sales", [_occ()]),
        ItemFacts("measure", "", "Approx", [_occ("approx", approx=True, status=None)]),
        ItemFacts("measure", "", "Gone", [], {"reason": "conversion_failed", "detail": "needs window metric"}),
        ItemFacts("measure", "", "Two Views", [_occ("a"), _occ("b", status="applied_unverified")]),
    ]
    h = {m["name"]: m for m in _health(items, [])["measures"]}
    assert h["Total Sales"]["conversion"]["state"] == "exact" and h["Total Sales"]["deployment"]["state"] == "verified"
    assert h["Approx"]["conversion"]["state"] == "approximate" and h["Approx"]["deployment"]["state"] == "not_deployed"
    assert h["Gone"]["conversion"] == {"state": "left_out", "left_out": {"reason": "conversion_failed",
                                                                         "detail": "needs window metric"}}
    assert h["Two Views"]["deployment"]["state"] == "partly_verified"
    assert all(m["numbers"]["state"] == "not_checked" for m in h.values())        # never "matches" without a run


def test_newest_result_per_context_and_methods_kept_apart():
    runs = [{"id": "new", "ran_at": "2026-12-09", "context": {"plan_revision": 3},
             "results": [_result("q1", sem="pass", ai="fail"),
                         _result("q2", kind="slice", sem="pass", ai="inconclusive",
                                 question="What is Total Sales by Region?")]},
            {"id": "old", "ran_at": "2026-12-01", "context": {"plan_revision": 3},
             "results": [_result("q1", sem="fail")]}]
    n = _health([ItemFacts("measure", "", "Total Sales", [_occ()])], runs)["measures"][0]["numbers"]
    by = {c["context"]: c for c in n["checks"]}
    assert set(by) == {"total", "by Region"}
    assert by["total"]["run_id"] == "new" and by["total"]["direct_sql"]["outcome"] == "pass"
    assert by["total"]["genie"]["outcome"] == "fail"                    # Genie is not the measure's own answer
    assert n["state"] == "matches" and n["contexts_tested"] == 2


def test_a_difference_in_direct_sql_is_reported():
    runs = [{"id": "r", "ran_at": "x", "context": {"plan_revision": 3}, "results": [_result(sem="fail")]}]
    assert _health([ItemFacts("measure", "", "Total Sales", [_occ()])], runs)["measures"][0]["numbers"]["state"] == "differs"


def test_stale_only_when_the_deployed_definition_changed(tmp_path):
    runs = [{"id": "r", "ran_at": "x", "context": {"plan_revision": 2}, "results": [_result()]}]
    same = _bundle(tmp_path / "a", 2, "SUM(a)")
    h = _health([ItemFacts("measure", "", "Total Sales", [_occ(rev=3)])], runs, {2: same})
    assert h["measures"][0]["numbers"]["checks"][0]["stale"] is None     # other measures changed, this one did not
    changed = _bundle(tmp_path / "b", 2, "SUM(old)")
    h = _health([ItemFacts("measure", "", "Total Sales", [_occ(rev=3)])], runs, {2: changed})
    c = h["measures"][0]["numbers"]
    assert "changed" in c["checks"][0]["stale"] and c["state"] == "stale"


def test_unconfirmable_or_undeployed_results_are_stale():
    runs = [{"id": "r", "ran_at": "x", "context": {"plan_revision": 2}, "results": [_result()]}]
    gone = _health([ItemFacts("measure", "", "Total Sales", [_occ(rev=3)])], runs, {})   # bundle of rev 2 not kept
    assert "can no longer be confirmed" in gone["measures"][0]["numbers"]["checks"][0]["stale"]
    undeployed = _health([ItemFacts("measure", "", "Total Sales", [_occ(status=None)])], runs)
    assert "not deployed" in undeployed["measures"][0]["numbers"]["checks"][0]["stale"]


def test_run_measure_query_uses_only_a_verified_occurrence_and_quotes_names():
    item = ItemFacts("measure", "", "X", [_occ("we`ird", status="applied_unverified"), _occ("ok")])
    assert run_measure_sql(item) == "SELECT MEASURE(`ok`) AS `value` FROM `workspace`.`sb`.`sales_metrics`"
    assert run_measure_sql(ItemFacts("measure", "", "Y", [_occ(status=None)])) is None
    odd = ItemFacts("measure", "", "Z", [_occ("we`ird")])
    assert "`we``ird`" in run_measure_sql(odd)


# --- endpoints ----------------------------------------------------------------------------------

@pytest.fixture
def app(monkeypatch):
    from fastapi import FastAPI

    import semabridge.api.routers.bi_truth_router as btr
    import semabridge.api.routers.domain_ontology_router as dor

    monkeypatch.setattr(dor, "_review_access", lambda *a, **k: None)
    a = FastAPI()
    a.include_router(dor.project_router)
    a.include_router(btr.router)
    return a


def test_measure_health_is_for_databricks_projects_only(app, monkeypatch):
    from fastapi.testclient import TestClient

    from semabridge.api.services import target_features

    monkeypatch.setattr(target_features, "stored_target_type", lambda pid: "snowflake")
    assert TestClient(app).get("/api/ontology/projects/p/measure-health").status_code == 409


def test_run_measure_runs_the_built_query_through_the_kit(app, monkeypatch):
    from fastapi.testclient import TestClient

    import semabridge.api.routers.bi_truth_router as btr
    from semabridge.ai.bi_truth.base import TableResult
    from semabridge.ontology.targets import databricks as dbt

    ran = []
    kit = SimpleNamespace(runner=SimpleNamespace(run_sql=lambda sql: ran.append(sql) or TableResult(
        columns=["value"], rows=[{"value": 42}], query=sql)))
    monkeypatch.setattr(btr, "_kit_context", lambda pid, req: (kit, "u"))
    monkeypatch.setattr(dbt.DatabricksOntologyAdapter, "facts",
                        lambda self, p, m="": Adapter([ItemFacts("measure", "", "Total Sales", [_occ()])]).facts_obj)
    client = TestClient(app)
    r = client.post("/api/bi-truth/databricks/run-measure?project_id=p", json={"measure": "Total Sales"})
    assert r.status_code == 200 and r.json()["rows"] == [{"value": 42}]
    assert ran == ["SELECT MEASURE(`total_sales`) AS `value` FROM `workspace`.`sb`.`sales_metrics`"]
    assert client.post("/api/bi-truth/databricks/run-measure?project_id=p", json={"measure": "Nope"}).status_code == 409
