"""BI-Truth Steps 0-3: the Power BI Desktop driver path, open-file matching,
entered Power BI values, stable question keys, baselines and regression,
Genie consistency, question management, fixed periods and background runs."""

from __future__ import annotations

import sys
import types

import pytest

from semabridge.ai.bi_truth.base import TableResult
from semabridge.ai.bi_truth.reference import (
    DRIVER_HINT,
    PowerBIDaxEngine,
    best_port,
    port_matches,
)


# --- Step 0: Desktop driver and open-file matching -------------------------------------------------

def test_executor_loads_the_adomd_client_power_bi_desktop_ships(monkeypatch):
    from semabridge.reconciliation import dax_executor as dx

    shipped = r"C:\Program Files\Microsoft Power BI Desktop\bin\Microsoft.PowerBI.AdomdClient.dll"
    loaded = []
    fake_clr = types.ModuleType("clr")
    fake_clr.AddReference = loaded.append
    adomd = types.ModuleType("Microsoft.AnalysisServices.AdomdClient")
    adomd.AdomdConnection, adomd.AdomdCommand = object, object
    monkeypatch.setitem(sys.modules, "pyadomd", None)                 # not installed
    monkeypatch.setitem(sys.modules, "clr", fake_clr)
    monkeypatch.setitem(sys.modules, "Microsoft", types.ModuleType("Microsoft"))
    monkeypatch.setitem(sys.modules, "Microsoft.AnalysisServices", types.ModuleType("Microsoft.AnalysisServices"))
    monkeypatch.setitem(sys.modules, "Microsoft.AnalysisServices.AdomdClient", adomd)
    monkeypatch.setattr(dx.glob, "glob", lambda pattern: [shipped] if pattern == shipped else [])
    monkeypatch.setattr(dx.Path, "exists", lambda self: str(self) == shipped)

    mode, _ = dx._open_adomd_connection("Data Source=localhost:1;")
    assert mode == "clr" and loaded == [shipped]


def test_missing_driver_names_the_real_fix(monkeypatch):
    from semabridge.ai.bi_truth import reference

    monkeypatch.setattr(reference, "_driver_available", lambda: (False, f"no ADOMD.NET driver: {DRIVER_HINT}"))
    ok, detail = PowerBIDaxEngine().status()
    assert not ok and "pythonnet" in detail and "already provides" in detail


class _PortEngine:
    def __init__(self, names, error=None):
        self.names, self.error = names, error

    def run(self, query):
        if self.error:
            return TableResult(error=self.error)
        return TableResult(columns=["name"], rows=[{"[name]": n} for n in self.names])


def test_the_open_file_with_all_the_models_measures_is_suggested():
    files = {1: _PortEngine(["Revenue Won", "Case Count"]), 2: _PortEngine(["Revenue Won"]),
             3: _PortEngine([], error="closed")}
    matches = port_matches([1, 2, 3], ["revenue won", "Case Count"], engine_for=files.__getitem__)
    assert [(m["port"], m["found"], m["of"]) for m in matches] == [(1, 2, 2), (2, 1, 2), (3, 0, 2)]
    assert matches[2]["error"] == "closed"
    assert best_port(matches) == 1


def test_no_suggestion_when_two_files_fully_match():
    files = {1: _PortEngine(["A"]), 2: _PortEngine(["A"])}
    assert best_port(port_matches([1, 2], ["A"], engine_for=files.__getitem__)) is None


# --- Step 1: entered Power BI values, reference choice, subset runs -------------------------------

import importlib.util  # noqa: E402
from pathlib import Path  # noqa: E402

# The shared fakes and the store fixture of the Databricks BI-Truth tests (loaded by path:
# the test folders are not packages).
_spec = importlib.util.spec_from_file_location("_bi_truth_shared",
                                               Path(__file__).with_name("test_bi_truth_databricks.py"))
_shared = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_shared)
SLICE_CASE, SQL_SLICE, SQL_TOTAL, TOTAL_CASE = _shared.SLICE_CASE, _shared.SQL_SLICE, _shared.SQL_TOTAL, _shared.TOTAL_CASE
DAX_TOTAL, DAX_SLICE = _shared.DAX_TOTAL, _shared.DAX_SLICE
FakeEngine, FakeRunner, FakeSource = _shared.FakeEngine, _shared.FakeRunner, _shared.FakeSource
_approved, _ctx, store = _shared._approved, _shared._ctx, _shared.store

from semabridge.ai.bi_truth import suite  # noqa: E402
from semabridge.ai.bi_truth.base import TruthKit  # noqa: E402
from semabridge.ai.bi_truth.reference import ManualReferenceEngine  # noqa: E402
from semabridge.target_backends.databricks.bi_truth.cases import dax_count, sql_count  # noqa: E402


def _db_cases(store):
    return [c for c in store["cases"] if c.get("platform") == "databricks"]


def _case_id(store, kind):
    return next(c["id"] for c in _db_cases(store) if c["kind"] == kind)


