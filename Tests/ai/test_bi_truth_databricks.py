"""BI-Truth for Databricks: two scores (semantic and Genie parity) against the
Power BI reference, with fakes for Power BI, the warehouse and Genie. The
Snowflake path is untouched (its entries in the shared store never change)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from semabridge.ai import bi_truth_service as svc
from semabridge.ai.bi_truth import suite
from semabridge.ai.bi_truth.base import (
    AiAnswer,
    PlatformRunner,
    ReferenceEngine,
    TableRef,
    TableResult,
    TruthCaseSource,
    TruthContext,
    TruthKit,
)

DAX_TOTAL = 'EVALUATE ROW("value", [Revenue Won])'
SQL_TOTAL = "SELECT MEASURE(`revenue_won`) AS `value` FROM `c`.`s`.`opportunities_metrics`"
DAX_SLICE = "DAX_SLICE"
SQL_SLICE = "SQL_SLICE"


# --- fakes --------------------------------------------------------------------------------------

class FakeEngine(ReferenceEngine):
    name = "fake Power BI"

    def __init__(self, answers, usable=True):
        self.answers, self.usable = answers, usable

    def status(self):
        return self.usable, "fake"

    def run(self, query):
        res = self.answers.get(query)
        if res is None and query.startswith("EVALUATE ROW(\"value\", COUNTROWS("):
            return TableResult(rows=[{"[value]": 100}], query=query)
        return res or TableResult(error=f"no fake answer for {query}", query=query)


class FakeRunner(PlatformRunner):
    platform, ai_label = "databricks", "Genie"

    def __init__(self, sql, ai=None, counts=None):
        self.sql, self.ai, self.counts = sql, ai or {}, counts or {}
        self.asked = []

    def run_sql(self, sql):
        if sql.startswith("SELECT COUNT(*)"):
            return TableResult(rows=[{"value": self.counts.get(sql, 100)}], query=sql)
        return self.sql.get(sql) or TableResult(error="no fake", query=sql)

    def ask(self, question, space_id):
        self.asked.append((question, space_id))
        return self.ai.get(question) or AiAnswer(status="error", error="no fake")


class FakeSource(TruthCaseSource):
    def __init__(self, ctx, cases):
        self.ctx, self.cases = ctx, cases

    def context(self, project_id, model_key):
        return self.ctx

    def build_cases(self, ctx, limit=60):
        return [dict(c) for c in self.cases][:limit]


def _ctx(**kw):
    base = dict(project_id="proj-x", model_key="", model_label="Sales", plan_revision=7,
                tables=[TableRef("Opportunities", "c.s.opportunities")], security="none",
                ai_space_id="space-1", ai_config_hash="hash-1", ai_views=("c.s.opportunities_metrics",),
                source_fingerprint="pbix-sha256:abc", measures_total=2, approximate_total=1)
    base.update(kw)
    return TruthContext(**base)


TOTAL_CASE = {"model_key": "", "view": "opportunities_metrics", "view_fqn": "c.s.opportunities_metrics",
              "measure": "revenue_won", "measure_label": "Revenue Won", "kind": "total", "dimension": None,
              "question": "What is the total Revenue Won?", "expected_sql": SQL_TOTAL, "expected_dax": DAX_TOTAL,
              "approximate": False}
SLICE_CASE = dict(TOTAL_CASE, kind="slice", question="What is Revenue Won by Region?", expected_sql=SQL_SLICE,
                  expected_dax=DAX_SLICE, approximate=True, approx_reason="CALCULATE filters may differ",
                  dimension={"field": "region", "dataset": "Accounts", "column": "Region", "label": "Region"})


@pytest.fixture()
def store(monkeypatch):
    state = {"cases": [{"id": "sf-1", "project_id": "proj-snow", "question": "q", "status": "approved"}],
             "runs": [{"id": "sf-run", "project_id": "proj-snow", "accuracy_pct": 50}]}
    monkeypatch.setattr(svc, "_load_suite", lambda: json.loads(json.dumps(state)))

    def save(new):
        state.clear()
        state.update(json.loads(json.dumps(new)))

    monkeypatch.setattr(svc, "_save_suite", save)
    return state


def _approved(store, cases):
    kit = TruthKit(FakeRunner({}), FakeSource(_ctx(), cases))
    suite.generate(kit, "proj-x", "", "databricks")
    for c in store["cases"]:
        if c.get("platform") == "databricks":
            c["status"] = "approved"


def _run(store, engine, runner, ctx=None, permission=(True, ""), cases=(TOTAL_CASE,)):
    _approved(store, list(cases))
    kit = TruthKit(runner, FakeSource(ctx or _ctx(), list(cases)))
    from semabridge.target_backends.databricks.bi_truth.cases import dax_count, sql_count

    return suite.run(kit, engine, "proj-x", "", "databricks", ai_permission=permission,
                     dax_count=dax_count, sql_count=sql_count)


def _genie(value, col="total_revenue_won"):
    return AiAnswer(status="answered", sql="SELECT ...", result=TableResult(columns=[col], rows=[{col: value}]))


# --- the four outcomes ----------------------------------------------------------------------------

@pytest.mark.parametrize("pbi,ours,genie,sem,ai", [
    (1000, 1000, "1000", "pass", "pass"),        # both right
    (1000, 1000, "800", "pass", "fail"),         # conversion right, Genie wrong
    (1000, 800, "800", "fail", "fail"),          # conversion (or data) wrong
    (1000, 800, "1000", "fail", "pass"),         # Genie right but our measure wrong: never hidden
])
def test_semantic_and_genie_parity_are_scored_separately(store, pbi, ours, genie, sem, ai):
    engine = FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": pbi}])})
    runner = FakeRunner({SQL_TOTAL: TableResult(columns=["value"], rows=[{"value": ours}])},
                        ai={TOTAL_CASE["question"]: _genie(genie)})
    rec = _run(store, engine, runner)
    r = rec["results"][0]
    assert (r["semantic"]["outcome"], r["ai"]["outcome"]) == (sem, ai)
    assert r["ai_sql_produced"] is True


def test_breakdown_ignores_blank_groups_and_reports_missing_ones(store):
    engine = FakeEngine({DAX_SLICE: TableResult(rows=[{"[dim]": "East", "[value]": 10}, {"[dim]": "West", "[value]": 5}])})
    runner = FakeRunner({SQL_SLICE: TableResult(rows=[{"dim": "East", "value": 10}, {"dim": "West", "value": 5},
                                                      {"dim": "North", "value": None}])},     # blank group: dropped
                        ai={SLICE_CASE["question"]: AiAnswer(status="answered", sql="x", result=TableResult(
                            columns=["region", "revenue_won"], rows=[{"region": "East", "revenue_won": "10"}]))})
    r = _run(store, engine, runner, cases=(SLICE_CASE,))["results"][0]
    assert r["semantic"]["outcome"] == "pass"
    assert r["ai"]["outcome"] == "fail" and "missing: West" in r["ai"]["reason"]
    assert r["approximate"] is True


# --- errors, truncation, grain ------------------------------------------------------------------

def test_failed_or_truncated_sides_are_never_a_pass(store):
    engine = FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": 1}])})
    runner = FakeRunner({SQL_TOTAL: TableResult(error="warehouse refused")})
    assert _run(store, engine, runner, permission=(False, "off"))["results"][0]["semantic"]["outcome"] == "error"

    runner = FakeRunner({SQL_TOTAL: TableResult(rows=[{"value": 1}], truncated=True)})
    assert _run(store, engine, runner, permission=(False, "off"))["results"][0]["semantic"]["outcome"] == "inconclusive"


def test_wrong_grain_is_an_error(store):
    engine = FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": 1}])})
    runner = FakeRunner({SQL_TOTAL: TableResult(rows=[{"value": 1}, {"value": 2}])})
    r = _run(store, engine, runner, permission=(False, "off"))["results"][0]
    assert r["semantic"]["outcome"] == "error" and "wrong grain" in r["semantic"]["reason"]


def test_duplicate_groups_are_an_error(store):
    engine = FakeEngine({DAX_SLICE: TableResult(rows=[{"[dim]": "East", "[value]": 1}])})
    runner = FakeRunner({SQL_SLICE: TableResult(rows=[{"dim": "East", "value": 1}, {"dim": "East", "value": 1}])})
    r = _run(store, engine, runner, cases=(SLICE_CASE,), permission=(False, "off"))["results"][0]
    assert r["semantic"]["outcome"] == "error" and "more than once" in r["semantic"]["reason"]


# --- Genie parity gates ---------------------------------------------------------------------------

def test_genie_not_permitted_still_scores_semantic_and_never_asks(store):
    engine = FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": 5}])})
    runner = FakeRunner({SQL_TOTAL: TableResult(rows=[{"value": 5}])})
    r = _run(store, engine, runner, permission=(False, "Ask AI is off for this project"))["results"][0]
    assert r["semantic"]["outcome"] == "pass" and r["ai"]["outcome"] == "not_permitted"
    assert runner.asked == []


@pytest.mark.parametrize("ctx,expected", [
    (dict(ai_space_id=None), "no_space"),
    (dict(ai_views=("c.s.other_metrics",)), "not_in_space"),
])
def test_genie_needs_a_space_containing_the_view(store, ctx, expected):
    engine = FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": 5}])})
    runner = FakeRunner({SQL_TOTAL: TableResult(rows=[{"value": 5}])})
    assert _run(store, engine, runner, ctx=_ctx(**ctx))["results"][0]["ai"]["outcome"] == expected
    assert runner.asked == []


def test_each_question_gets_its_own_genie_conversation(store):
    engine = FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": 5}]),
                         DAX_SLICE: TableResult(rows=[{"[dim]": "East", "[value]": 5}])})
    runner = FakeRunner({SQL_TOTAL: TableResult(rows=[{"value": 5}]),
                         SQL_SLICE: TableResult(rows=[{"dim": "East", "value": 5}])},
                        ai={TOTAL_CASE["question"]: _genie("5"), SLICE_CASE["question"]: _genie("5")})
    _run(store, engine, runner, cases=(TOTAL_CASE, SLICE_CASE))
    assert len(runner.asked) == 2


def test_unreadable_genie_answer_is_inconclusive(store):
    engine = FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": 5}])})
    two_numbers = AiAnswer(status="answered", sql="x", result=TableResult(columns=["a", "b"], rows=[{"a": 1, "b": 2}]))
    runner = FakeRunner({SQL_TOTAL: TableResult(rows=[{"value": 5}])}, ai={TOTAL_CASE["question"]: two_numbers})
    assert _run(store, engine, runner)["results"][0]["ai"]["outcome"] == "inconclusive"


# --- data and security --------------------------------------------------------------------------

def test_different_data_makes_results_inconclusive_not_failures(store):
    engine = FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": 5}])})
    runner = FakeRunner({SQL_TOTAL: TableResult(rows=[{"value": 4}])},
                        counts={"SELECT COUNT(*) AS `value` FROM `c`.`s`.`opportunities`": 99})
    rec = _run(store, engine, runner, permission=(False, "off"))
    assert rec["data_equivalence"]["status"] == "differs"
    assert rec["results"][0]["semantic"]["outcome"] == "inconclusive"


def test_security_roles_make_results_inconclusive(store):
    engine = FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": 5}])})
    runner = FakeRunner({SQL_TOTAL: TableResult(rows=[{"value": 5}])})
    rec = _run(store, engine, runner, ctx=_ctx(security="present"), permission=(False, "off"))
    assert rec["results"][0]["semantic"]["outcome"] == "inconclusive"


def test_unreachable_power_bi_runs_nothing(store):
    runner = FakeRunner({})
    rec = _run(store, FakeEngine({}, usable=False), runner)
    assert rec["results"][0]["semantic"]["outcome"] == "inconclusive" and runner.asked == []


# --- records, store, Snowflake untouched -----------------------------------------------------------

def test_run_record_is_tied_to_model_revision_space_and_pbix(store):
    engine = FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": 5}])})
    runner = FakeRunner({SQL_TOTAL: TableResult(rows=[{"value": 5}])}, ai={TOTAL_CASE["question"]: _genie("5")})
    rec = _run(store, engine, runner)
    ctx = rec["context"]
    assert (ctx["plan_revision"], ctx["ai_config_hash"], ctx["source_fingerprint"]) == (7, "hash-1", "pbix-sha256:abc")
    assert rec["summary"]["coverage"] == {"measures_tested": 1, "measures_total": 2, "approximate_tested": 0,
                                          "approximate_total": 1}
    assert rec["accuracy_pct"] == 100.0 and rec["platform"] == "databricks"


def test_generate_never_duplicates_and_leaves_snowflake_entries_alone(store):
    before = [c for c in store["cases"] if c.get("project_id") == "proj-snow"]
    kit = TruthKit(FakeRunner({}), FakeSource(_ctx(), [TOTAL_CASE, SLICE_CASE]))
    assert suite.generate(kit, "proj-x", "", "databricks")["added_count"] == 2
    assert suite.generate(kit, "proj-x", "", "databricks")["added_count"] == 0
    assert all(c["status"] == "draft" for c in suite.model_cases("proj-x", "", "databricks"))
    assert [c for c in store["cases"] if c.get("project_id") == "proj-snow"] == before
    runner = FakeRunner({SQL_TOTAL: TableResult(rows=[{"value": 5}])})
    _run(store, FakeEngine({DAX_TOTAL: TableResult(rows=[{"[value]": 5}])}), runner, permission=(False, ""))
    assert any(r["id"] == "sf-run" and r["accuracy_pct"] == 50 for r in store["runs"])


# --- the Databricks runner ----------------------------------------------------------------------

def test_runner_sql_errors_and_truncation():
    from semabridge.target_backends.databricks.bi_truth.runner import DatabricksTruthRunner

    class Client:
        def __init__(self, res=None, exc=None):
            self.res, self.exc = res, exc

        def execute(self, sql, row_limit=None):
            if self.exc:
                raise self.exc
            return self.res

    bad = DatabricksTruthRunner(Client(exc=RuntimeError("refused")), None).run_sql("SELECT 1")
    assert bad.error and "refused" in bad.error
    res = SimpleNamespace(columns=[SimpleNamespace(name="value")], rows=[{"value": 1}], truncated=True)
    assert DatabricksTruthRunner(Client(res), None).run_sql("SELECT 1").truncated is True


def test_runner_polls_genie_until_done_and_times_out():
    from semabridge.ai.analyst.base import Completed, Pending, Refused, ResultTable
    from semabridge.target_backends.databricks.bi_truth.runner import DatabricksTruthRunner

    done = Completed(handle=None, sql="SELECT 1", result=ResultTable(columns=("n",), rows=(("7",),)))

    class Conv:
        def __init__(self, seq):
            self.seq = list(seq)

        def start(self, space, q):
            return self.seq.pop(0)

        def poll(self, handle):
            return self.seq.pop(0)

    pending = Pending(handle={"x": 1}, status="EXECUTING_QUERY")
    ans = DatabricksTruthRunner(None, Conv([pending, done]), sleep=lambda s: None).ask("q", "space")
    assert ans.status == "answered" and ans.result.rows == [{"n": "7"}]
    t = iter(range(1000))
    slow = DatabricksTruthRunner(None, Conv([pending] * 50), sleep=lambda s: None, timeout_seconds=3,
                                 clock=lambda: next(t)).ask("q", "space")
    assert slow.status == "timeout"
    refused = DatabricksTruthRunner(None, Conv([Refused(reason_code="x", message="no")])).ask("q", "s")
    assert refused.status == "refused"


# --- cases from a deployed bundle -----------------------------------------------------------------

YAML = """version: 1.1
comment: Created by SemaBridge from model Sales
source: c.s.opportunities
joins:
- name: accounts
  source: c.s.accounts
  'on': source.`account_seq` = `accounts`.`account_seq`
