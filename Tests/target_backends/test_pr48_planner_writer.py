"""PR #48 review, group 2 (planner + writer): P1 constants on skipped tables,
P2 per-view writer failures, P3 comment-only length limit, P4 fast loop
check, P5 conservative constants."""

from __future__ import annotations

import json
import time

import pytest

from semabridge.target_backends.databricks import bundle
from semabridge.target_backends.databricks.planner import Capability, PlannerSettings, plan_metric_views
from semabridge.target_backends.databricks.planner.anchors import _cycles, _strongly_connected
from semabridge.target_backends.databricks.tables import UcTable, plan_tables
from semabridge.target_backends.databricks.writer import MAX_COMMENT, WriterError, render_plan, render_plan_views
from Tests.target_backends.test_databricks_planner import (
    REVENUE,
    measure,
    reason,
    store_sales,
)
from Tests.target_backends.test_databricks_writer import OUT, chain_model, render, stub_plan
from Tests.target_backends.test_databricks_writer import measure as wmeasure

COALESCE_ON = PlannerSettings(capabilities=frozenset({Capability.CONSTANT_COALESCE}))


# --- P1: a constant on a skipped table ----------------------------------------------------------------

def _sales_only_uc():
    return {("w", "s"): {
        "SALES": UcTable("w", "s", "sales", columns={"SALEID": ("SaleID", "BIGINT"), "STOREID": ("StoreID", "BIGINT"),
                                                    "PRODUCTID": ("ProductID", "BIGINT"), "AMOUNT": ("Amount", "DOUBLE"),
                                                    "QTY": ("Qty", "BIGINT")}),
        "PRODUCT": UcTable("w", "s", "product", columns={"PRODUCTID": ("ProductID", "BIGINT"),
                                                        "CATEGORY": ("Category", "STRING"), "PRICE": ("Price", "DOUBLE")})}}


def test_constant_on_skipped_table_is_left_out_and_others_still_plan():
    target = measure("Store Target", "Store", "1000000", "MAX(1000000)")
    mdl = store_sales([REVENUE, target])
    r = plan_metric_views(mdl, plan_tables(mdl, _sales_only_uc(), source_schemas=[("w", "s")],
                                           on_missing_source="skip"))
    assert reason(r, "Store Target") == "table_skipped"
    assert "skipped table" in r.left_out_reason("Store Target").detail
    assert reason(r, "Total Revenue") is None and r.view("sales_metrics") is not None
    assert r.view("store_metrics") is None                      # no view on a table without a location


def test_constant_on_real_table_still_goes_to_its_home_view():
    target = measure("Store Target", "Store", "14", "MAX(14)")
    r = plan_metric_views(store_sales([target]), settings=COALESCE_ON)
    view, plan = r.placed("Store Target")
    assert view.name == "store_metrics" and plan.expr == "COALESCE(MAX(14), 14)" and plan.semantic_status == "converted"


# --- P4: loop check ---------------------------------------------------------------------------------

def test_tarjan_components():
    refs = {"a": ["b"], "b": ["a"], "c": ["c"], "d": ["a"], "e": []}
    comps = sorted(sorted(c) for c in _strongly_connected(list(refs), refs))
    assert comps == [["a", "b"], ["c"], ["d"], ["e"]]


def test_loops_found_and_described():
    a = measure("A", "Sales", "[B] + 1", "x")
    b = measure("B", "Sales", "[C] + 1", "x")
    c = measure("C", "Sales", "[A] + 1", "x")
    d = measure("D", "Sales", "[A] + 1", "x")                    # depends on a loop, is not on it
    r = plan_metric_views(store_sales([a, b, c, d]))
    for n in "ABC":
        assert reason(r, n) == "dependency_cycle"
        assert r.left_out_reason(n).detail == "A -> B -> C -> A"
    assert reason(r, "D") != "dependency_cycle"


def test_loop_check_is_fast_on_a_big_model():
    """Densely inter-referencing measures: the old path search explodes (every path up
    to 50 long); Tarjan + shortest loops stay fast."""
    from semabridge.target_backends.databricks.planner.graph import ModelGraph
    from semabridge.target_backends.databricks.planner.semantics import SemanticsReader

    n = 12                    # 12 fully inter-referencing measures: ~11! paths for the old search
    ms = [measure(f"M{i}", "Sales", " + ".join(f"[M{j}]" for j in range(n) if j != i), "x") for i in range(n)]
    ms += [measure(f"N{i}", "Sales", f"[M{i % n}] + SUM(Sales[Amount])", "x") for i in range(2000)]
    graph = ModelGraph(store_sales(ms))
    reader = SemanticsReader(graph)
    for name in graph.measures:                     # semantics read up front (as decide_all does)
        reader.read(name)
    start = time.perf_counter()
    loops = _cycles(graph, reader)
    assert time.perf_counter() - start < 10
    assert set(loops) == {f"M{i}" for i in range(n)}


def test_measure_built_on_a_loop_does_not_recurse_forever():
    a = measure("A", "Sales", "[B] + 1", "x")
    b = measure("B", "Sales", "[C] + 1", "x")
    c = measure("C", "Sales", "[A] + 1", "x")
    d = measure("D", "Sales", "[A] * 2", "x")
    r = plan_metric_views(store_sales([a, b, c, d]))
    assert reason(r, "A") == "dependency_cycle" and reason(r, "D") is not None


# --- P5: conservative constants -----------------------------------------------------------------------