def _run_with(store, engine, runner, cases, case_ids=None, ctx=None, permission=(False, "off")):
    kit = TruthKit(runner, FakeSource(ctx or _ctx(), list(cases)))
    return suite.run(kit, engine, "proj-x", "", "databricks", ai_permission=permission,
                     dax_count=dax_count, sql_count=sql_count, case_ids=case_ids)


def _sql(total=1000.0, groups=(("East", 400.0), ("West", 600.0))):
    return {SQL_TOTAL: TableResult(columns=["value"], rows=[{"value": total}]),
            SQL_SLICE: TableResult(columns=["dim", "value"], rows=[{"dim": d, "value": v} for d, v in groups])}


def test_entered_values_are_compared_without_power_bi(store):
    _approved(store, [TOTAL_CASE, SLICE_CASE])
    suite.set_manual_reference("proj-x", "", "databricks", _case_id(store, "total"), [{"value": "1,000"}],
                               note="Overview page", user="u1")
    suite.set_manual_reference("proj-x", "", "databricks", _case_id(store, "slice"),
                               [{"dim": "East", "value": 400}, {"dim": "West", "value": 650}], user="u1")
    rec = _run_with(store, ManualReferenceEngine(), FakeRunner(_sql()), [TOTAL_CASE, SLICE_CASE])
    by_kind = {r["kind"]: r for r in rec["results"]}
    assert by_kind["total"]["semantic"]["outcome"] == "pass"
    assert by_kind["slice"]["semantic"]["outcome"] == "fail"
    assert by_kind["total"]["reference_label"].startswith("Power BI value entered by u1")
    assert "Overview page" in by_kind["total"]["reference_label"]
    assert rec["reference"]["kind"] == "manual" and rec["data_equivalence"]["status"] == "not_checked"


def test_a_question_without_entered_values_is_inconclusive_not_failed(store):
    _approved(store, [TOTAL_CASE])
    rec = _run_with(store, ManualReferenceEngine(), FakeRunner(_sql()), [TOTAL_CASE])
    r = rec["results"][0]
    assert r["semantic"]["outcome"] == "inconclusive" and "no expected answer" in r["semantic"]["reason"]
    assert r["ai"]["outcome"] == "not_permitted"          # Genie is off in this run; nothing compared


def test_without_an_expected_answer_genie_is_still_checked_against_the_metric_view(store):
    from semabridge.ai.bi_truth.base import AiAnswer

    _approved(store, [TOTAL_CASE])
    genie = {TOTAL_CASE["question"]: AiAnswer(status="answered", sql="S",
                                              result=TableResult(columns=["v"], rows=[{"v": 1000}]))}
    rec = _run_with(store, ManualReferenceEngine(), FakeRunner(_sql(), ai=genie), [TOTAL_CASE],
                    permission=(True, ""))
    r = rec["results"][0]
    assert r["ai"]["outcome"] == "inconclusive" and r["consistency"]["outcome"] == "pass"


@pytest.mark.parametrize("rows,sliced,error", [
    ([], False, "at least one"),
    ([{"value": 1}, {"value": 2}], False, "exactly one"),
    ([{"value": ""}], False, "total's value"),
    ([{"value": "abc"}], False, "not a number"),
    ([{"dim": "", "value": 1}], True, "needs its group"),
    ([{"dim": "East", "value": 1}, {"dim": "east", "value": 2}], True, "twice"),
])
def test_entered_values_are_validated(rows, sliced, error):
    with pytest.raises(ValueError, match=error):
        suite.clean_manual_rows(rows, sliced)


def test_blank_groups_may_be_entered_and_are_kept_as_blank():
    assert suite.clean_manual_rows([{"dim": "East", "value": "(blank)"}, {"dim": "West", "value": " 1 200 "}], True) \
        == [{"dim": "East", "value": None}, {"dim": "West", "value": 1200.0}]


def test_entered_values_can_be_cleared(store):
    _approved(store, [TOTAL_CASE])
    cid = _case_id(store, "total")
    suite.set_manual_reference("proj-x", "", "databricks", cid, [{"value": 5}])
    suite.clear_manual_reference("proj-x", "", "databricks", cid)
    assert "manual_reference" not in _db_cases(store)[0]
    assert suite.set_manual_reference("proj-x", "", "databricks", "nope", [{"value": 5}]) is None


def test_only_the_chosen_questions_run(store):
    _approved(store, [TOTAL_CASE, SLICE_CASE])
    rec = _run_with(store, ManualReferenceEngine(), FakeRunner(_sql()), [TOTAL_CASE, SLICE_CASE],
                    case_ids=[_case_id(store, "slice")])
    assert [r["kind"] for r in rec["results"]] == ["slice"]


def test_snowflake_entries_survive_manual_values(store):
    _approved(store, [TOTAL_CASE])
    suite.set_manual_reference("proj-x", "", "databricks", _case_id(store, "total"), [{"value": 5}])
    assert store["cases"][-1] == {"id": "sf-1", "project_id": "proj-snow", "question": "q", "status": "approved"}
    assert store["runs"][0]["id"] == "sf-run"


# --- stable question keys and re-deploys ------------------------------------------------------------