fields:
- name: status
  expr: source.`status`
  display_name: Status
  synonyms: [Status]
- name: region
  expr: '`accounts`.`region`'
  display_name: Region (Accounts)
  synonyms: [Region]
measures:
- name: revenue_won
  expr: SUM(CASE WHEN source.`status` = 'Won' THEN source.`value` END)
  display_name: Revenue Won
  synonyms: [Revenue Won]
- name: rev_goal
  expr: SUM(CASE WHEN source.`status` = 'Open' THEN source.`value` END) * 0.75
  display_name: Rev Goal
  synonyms: [Rev Goal]
  comment: 'approximate: CALCULATE filters may give a different result under some slicers'
"""


class BundleStore:
    def __init__(self, folder, body_sha, blockers=()):
        self.folder, self.sha, self.blockers = folder, body_sha, blockers

    def deploy_states(self, project_id, model_key, kind="view"):
        rec = {"run_id": "r1", "verified": True, "plan_revision": 9, "body_sha256": self.sha}
        return {"c.s.opportunities_metrics": {"latest": rec, "verified": rec}}

    def bundle_dirs(self, project_id, model_key):
        return {9: self.folder}

    def owned_objects(self, project_id, model_key):
        return {"genie_space.sp1": {"kind": "genie_space", "fqn": "genie_space.sp1", "body_sha256": "cfg-hash",
                                    "details": {"space_id": "sp1", "included": ["`c`.`s`.`opportunities_metrics`"]}}}


def _bundle(tmp_path, blockers=()):
    views = tmp_path / "out" / "views" / "9"
    views.mkdir(parents=True)
    (views / "opportunities_metrics.yaml").write_bytes(YAML.encode("utf-8"))   # exact bytes: the hash is checked
    sha = hashlib.sha256(YAML.encode("utf-8")).hexdigest()
    tables = [{"dataset": "Opportunities", "status": "bound", "catalog": "c", "schema": "s", "name": "opportunities",
               "columns": [{"name": "status", "type": "STRING"}]},
              {"dataset": "Accounts", "status": "proposed_not_created", "catalog": "c", "schema": "s",
               "name": "accounts", "columns": [{"name": "region", "type": "STRING"}]}]
    manifest = {"views": [{"view": "opportunities_metrics", "fqn": "`c`.`s`.`opportunities_metrics`",
                           "file": "opportunities_metrics.yaml", "body_sha256": sha, "readiness": "real"}],
                "tables": tables, "blockers": [{"code": b} for b in blockers]}
    (views / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return BundleStore("out", sha, blockers)


def test_cases_use_target_names_in_sql_and_power_bi_names_in_dax(tmp_path):
    from semabridge.target_backends.databricks.bi_truth.cases import DeployedViewsCaseSource

    src = DeployedViewsCaseSource(_bundle(tmp_path), base=tmp_path)
    ctx = src.context("p", "")
    assert (ctx.plan_revision, ctx.ai_space_id, ctx.ai_config_hash) == (9, "sp1", "cfg-hash")
    assert ctx.ai_views == ("c.s.opportunities_metrics",) and ctx.security == "none"
    assert ctx.measures_total == 2 and ctx.approximate_total == 1
    assert {(t.dataset, t.kind) for t in ctx.tables} == {("Opportunities", "real"), ("Accounts", "placeholder")}
    cases = src.build_cases(ctx)
    total = next(c for c in cases if c["measure"] == "revenue_won" and c["kind"] == "total")
    assert total["expected_sql"] == "SELECT MEASURE(`revenue_won`) AS `value` FROM `c`.`s`.`opportunities_metrics`"
    assert total["expected_dax"] == 'EVALUATE ROW("value", [Revenue Won])'
    sliced = next(c for c in cases if c["measure"] == "revenue_won" and c["kind"] == "slice")
    assert "'Accounts'[Region]" in sliced["expected_dax"]           # original label, not "Region (Accounts)"
    assert "`region` AS `dim`" in sliced["expected_sql"]
    approx = [c for c in cases if c["measure"] == "rev_goal"]
    assert all(c["approximate"] for c in approx)
    assert any(c["kind"] == "filter_slice" and "'Opportunities'[Status]" in c["expected_dax"] for c in approx)


def test_security_roles_come_from_the_deploy_bundle(tmp_path):
    from semabridge.target_backends.databricks.bi_truth.cases import DeployedViewsCaseSource

    src = DeployedViewsCaseSource(_bundle(tmp_path, blockers=("security_roles_present",)), base=tmp_path)
    assert src.context("p", "").security == "present"


# --- wiring and flags ------------------------------------------------------------------------------

def test_feature_flag_is_declared_for_both_targets():
    from semabridge.target_rules import get_target_rules

    assert get_target_rules("databricks").features.bi_truth is True
    assert get_target_rules("snowflake").features.bi_truth is True


def test_platforms_without_bi_truth_return_no_kit():
    from semabridge.ai.platforms.base import AiPlatform

    class P(AiPlatform):
        capabilities = None

        def analyst(self, project_id):
            return None

        def term_source(self, project_id):
            return None

    assert P().truth_kit("x") is None


def test_snowflake_run_path_refuses_databricks_projects(monkeypatch):
    from fastapi import HTTPException

    from semabridge.api.routers import bi_truth_router as r

    called = []
    monkeypatch.setattr(r, "run_truth_suite", lambda **kw: called.append(kw) or {"ok": True})
    monkeypatch.setattr(r, "_platform_kit_target", lambda pid: "databricks" if pid == "proj-dbx" else None)
    req = SimpleNamespace(state=SimpleNamespace(user_id=None))
    with pytest.raises(HTTPException) as exc:
        r.execute_truth_suite(r.RunTruthSuiteRequest(project_id="proj-dbx"), req)
    assert exc.value.status_code == 409 and called == []
    assert r.execute_truth_suite(r.RunTruthSuiteRequest(project_id="proj-snow"), req) == {"ok": True}
