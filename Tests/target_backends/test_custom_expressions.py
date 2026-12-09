"""Custom expressions: structurally validated, planned like any measure (placement by
the tables the expression reads, not its Power BI home table), measures built on it
rewritten with it or held with a reason, a stale context blocks its view, and only
saved (validated) expressions ever reach the planner."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_databricks_name_requests import measure, store_sales, view  # noqa: E402

from semabridge.target_backends.databricks.planner import PlannerSettings, plan_metric_views
from semabridge.target_backends.databricks.planner import custom_expressions as ce
from semabridge.target_backends.databricks.planner.graph import ModelGraph

REVENUE = measure("Total Revenue", "Sales", "SUM(Sales[Amount])", "SUM(SALES.`AMOUNT`::DOUBLE)")
DOUBLED = measure("Revenue x2", "Sales", "[Total Revenue] * 2", "(SUM(SALES.`AMOUNT`::DOUBLE)) * 2")
BROKEN = measure("Rank Thing", "Store", "RANKX(ALL(Store), [Total Revenue])", "")


def _plan(measures, overrides: Dict[str, Dict] = None) -> Dict:
    settings = PlannerSettings(security_roles=0, expression_overrides=overrides or {})
    return plan_metric_views(store_sales(measures), None, settings).as_dict()


def _measure(p, source):
    return next((m for v in p["views"] for m in v["measures"] if m["source_name"] == source), None)


def _left(p, source):
    return next((lo for lo in p["left_out"] if lo["measure"] == source), None)


# --- structural validation -----------------------------------------------------------------------------

@pytest.fixture(scope="module")
def graph():
    return ModelGraph(store_sales([REVENUE]))


@pytest.mark.parametrize("sql", [
    "SUM(SALES.`AMOUNT`::DOUBLE)",
    "SUM(SALES.`AMOUNT`) / NULLIF(COUNT(SALES.`SALEID`), 0)",
    "SUM(CASE WHEN SALES.`QTY` > 1 THEN SALES.`AMOUNT` ELSE 0 END)",
    "SUM(SALES.`AMOUNT`) FILTER (WHERE SALES.`QTY` IS NOT NULL)",
    "COUNT(DISTINCT SALES.`PRODUCTID`)",
    "ROUND(AVG(CAST(SALES.`QTY` AS DOUBLE)), 2)",
    "SUM(CASE WHEN SALES.`AMOUNT` = 'x;--' THEN 1 END)",            # ; and -- inside a string are text
])
def test_safe_expressions_pass(graph, sql):
    assert ce.validate(sql, graph) is None


@pytest.mark.parametrize("sql,why", [
    ("", "empty"),
    ("SUM(SALES.`AMOUNT`); DROP TABLE x", "only one expression"),
    ("SUM(SALES.`AMOUNT`) -- hi", "comments"),
    ("SUM(SALES.`AMOUNT`) /* x */", "comments"),
    ("SUM((SELECT 1))", "queries or statements"),
    ("reflect('java.lang.Runtime', 'exec')", "function reflect"),
    ("SUM(read_files('/x'))", "function read_files"),
    ("SUM(HACKER.`x`)", "not a table of this model"),
    ("SUM(`cat`.`sch`.`tbl`)", "TABLE.`column`"),
    ("SUM(Amount)", "not a known column reference"),
    ("SALES.`AMOUNT` * 2", "must aggregate"),
    ("SUM(SALES.`AMOUNT`", "parentheses"),
    ("SUM(SALES.`AMOUNT`) OVER (PARTITION BY SALES.`QTY`)", "queries or statements"),
    ("SUM(SALES.`AMOUNT`) + " * 400 + "1", "longer than"),
])
def test_unsafe_or_foreign_expressions_are_rejected(graph, sql, why):
    assert why in (ce.validate(sql, graph) or "")


# --- planning ---------------------------------------------------------------------------------------------

def test_a_failed_measure_is_placed_with_your_expression_and_labelled_custom():
    p = _plan([REVENUE, BROKEN], {"Rank Thing": {"expression": "MAX(STORE.`CAPACITY`)", "set_by": "u1"}})
    m = _measure(p, "Rank Thing")
    assert m is not None and m["semantic_status"] == "custom"
    assert "custom: written by u1" in (m["comment"] or "")
    assert p["summary"]["custom"] == 1 and p["custom_expressions"][0]["status"] == "current"


def test_placement_follows_the_tables_read_not_the_home_table():
    # homed in Store, but it reads Sales (which reaches Store): it lives in the Sales view
    p = _plan([REVENUE, BROKEN], {"Rank Thing": {"expression": "SUM(SALES.`AMOUNT`) / NULLIF(MAX(STORE.`CAPACITY`), 0)"}})
    assert any(m["source_name"] == "Rank Thing" for m in view(p, "sales_metrics")["measures"])


def test_an_expression_no_single_view_can_hold_is_left_out_with_the_reason():
    p = _plan([REVENUE, BROKEN], {"Rank Thing": {"expression": "SUM(STORE.`CAPACITY`) + SUM(PRODUCT.`PRICE`)"}})
    lo = _left(p, "Rank Thing")
    assert lo["reason"] == "needs_composition" and "no single view joins" in lo["detail"]


def test_invalid_saved_expression_is_left_out_not_deployed():
    p = _plan([REVENUE], {"Total Revenue": {"expression": "SUM((SELECT 1))"}})
    assert _left(p, "Total Revenue")["reason"] == "custom_invalid"


def test_measures_built_on_it_are_rewritten_with_it():
    p = _plan([REVENUE, DOUBLED], {"Total Revenue": {"expression": "SUM(SALES.`QTY`::DOUBLE)"}})
    dep = _measure(p, "Revenue x2")
    assert dep is not None and "`qty`" in dep["expr"].lower() and "amount" not in dep["expr"].lower()
    assert dep["semantic_status"] == "custom"


def test_a_dependant_that_cannot_be_rewritten_is_held():
    odd = measure("Odd", "Sales", "[Total Revenue] + 1", "SUM(SALES.`AMOUNT`) + 1")   # not the inlined form
    p = _plan([REVENUE, odd], {"Total Revenue": {"expression": "SUM(SALES.`QTY`::DOUBLE)"}})
    lo = _left(p, "Odd")
    assert lo["reason"] == "custom_dependency" and "cannot put your expression" in lo["detail"]


def test_a_dependant_whose_view_would_not_join_the_new_tables_is_held():
    p = _plan([REVENUE, DOUBLED], {"Total Revenue": {"expression": "SUM(SALES.`AMOUNT`) + SUM(PRODUCT.`PRICE`)"}})
    lo = _left(p, "Revenue x2")
    assert lo["reason"] == "custom_dependency" and "does not join" in lo["detail"]


def test_without_overrides_the_plan_is_unchanged():
    plain = plan_metric_views(store_sales([REVENUE, DOUBLED]), None, PlannerSettings(security_roles=0)).as_dict()
    assert "custom_expressions" not in plain and "custom" not in plain["summary"]
    assert "custom_expressions" not in plain["settings"]


# --- staleness -----------------------------------------------------------------------------------------------

def test_a_changed_context_blocks_the_view_until_acknowledged():
    first = _plan([REVENUE, BROKEN], {"Rank Thing": {"expression": "MAX(STORE.`CAPACITY`)"}})
    fp = first["custom_expressions"][0]["fingerprint"]
    same = _plan([REVENUE, BROKEN], {"Rank Thing": {"expression": "MAX(STORE.`CAPACITY`)", "fingerprint": fp}})
    assert not [b for b in same["blockers"] if b["code"] == "custom_expression_stale"]
    changed_dax = measure("Rank Thing", "Store", "RANKX(ALL(Store), [Total Revenue], , DESC)", "")
    stale = _plan([REVENUE, changed_dax], {"Rank Thing": {"expression": "MAX(STORE.`CAPACITY`)", "fingerprint": fp}})
    blockers = [b for b in stale["blockers"] if b["code"] == "custom_expression_stale"]
    assert blockers and blockers[0]["scope"] == "view" and blockers[0]["view"] == "store_metrics"
    assert stale["custom_expressions"][0]["status"] == "stale"


def test_for_model_keeps_only_this_models_complete_records():
    rows = [{"model": "SALES", "measure": "A", "expression": "SUM(x)"}, {"model": "HR", "measure": "B", "expression": "y"},
            {"model": "sales", "measure": "C", "expression": ""}, {"model": "", "measure": "D", "expression": "z"}]
    assert list(ce.for_model(rows, "SALES")) == ["A"] and list(ce.for_model(rows, "")) == ["D"]


# --- only saved expressions reach the planner ------------------------------------------------------------------

def test_request_options_never_carry_custom_expressions():
    from semabridge.api.controllers.mappings_controller import _validated_planner_options

    rows = [{"model": "", "measure": "A", "expression": "SUM(x)"}]
    assert "expression_overrides" not in _validated_planner_options({"expression_overrides": rows})
    assert _validated_planner_options({"expression_overrides": rows}, saved=True)["expression_overrides"] == rows


def test_replan_uses_the_current_saved_expressions_not_the_check_time_snapshot():
    from semabridge.target_backends.databricks import replan

    cache = {"defaults": {}, "project_planner": {"expression_overrides": [{"model": "", "measure": "Old",
                                                                         "expression": "SUM(x)"}]},
             "cache_ref": {"project_id": "p", "model_subdir": None}, "output": {}}
    removed = replan._settings(dict(cache), [], {"calculate_mode": "approximate"})
    assert dict(removed.expression_overrides) == {}                       # deleted since the check: gone
    snapshot = replan._settings(dict(cache), [], None)
    assert list(snapshot.expression_overrides) == ["Old"]


# --- endpoints ------------------------------------------------------------------------------------------

@pytest.fixture
def api(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import semabridge.api.controllers.mappings_controller as mc
    from semabridge.api.services import project_config_store
    from semabridge.target_backends.databricks import active_plans
    from semabridge.target_backends.databricks.planner.bindings import Bindings
    from semabridge.target_backends.databricks.planner.semantics import SemanticsReader

    cfg = {"source": {"type": "pbix"}, "target": {"type": "databricks", "planner": {"calculate_mode": "approximate"}}}
    saved = []
    model = store_sales([REVENUE, BROKEN])
    g = ModelGraph(model)
    monkeypatch.setattr(mc, "_check_scope", lambda pid, req: ("u1", cfg))
    monkeypatch.setattr(mc, "_stored_config", lambda pid: cfg)
    monkeypatch.setattr(mc, "_planner_context", lambda pid, mk: (g, Bindings(None), SemanticsReader(g)))
    monkeypatch.setattr(project_config_store, "save_project_config",
                        lambda pid, text, **kw: saved.append((text, kw)) or {"version": len(saved)})
    monkeypatch.setattr(active_plans, "invalidate_previews", lambda pid: None)
    app = FastAPI()
    app.include_router(mc.router)
    return TestClient(app), cfg, saved


def test_save_validates_first_and_stores_the_record(api):
    client, cfg, saved = api
    bad = client.put("/api/projects/p/databricks/custom-expressions",
                     json={"measure": "Rank Thing", "expression": "SUM((SELECT 1))"})
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "custom_expression_invalid" and not saved
    ok = client.put("/api/projects/p/databricks/custom-expressions",
                    json={"measure": "Rank Thing", "expression": "MAX(STORE.`CAPACITY`)"})
    assert ok.status_code == 200
    rec = cfg["target"]["planner"]["expression_overrides"][0]
    assert rec["measure"] == "Rank Thing" and rec["set_by"] == "u1" and len(rec["fingerprint"]) == 24
    assert saved[-1][1]["reason"] == "custom_expression" and saved[-1][1]["user_id"] == "u1"
    assert client.put("/api/projects/p/databricks/custom-expressions",
                      json={"measure": "Nope", "expression": "MAX(STORE.`CAPACITY`)"}).status_code == 404


def test_acknowledge_and_remove(api):
    client, cfg, saved = api
    client.put("/api/projects/p/databricks/custom-expressions", json={"measure": "Rank Thing", "expression": "MAX(STORE.`CAPACITY`)"})
    cfg["target"]["planner"]["expression_overrides"][0]["fingerprint"] = "old"
    ack = client.post("/api/projects/p/databricks/custom-expressions/acknowledge", json={"measure": "Rank Thing"})
    assert ack.status_code == 200 and ack.json()["saved"]["fingerprint"] != "old"
    assert cfg["target"]["planner"]["expression_overrides"][0]["acknowledged_by"] == "u1"
    gone = client.delete("/api/projects/p/databricks/custom-expressions?measure=Rank%20Thing")
    assert gone.status_code == 200 and "expression_overrides" not in cfg["target"]["planner"]
    assert client.delete("/api/projects/p/databricks/custom-expressions?measure=Rank%20Thing").status_code == 404


def test_template_shows_dax_and_converted_sql(api):
    client, _cfg, _saved = api
    t = client.get("/api/projects/p/databricks/custom-expressions?measure=Total%20Revenue").json()["template"]
    assert t["dax"] == "SUM(Sales[Amount])" and t["converted_sql"] == "SUM(SALES.`AMOUNT`::DOUBLE)"
    assert t["tables"]["Sales"] == "SALES"