def test_question_key_follows_power_bi_meaning_not_target_names():
    renamed = dict(TOTAL_CASE, view="opps_v2", view_fqn="c.s.opps_v2", measure="rev_won_2", expected_sql="X")
    assert suite.question_key(TOTAL_CASE) == suite.question_key(renamed)
    assert suite.question_key(SLICE_CASE) != suite.question_key(TOTAL_CASE)
    other_dim = dict(SLICE_CASE, dimension=dict(SLICE_CASE["dimension"], column="Country"))
    assert suite.question_key(other_dim) != suite.question_key(SLICE_CASE)
    filtered = dict(SLICE_CASE, kind="filter_slice")
    assert suite.question_key(filtered) == suite.question_key(SLICE_CASE)    # same question, other origin
    assert suite.question_key(TOTAL_CASE).startswith("q-")


def test_generate_gives_each_question_its_stable_key(store):
    _approved(store, [TOTAL_CASE, SLICE_CASE])
    keys = {c["question_key"] for c in _db_cases(store)}
    assert keys == {suite.question_key(TOTAL_CASE), suite.question_key(SLICE_CASE)}


def test_a_redeploy_that_renames_the_view_repoints_the_question_and_keeps_approval(store):
    _approved(store, [TOTAL_CASE])
    moved = dict(TOTAL_CASE, view="opps_v2", view_fqn="c.s.opps_v2", measure="revenue_won_v2",
                 expected_sql="SELECT MEASURE(`revenue_won_v2`) AS `value` FROM `c`.`s`.`opps_v2`")
    kit = TruthKit(FakeRunner({}), FakeSource(_ctx(plan_revision=8), [moved]))
    out = suite.generate(kit, "proj-x", "", "databricks")
    case = _db_cases(store)[0]
    assert out["added_count"] == 0 and out["synced"]["repointed"] == 1
    assert case["status"] == "approved" and case["expected_sql"] == moved["expected_sql"]
    assert (case["repointed_from"]["view_fqn"], case["repointed_from"]["measure"]) == (
        "c.s.opportunities_metrics", "revenue_won")
    assert case["plan_revision"] == 8


def test_a_question_whose_measure_is_gone_needs_review(store):
    _approved(store, [TOTAL_CASE, SLICE_CASE])
    kit = TruthKit(FakeRunner({}), FakeSource(_ctx(), [SLICE_CASE]))
    assert suite.sync(kit, "proj-x", "", "databricks")["stale"] == 1
    total = next(c for c in _db_cases(store) if c["kind"] == "total")
    assert total["status"] == "draft" and "not in the deployed views" in total["review_reason"]
    assert next(c for c in _db_cases(store) if c["kind"] == "slice")["status"] == "approved"


def test_a_question_whose_approximation_changed_needs_review(store):
    _approved(store, [TOTAL_CASE])
    kit = TruthKit(FakeRunner({}), FakeSource(_ctx(), [dict(TOTAL_CASE, approximate=True)]))
    suite.sync(kit, "proj-x", "", "databricks")
    case = _db_cases(store)[0]
    assert case["status"] == "draft" and case["review_reason"] == "the measure is now approximate"


def test_a_question_the_generator_no_longer_picks_is_rebuilt_from_its_meaning(store):
    _approved(store, [TOTAL_CASE, SLICE_CASE])

    class Rebuilds(FakeSource):
        def build_case(self, ctx, spec):
            return dict(SLICE_CASE, expected_sql="REBUILT") if spec["dimension"]["column"] == "Region" else None

    suite.sync(TruthKit(FakeRunner({}), Rebuilds(_ctx(), [TOTAL_CASE])), "proj-x", "", "databricks")
    sliced = next(c for c in _db_cases(store) if c["kind"] == "slice")
    assert sliced["status"] == "approved" and sliced["expected_sql"] == "REBUILT" and not sliced.get("stale")


# --- questions from a spec (Power BI terms) and fixed periods ---------------------------------------

YAML_DATES = _shared.YAML.replace("measures:\n", "- name: close_date\n  expr: source.`close_date`\n"
                                  "  display_name: Close Date\n  synonyms: [Close Date]\nmeasures:\n", 1)