def test_reference_to_a_constant_measure_is_exact_with_coalesce():
    target = measure("Target", "Store", "1000000", "MAX(1000000)")
    double = measure("Double Target", "Store", "[Target] * 2", "(MAX(1000000)) * 2")
    r = plan_metric_views(store_sales([target, double]), settings=COALESCE_ON)
    _, plan = r.placed("Double Target")
    assert plan.expr == "(COALESCE(MAX(1000000), 1000000)) * 2" and plan.semantic_status == "converted"


def test_constant_mixed_with_table_data_is_approximate():
    target = measure("Target", "Sales", "1000000", "MAX(1000000)")
    mixed = measure("Rev Plus Target", "Sales", "[Total Revenue] + [Target]",
                    "SUM(SALES.`AMOUNT`::DOUBLE) + MAX(1000000)")
    r = plan_metric_views(store_sales([REVENUE, target, mixed]), settings=COALESCE_ON)
    _, plan = r.placed("Rev Plus Target")
    assert plan.semantic_status == "approximate"
    assert any("constant with table data" in w for w in plan.warnings)
    _, rev = r.placed("Total Revenue")
    assert rev.semantic_status == "converted"                    # untouched


def test_constant_literal_inside_a_string_is_not_a_constant():
    m = measure("Label Count", "Sales", "SUM(Sales[Qty])", "SUM(SALES.`QTY`) + LENGTH('MAX(5)')")
    _, plan = plan_metric_views(store_sales([m]), settings=COALESCE_ON).placed("Label Count")
    assert plan.semantic_status == "converted"


# --- P3: comment limit only on comments --------------------------------------------------------------

def test_long_formula_is_written():
    long_case = "SUM(CASE " + " ".join(f"WHEN SALES.`SALEID` = {i} THEN SALES.`AMOUNT`::DOUBLE"
                                       for i in range(300)) + " END)"
    assert len(long_case) > MAX_COMMENT
    plan = stub_plan(chain_model([wmeasure("Huge", "SUM(Sales[Amount])", long_case)]))
    views = render(plan)
    import yaml as _yaml
    exprs = [m["expr"] for v in views for m in (_yaml.safe_load(v.yaml).get("measures") or [])
             if m["name"] == "huge"]
    assert exprs and len(exprs[0]) > MAX_COMMENT


def test_long_comment_is_still_refused():
    plan = stub_plan(chain_model([wmeasure("Wordy", "SUM(Sales[Amount])", "SUM(SALES.`AMOUNT`::DOUBLE)",
                                           desc="x" * (MAX_COMMENT + 10))]))
    with pytest.raises(WriterError) as exc:
        render(plan)
    assert exc.value.code == "comment_too_long" and "measure" in str(exc.value)


# --- P2: per-view failures ----------------------------------------------------------------------------

def _two_view_plan():
    mdl = chain_model()
    store_measure = wmeasure("Total Capacity", "SUM(Store[Capacity])", "SUM(STORE.`CAPACITY`::DOUBLE)")
    store_measure.dataset = "Store"
    mdl.metrics.append(store_measure)
    plan = stub_plan(mdl)
    assert len(plan["views"]) >= 2
    return plan


def test_one_bad_view_does_not_stop_the_others():
    plan = _two_view_plan()
    bad = plan["views"][0]
    bad["measures"][0]["expr"] = "SUM(`other`.`x`)"
    rendered, not_written = render_plan_views(plan, catalog=OUT[0], schema=OUT[1], model_label="m")
    assert [n["view"] for n in not_written] == [bad["name"]] and not_written[0]["code"] == "unknown_reference"
    assert {r.view for r in rendered} == {v["name"] for v in plan["views"][1:]}
    with pytest.raises(WriterError):                             # strict mode (probes) still stops
        render_plan(plan, catalog=OUT[0], schema=OUT[1], model_label="m")


def test_plan_wide_errors_still_stop_everything():
    plan = _two_view_plan()
    plan["meta"]["status"] = "stale"
    with pytest.raises(WriterError) as exc:
        render_plan_views(plan, catalog=OUT[0], schema=OUT[1], model_label="m")
    assert exc.value.code == "plan_stale"


def test_unexpected_exception_still_stops(monkeypatch):
    from semabridge.target_backends.databricks import writer

    plan = _two_view_plan()

    def boom(self, label):
        raise RuntimeError("bug")

    monkeypatch.setattr(writer._ViewWriter, "render", boom)
    with pytest.raises(RuntimeError):
        render_plan_views(plan, catalog=OUT[0], schema=OUT[1], model_label="m")


def test_bundle_manifest_and_plan_record_not_written(tmp_path):
    plan = _two_view_plan()
    bad_name = plan["views"][0]["name"]
    plan["views"][0]["measures"][0]["expr"] = "SUM(`other`.`x`)"
    summary = bundle.attach_definitions(plan, tmp_path, catalog=OUT[0], schema=OUT[1], model_label="m")
    assert summary["status"] == "written"
    assert [n["view"] for n in summary["not_written"]] == [bad_name]
    assert bad_name not in {d["view"] for d in plan["definitions"]}
    blockers = [b for b in plan["blockers"] if b["code"] == "view_not_written"]
    assert blockers and blockers[0]["scope"] == "view" and blockers[0]["view"] == bad_name
    manifest = json.loads((tmp_path / "views" / "100" / "manifest.json").read_text())
    assert [n["view"] for n in manifest["not_written"]] == [bad_name]
    assert bad_name not in {v["view"] for v in manifest["views"]}
    bundle.set_current(tmp_path, 100)
    assert bundle.deployable_bundle(tmp_path, 100)["not_written"][0]["view"] == bad_name