def _date_bundle(tmp_path):
    import hashlib
    import json

    views = tmp_path / "out" / "views" / "9"
    views.mkdir(parents=True)
    (views / "opportunities_metrics.yaml").write_bytes(YAML_DATES.encode("utf-8"))
    sha = hashlib.sha256(YAML_DATES.encode("utf-8")).hexdigest()
    tables = [{"dataset": "Opportunities", "status": "bound", "catalog": "c", "schema": "s", "name": "opportunities",
               "columns": [{"name": "status", "type": "STRING"}, {"name": "close_date", "type": "DATE"}]},
              {"dataset": "Accounts", "status": "bound", "catalog": "c", "schema": "s", "name": "accounts",
               "columns": [{"name": "region", "type": "STRING"}]}]
    manifest = {"views": [{"view": "opportunities_metrics", "fqn": "`c`.`s`.`opportunities_metrics`",
                           "file": "opportunities_metrics.yaml", "body_sha256": sha, "readiness": "real"}],
                "tables": tables, "blockers": []}
    (views / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    from semabridge.target_backends.databricks.bi_truth.cases import DeployedViewsCaseSource

    src = DeployedViewsCaseSource(_shared.BundleStore("out", sha), base=tmp_path)
    return src, src.context("p", "")


PERIOD = {"dataset": "Opportunities", "column": "Close Date", "start": "2025-01-01", "end": "2025-06-30"}


def test_catalog_lists_measures_and_fields_in_power_bi_terms(tmp_path):
    src, ctx = _date_bundle(tmp_path)
    view = src.catalog(ctx)[0]
    assert [m["label"] for m in view["measures"]] == ["Revenue Won", "Rev Goal"]
    assert {(f["dataset"], f["column"], f["date"]) for f in view["fields"]} == {
        ("Opportunities", "Status", False), ("Accounts", "Region", False), ("Opportunities", "Close Date", True)}


def test_a_fixed_period_total_pins_both_sides_to_the_same_dates(tmp_path):
    src, ctx = _date_bundle(tmp_path)
    case = src.build_case(ctx, {"measure_label": "revenue won", "kind": "total", "period": PERIOD})
    assert case["expected_sql"] == ("SELECT MEASURE(`revenue_won`) AS `value` FROM `c`.`s`.`opportunities_metrics` "
                                    "WHERE `close_date` >= DATE'2025-01-01' AND `close_date` < DATE'2025-07-01'")
    assert case["expected_dax"] == (
        "EVALUATE ROW(\"value\", CALCULATE([Revenue Won], FILTER(ALL('Opportunities'[Close Date]), "
        "'Opportunities'[Close Date] >= DATE(2025, 1, 1) && 'Opportunities'[Close Date] < DATE(2025, 7, 1))))")
    assert case["question"] == "What is the total Revenue Won from 2025-01-01 to 2025-06-30 (Close Date)?"


def test_a_fixed_period_breakdown_filters_inside_summarizecolumns(tmp_path):
    src, ctx = _date_bundle(tmp_path)
    case = src.build_case(ctx, {"measure_label": "Revenue Won", "kind": "slice", "question": "Won by region, H1?",
                                "dimension": {"dataset": "accounts", "column": "region"}, "period": PERIOD})
    assert case["question"] == "Won by region, H1?" and case["source"] == "manual_spec"
    assert "SUMMARIZECOLUMNS('Accounts'[Region], FILTER(ALL('Opportunities'[Close Date])" in case["expected_dax"]
    assert case["expected_sql"].endswith("< DATE'2025-07-01' GROUP BY ALL")


@pytest.mark.parametrize("spec", [
    {"measure_label": "Nope", "kind": "total"},
    {"measure_label": "Revenue Won", "kind": "slice", "dimension": {"dataset": "Accounts", "column": "Nope"}},
    {"measure_label": "Revenue Won", "kind": "total", "period": dict(PERIOD, column="Status")},   # not a date
])
def test_a_spec_that_does_not_fit_the_deployed_views_builds_nothing(tmp_path, spec):
    src, ctx = _date_bundle(tmp_path)
    assert src.build_case(ctx, spec) is None


def test_generated_questions_still_build_the_same_sql_and_dax(tmp_path):
    src, ctx = _date_bundle(tmp_path)
    total = next(c for c in src.build_cases(ctx) if c["measure"] == "revenue_won" and c["kind"] == "total")
    assert total["expected_sql"] == "SELECT MEASURE(`revenue_won`) AS `value` FROM `c`.`s`.`opportunities_metrics`"
    assert total["expected_dax"] == 'EVALUATE ROW("value", [Revenue Won])' and total["period"] is None
    rebuilt = src.build_case(ctx, suite.spec_of(total))
    assert suite.question_key(rebuilt) == suite.question_key(total)


# --- Step 2: baselines, regression and Genie consistency ---------------------------------------------

from semabridge.ai.bi_truth import baselines  # noqa: E402
from semabridge.ai.bi_truth.base import AiAnswer  # noqa: E402
from semabridge.ai.bi_truth.reference import BaselineReferenceEngine  # noqa: E402


@pytest.fixture()
def base_file(monkeypatch, tmp_path):
    monkeypatch.setattr(baselines, "_path", lambda: tmp_path / "bi_truth_baselines.json")
    return tmp_path / "bi_truth_baselines.json"


def _lookup():
    active = baselines.active_map("databricks", "proj-x", "")
    return lambda case: active.get(suite.key_of(case))


def _pbi(total=1000.0):
    return FakeEngine({DAX_TOTAL: TableResult(columns=["value"], rows=[{"value": total}])})


def _run_b(store, engine, runner, cases=(TOTAL_CASE,), ctx=None, permission=(False, "off")):
    kit = TruthKit(runner, FakeSource(ctx or _ctx(), list(cases)))
    return suite.run(kit, engine, "proj-x", "", "databricks", ai_permission=permission, dax_count=dax_count,
                     sql_count=sql_count, baseline_for=_lookup())


def test_a_baseline_freezes_power_bis_answer_never_the_targets(store, base_file):
    _approved(store, [TOTAL_CASE])
    rec = _run_b(store, _pbi(1000), FakeRunner(_sql(total=900)))           # the conversion is wrong
    assert rec["results"][0]["semantic"]["outcome"] == "fail"
    out = suite.approve_baselines("proj-x", "", "databricks", rec["id"], [_case_id(store, "total")], user="u1")
    b = out["approved"][0]
    assert (b["rows"], b["source"], b["version"], b["approved_by"]) == ([{"value": 1000.0}], "power_bi", 1, "u1")
    assert b["query"] == DAX_TOTAL and b["plan_revision"] == 7 and b["question_key"] == suite.question_key(TOTAL_CASE)


def test_entered_values_become_a_manual_baseline(store, base_file):
    _approved(store, [TOTAL_CASE])
    suite.set_manual_reference("proj-x", "", "databricks", _case_id(store, "total"), [{"value": 1000}], user="u1")
    rec = _run_b(store, ManualReferenceEngine(), FakeRunner(_sql()))
    b = suite.approve_baselines("proj-x", "", "databricks", rec["id"], [_case_id(store, "total")])["approved"][0]
    assert b["source"] == "manual" and b["source_label"] == "entered Power BI values"
    assert b["provenance"].startswith("Power BI value entered by u1")


def test_without_a_power_bi_answer_only_an_explicit_target_snapshot_is_frozen(store, base_file):
    _approved(store, [TOTAL_CASE])
    rec = _run_b(store, ManualReferenceEngine(), FakeRunner(_sql(total=900)))   # nothing entered
    cid = _case_id(store, "total")
    out = suite.approve_baselines("proj-x", "", "databricks", rec["id"], [cid])
    assert out["approved"] == [] and "target snapshot must be asked for" in out["skipped"][0]["reason"]
    snap = suite.approve_baselines("proj-x", "", "databricks", rec["id"], [cid], allow_target_snapshot=True)
    b = snap["approved"][0]
    assert (b["source"], b["source_label"], b["rows"]) == ("target_snapshot", "target snapshot, not Power BI",
                                                           [{"value": 900.0}])


def test_every_run_flags_a_change_since_the_baseline(store, base_file):
    _approved(store, [TOTAL_CASE])
    first = _run_b(store, _pbi(1000), FakeRunner(_sql(total=1000)))
    suite.approve_baselines("proj-x", "", "databricks", first["id"], [_case_id(store, "total")])
    same = _run_b(store, _pbi(1000), FakeRunner(_sql(total=1000)))["results"][0]["regression"]
    assert same["outcome"] == "pass" and same["version"] == 1 and same["source"] == "power_bi"
    changed = _run_b(store, _pbi(1000), FakeRunner(_sql(total=1100)))["results"][0]["regression"]
    assert changed["outcome"] == "fail" and "changed since baseline v1" in changed["reason"]
    assert "re-approve" in changed["reason"]


def test_a_run_without_baselines_says_so(store, base_file):
    _approved(store, [TOTAL_CASE])
    rec = _run_b(store, _pbi(), FakeRunner(_sql()))
    assert rec["results"][0]["regression"]["outcome"] == "no_baseline"
    assert rec["summary"]["regression"] == {"no_baseline": 1}


def test_re_approving_creates_a_new_version_and_keeps_the_old(store, base_file):
    _approved(store, [TOTAL_CASE])
    cid = _case_id(store, "total")
    r1 = _run_b(store, _pbi(1000), FakeRunner(_sql()))
    suite.approve_baselines("proj-x", "", "databricks", r1["id"], [cid])
    r2 = _run_b(store, _pbi(1200), FakeRunner(_sql()))
    suite.approve_baselines("proj-x", "", "databricks", r2["id"], [cid])
    versions = {b["version"]: b for b in baselines.history("databricks", "proj-x", "")}
    assert versions[2]["active"] and not versions[1]["active"]
    assert versions[1]["superseded_by"] == versions[2]["id"] and versions[1]["rows"] == [{"value": 1000.0}]
    assert _lookup()(TOTAL_CASE)["rows"] == [{"value": 1200.0}]


def test_a_baseline_survives_a_redeploy_that_renames_the_view(store, base_file):
    _approved(store, [TOTAL_CASE])
    r1 = _run_b(store, _pbi(1000), FakeRunner(_sql()))
    suite.approve_baselines("proj-x", "", "databricks", r1["id"], [_case_id(store, "total")])
    moved = dict(TOTAL_CASE, view_fqn="c.s.opps_v2", measure="rev_v2", expected_sql="SQL_V2")
    runner = FakeRunner({"SQL_V2": TableResult(columns=["value"], rows=[{"value": 1000}])})
    rec = _run_b(store, _pbi(1000), runner, cases=[moved], ctx=_ctx(plan_revision=8))
    r = rec["results"][0]
    assert r["regression"]["outcome"] == "pass" and r["expected_sql"] == "SQL_V2"


def test_running_against_the_baseline_is_regression_not_power_bi_parity(store, base_file):
    _approved(store, [TOTAL_CASE])
    r1 = _run_b(store, _pbi(1000), FakeRunner(_sql()))
    suite.approve_baselines("proj-x", "", "databricks", r1["id"], [_case_id(store, "total")])
    rec = _run_b(store, BaselineReferenceEngine(_lookup()), FakeRunner(_sql(total=1000)),
                 ctx=_ctx(security="present"))
    assert rec["reference"]["power_bi"] is False and rec["data_equivalence"]["status"] == "not_checked"
    assert rec["results"][0]["semantic"]["outcome"] == "pass"            # security roles do not apply here
    assert rec["results"][0]["reference_label"] == "baseline v1 (Power BI Desktop)"
    again = suite.approve_baselines("proj-x", "", "databricks", rec["id"], [_case_id(store, "total")])
    assert again["approved"] == [] and "came from a baseline" in again["skipped"][0]["reason"]


def test_genie_consistency_is_scored_apart_from_power_bi_parity(store, base_file):
    _approved(store, [TOTAL_CASE])
    genie = {TOTAL_CASE["question"]: AiAnswer(status="answered", sql="S",
                                              result=TableResult(columns=["v"], rows=[{"v": 900}]))}
    rec = _run_b(store, _pbi(1000), FakeRunner(_sql(total=900), ai=genie), permission=(True, ""))
    r = rec["results"][0]
    assert (r["semantic"]["outcome"], r["ai"]["outcome"], r["consistency"]["outcome"]) == ("fail", "fail", "pass")
    assert rec["summary"]["consistency"] == {"pass": 1}


def test_genie_gates_carry_into_consistency(store, base_file):
    _approved(store, [TOTAL_CASE])
    rec = _run_b(store, _pbi(1000), FakeRunner(_sql()), ctx=_ctx(ai_space_id=None), permission=(True, ""))
    assert rec["results"][0]["consistency"]["outcome"] == "no_space"


def test_baselines_live_in_their_own_file_and_leave_the_shared_store_alone(store, base_file):
    _approved(store, [TOTAL_CASE])
    r1 = _run_b(store, _pbi(1000), FakeRunner(_sql()))
    suite.approve_baselines("proj-x", "", "databricks", r1["id"], [_case_id(store, "total")])
    assert base_file.exists() and set(store) == {"cases", "runs"}
    assert any(r["id"] == "sf-run" for r in store["runs"])


# --- Step 3: question management, fixed periods, background runs -------------------------------------

import threading  # noqa: E402

from semabridge.ai.bi_truth import jobs  # noqa: E402


def _bundle_kit(tmp_path):
    src, _ = _date_bundle(tmp_path)
    return TruthKit(FakeRunner({}), src)


def _mine(store):
    return [c for c in store["cases"] if c.get("platform") == "databricks" and c.get("project_id") == "p"]


def test_a_question_written_by_hand_is_built_against_the_deployed_views(store, tmp_path):
    kit = _bundle_kit(tmp_path)
    case = suite.add_case(kit, "p", "", "databricks", {"measure_label": "Revenue Won", "kind": "slice",
                                                       "dimension": {"dataset": "Accounts", "column": "Region"},
                                                       "period": PERIOD, "question": "Won by region in H1 2025?"})
    assert case["status"] == "draft" and case["source"] == "manual_spec" and case["spec"]["period"] == PERIOD
    assert case["question"] == "Won by region in H1 2025?" and "WHERE `close_date`" in case["expected_sql"]
    assert case["question_key"] == suite.question_key(case)
    with pytest.raises(suite.CaseError) as dup:
        suite.add_case(kit, "p", "", "databricks", {"measure_label": "revenue won", "kind": "slice",
                                                    "dimension": {"dataset": "accounts", "column": "region"},
                                                    "period": PERIOD})
    assert dup.value.status == 409
    with pytest.raises(suite.CaseError, match="not in this model's deployed views"):
        suite.add_case(kit, "p", "", "databricks", {"measure_label": "Nope", "kind": "total"})


@pytest.mark.parametrize("spec,error", [
    ({"measure_label": "Revenue Won", "kind": "pie"}, "total or a breakdown"),
    ({"measure_label": "Revenue Won", "kind": "total", "period": dict(PERIOD, start="June")}, "YYYY-MM-DD"),
    ({"measure_label": "Revenue Won", "kind": "total", "period": dict(PERIOD, end="2024-01-01")}, "ends before"),
    ({"measure_label": "Revenue Won", "kind": "slice", "dimension": None}, "needs its column"),
])
def test_written_questions_are_validated(store, tmp_path, spec, error):
    with pytest.raises(suite.CaseError, match=error):
        suite.add_case(_bundle_kit(tmp_path), "p", "", "databricks", spec)


def _approved_written(store, kit):
    case = suite.add_case(kit, "p", "", "databricks", {"measure_label": "Revenue Won", "kind": "total"})
    suite.set_statuses("p", "", "databricks", [case["id"]], "approved")
    suite.set_manual_reference("p", "", "databricks", case["id"], [{"value": 5}])
    return case


def test_new_wording_withdraws_approval_but_keeps_the_meaning(store, tmp_path):
    kit = _bundle_kit(tmp_path)
    case = _approved_written(store, kit)
    edited = suite.edit_case(kit, "p", "", "databricks", case["id"], question="How much revenue did we win?")
    assert edited["status"] == "draft" and edited["review_reason"] == "the question's wording changed"
    assert edited["question_key"] == case["question_key"] and edited["manual_reference"]["rows"] == [{"value": 5.0}]


def test_a_new_meaning_is_a_new_question(store, tmp_path):
    kit = _bundle_kit(tmp_path)
    case = _approved_written(store, kit)
    edited = suite.edit_case(kit, "p", "", "databricks", case["id"], spec={"period": PERIOD})
    assert edited["id"] == case["id"] and edited["question_key"] != case["question_key"]
    assert edited["status"] == "draft" and edited["review_reason"] == "the question's meaning changed"
    assert "manual_reference" not in edited and "WHERE `close_date`" in edited["expected_sql"]
    with pytest.raises(suite.CaseError) as missing:
        suite.edit_case(kit, "p", "", "databricks", "nope", question="x")
    assert missing.value.status == 404


def test_questions_can_be_retired_and_retired_ones_never_run(store, tmp_path):
    kit = _bundle_kit(tmp_path)
    case = _approved_written(store, kit)
    assert suite.set_statuses("p", "", "databricks", [case["id"]], "retired")["changed"] == [case["id"]]
    rec = suite.run(kit, ManualReferenceEngine(), "p", "", "databricks", ai_permission=(False, ""),
                    dax_count=dax_count, sql_count=sql_count)
    assert rec["results"] == [] and _mine(store)[0]["status"] == "retired"
    with pytest.raises(suite.CaseError, match="unknown status"):
        suite.set_statuses("p", "", "databricks", [case["id"]], "deleted")


def test_a_question_that_is_no_longer_deployed_cannot_be_approved(store):
    _approved(store, [TOTAL_CASE])
    suite.sync(TruthKit(FakeRunner({}), FakeSource(_ctx(), [])), "proj-x", "", "databricks")
    cid = _case_id(store, "total")
    out = suite.set_statuses("proj-x", "", "databricks", [cid], "approved")
    assert out["changed"] == [] and "not in the deployed views" in out["refused"][0]["reason"]
    assert suite.set_statuses("proj-x", "", "databricks", [cid], "retired")["changed"] == [cid]


def test_a_written_question_keeps_its_place_after_a_resync(store, tmp_path):
    kit = _bundle_kit(tmp_path)
    case = _approved_written(store, kit)
    suite.sync(kit, "p", "", "databricks")
    assert _mine(store)[0]["status"] == "approved" and not _mine(store)[0].get("stale")
    assert _mine(store)[0]["id"] == case["id"]


def _wait(job_id):
    for _ in range(500):
        job = jobs.get(job_id)
        if job["status"] != "running":
            return job
        threading.Event().wait(0.01)
    raise AssertionError("job did not finish")


def test_a_background_run_reports_progress_and_finishes():
    gate = threading.Event()
    seen = []

    def work(progress):
        progress(1, 3, "q1")
        seen.append(jobs.running_run_ids())
        gate.wait(2)
        progress(3, 3, "")

    job = jobs.start("proj|m1", "run-1", work, on_error=lambda e: None)
    with pytest.raises(jobs.Busy):
        jobs.start("proj|m1", "run-2", work, on_error=lambda e: None)     # one run per model at a time
    gate.set()
    done = _wait(job["id"])
    assert (done["status"], done["done"], done["total"]) == ("finished", 3, 3)
    assert seen == [{"run-1"}] and "run-1" not in jobs.running_run_ids()


def test_a_failed_background_run_is_recorded():
    failures = []

    def work(progress):
        raise RuntimeError("warehouse went away")

    job = jobs.start("proj|m2", "run-3", work, on_error=failures.append)
    done = _wait(job["id"])
    assert done["status"] == "failed" and "warehouse went away" in done["error"]
    assert str(failures[0]) == "warehouse went away"


def test_a_run_whose_server_stopped_shows_as_interrupted(store, monkeypatch):
    from semabridge.api.routers import bi_truth_router as router

    store["runs"].insert(0, {"id": "trun-old", "platform": "databricks", "project_id": "proj-x", "model_key": "",
                             "status": "running"})
    monkeypatch.setattr(router, "_kit_context", lambda project_id, request: (None, "u1"))
    out = router.databricks_runs("proj-x", request=None, model_key="")
    assert out["runs"][0]["status"] == "interrupted"
    assert store["runs"][0]["status"] == "interrupted" and store["runs"][1]["id"] == "sf-run"


def test_the_run_endpoint_starts_a_background_job(store, monkeypatch, base_file):
    from semabridge.ai.bi_truth.reference import ManualReferenceEngine as Manual
    from semabridge.api import ai_wiring
    from semabridge.api.routers import bi_truth_router as router

    _approved(store, [TOTAL_CASE])
    kit = TruthKit(FakeRunner(_sql()), FakeSource(_ctx(), [TOTAL_CASE]))
    monkeypatch.setattr(router, "_kit_context", lambda project_id, request: (kit, "u1"))
    monkeypatch.setattr(ai_wiring, "ai_parity_permission", lambda project_id, user_id: (False, "off"))
    out = router.databricks_run(router.DatabricksTruthRequest(project_id="proj-x", reference="manual"), request=None)
    done = _wait(out["job"]["id"])
    assert done["status"] == "finished"
    rec = next(r for r in store["runs"] if r["id"] == out["run_id"])
    assert rec["status"] == "finished" and rec["reference"]["kind"] == Manual.kind and len(rec["results"]) == 1


# --- generated column-aggregation measures (SUM_OF_...) are not Power BI measures ----------------------

YAML_AGG = YAML_DATES.replace("measures:\n", "- name: value\n  expr: source.`value`\n  display_name: Value\n"
                              "  synonyms: [Value]\nmeasures:\n", 1) + (
    "- name: sum_of_value\n  expr: SUM(source.`value`::DOUBLE)\n  display_name: SUM_OF_VALUE\n"
    "  synonyms: [SUM_OF_VALUE, value]\n"
    "- name: avg_of_days\n  expr: AVG(source.`days`::DOUBLE)\n  display_name: AVG_OF_DAYS\n  synonyms: [AVG_OF_DAYS]\n"
    "- name: dc_of_status\n  expr: COUNT(DISTINCT source.`status`)\n  display_name: DISTINCTCOUNT_OF_STATUS\n"
    "  synonyms: [DISTINCTCOUNT_OF_STATUS]\n")


def _agg_cases(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "YAML_DATES", YAML_AGG)
    src, ctx = _date_bundle(tmp_path)
    return {c["measure_label"]: c for c in src.build_cases(ctx, limit=1000) if c["kind"] == "total"}


def test_a_generated_sum_is_compared_with_the_same_aggregation_in_power_bi(tmp_path, monkeypatch):
    cases = _agg_cases(tmp_path, monkeypatch)
    assert cases["SUM_OF_VALUE"]["expected_dax"] == "EVALUATE ROW(\"value\", SUM('Opportunities'[Value]))"
    assert cases["SUM_OF_VALUE"]["column_aggregation"]["function"] == "SUM"
    assert any("not a Power BI measure" in n for n in cases["SUM_OF_VALUE"]["notes"])
    # SQL COUNT(DISTINCT) skips NULLs: DISTINCTCOUNTNOBLANK, not DISTINCTCOUNT
    assert cases["DISTINCTCOUNT_OF_STATUS"]["expected_dax"] == \
        "EVALUATE ROW(\"value\", DISTINCTCOUNTNOBLANK('Opportunities'[Status]))"
    assert "column_aggregation" not in cases["Revenue Won"]


def test_a_generated_measure_whose_column_name_is_unknown_has_no_dax_and_is_not_a_mismatch(tmp_path, monkeypatch):
    cases = _agg_cases(tmp_path, monkeypatch)
    days = cases["AVG_OF_DAYS"]
    assert days["expected_dax"] == "" and "enter its Power BI value" in days["notes"][-1]
    assert PowerBIDaxEngine(port=1).for_case(days) is None          # never sent to Power BI


# --- live-run findings (2026-12-03) ----------------------------------------------------------------

from semabridge.ai.bi_truth.scoring import compare  # noqa: E402


def test_sync_labels_an_old_question_for_a_generated_measure_and_unlabels_it_when_it_is_real_again():
    old = {"measure_label": "AVG_OF_ANNUAL_REVENUE", "kind": "total", "view_fqn": "c.s.accounts_metrics",
           "measure": "avg_of_annual_revenue", "expected_dax": "EVALUATE ROW(\"value\", [AVG_OF_ANNUAL_REVENUE])",
           "notes": [], "status": "approved"}
    current = dict(old, expected_dax="EVALUATE ROW(\"value\", AVERAGE('Accounts'[Annual Revenue]))",
                   dax_value="AVERAGE('Accounts'[Annual Revenue])",
                   column_aggregation={"function": "AVERAGE", "dataset": "Accounts", "column": "Annual Revenue"},
                   notes=["not a Power BI measure: the AVERAGE of Accounts[Annual Revenue]"])
    assert suite._sync_one(old, current, 2)
    assert old["column_aggregation"]["function"] == "AVERAGE" and "not a Power BI measure" in old["notes"][0]
    assert old["dax_value"] == current["dax_value"] and old["status"] == "approved"

    real = {k: v for k, v in current.items() if k not in ("column_aggregation", "dax_value")}
    real["notes"] = []
    suite._sync_one(old, real, 3)
    assert "column_aggregation" not in old and "dax_value" not in old and old["notes"] == []


def test_true_false_groups_that_differ_in_value_are_not_reported_as_different_groups():
    pbi = TableResult(rows=[{"dim": False, "value": 0.197}, {"dim": True, "value": 1.0}])
    genie = TableResult(rows=[{"dim": "false", "value": 0.0}, {"dim": "true", "value": 1.0}])
    r = compare(pbi, genie, sliced=True, candidate_label="Genie")
    assert r["outcome"] == "fail" and "different groups" not in r["reason"]

    missing = TableResult(rows=[{"dim": "true", "value": 1.0}])
    r = compare(pbi, missing, sliced=True, candidate_label="Genie")
    assert r["outcome"] == "fail" and "missing: false" in r["reason"]
