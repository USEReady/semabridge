"""The model's dictionary for its Genie space (behind the project's switch):
advisory business notes, contradicting notes held back, certified example queries
only while the measure is unchanged, the space byte-identical with the switch off,
and certification only for SQL that matched a Power BI reference."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from semabridge.ontology.models import DomainConcept, DomainMetric, DomainOntology
from semabridge.target_backends.databricks.deployed_views import DeployedItem, DeployedModel, DeployedView
from semabridge.target_backends.databricks.genie.dictionary import build_dictionary, contradicts
from semabridge.target_backends.databricks.genie.space_builder import BuildOptions, build_space

VIEW_FQN = "workspace.sb.opportunities_metrics"


def _domain():
    return DomainOntology(domain="AI Sample", metrics=[
        DomainMetric(name="Revenue Won", business_rules=["Exclude test accounts", "Counts only deals marked Won"]),
        DomainMetric(name="Case Count", business_rules=["One row per support case"]),
        DomainMetric(name="Not Deployed", business_rules=["Anything"]),
    ], concepts=[DomainConcept(name="Churn", description="A customer with no order in 90 days.")])


DEPLOYED = {"revenue won": ("opportunities_metrics", "revenue_won", "SUM(value) FILTER (WHERE status = 'Won')"),
            "case count": ("cases_metrics", "case_count", "COUNT(1)")}


def test_contradiction_check():
    assert contradicts("Exclude test accounts", "SUM(value)")
    assert not contradicts("Exclude test accounts", "SUM(value) FILTER (WHERE test = false)")
    assert not contradicts("One row per support case", "COUNT(1)")        # no filter described


def test_business_notes_are_advisory_and_contradictions_are_held():
    d = build_dictionary([_domain()], {**DEPLOYED, "case count": ("cases_metrics", "case_count", "COUNT(1)")}, [],
                         views_in_space=[VIEW_FQN], expression_at=lambda r, v, m: None)
    assert "ADVISORY" in d.instruction and "not security rules" in d.instruction
    assert "Revenue Won: Exclude test accounts" in d.instruction             # its definition has a filter
    assert "Case Count: One row per support case" in d.instruction
    assert "Term 'Churn': A customer with no order in 90 days." in d.instruction
    assert "Not Deployed" not in d.instruction                               # not in the deployed views
    held = build_dictionary([DomainOntology(domain="x", metrics=[DomainMetric(name="Case Count",
                                                                            business_rules=["Exclude closed cases"])])],
                            DEPLOYED, [], views_in_space=[], expression_at=lambda r, v, m: None)
    assert held.rules_held and held.rules_held[0]["rule"] == "Exclude closed cases" and not held.instruction


def _cert(question="Revenue won by region?", rev=3, view="opportunities_metrics"):
    return {"question": question, "sql": "SELECT 1", "view": view, "measure": "revenue_won",
            "measure_label": "Revenue Won", "plan_revision": rev, "certified_at": "2026-12-09"}


def test_certified_queries_only_while_the_measure_is_unchanged():
    now_expr = DEPLOYED["revenue won"][2]
    same = build_dictionary([], DEPLOYED, [_cert()], views_in_space=[VIEW_FQN],
                            expression_at=lambda r, v, m: now_expr)
    assert [e["question"] for e in same.examples] == ["Revenue won by region?"]
    changed = build_dictionary([], DEPLOYED, [_cert()], views_in_space=[VIEW_FQN],
                               expression_at=lambda r, v, m: "SUM(old)")
    assert not changed.examples and "needs re-check" in changed.examples_held[0]["reason"]
    unknown = build_dictionary([], DEPLOYED, [_cert()], views_in_space=[VIEW_FQN], expression_at=lambda r, v, m: None)
    assert not unknown.examples
    outside = build_dictionary([], DEPLOYED, [_cert(view="other_metrics")], views_in_space=[VIEW_FQN],
                               expression_at=lambda r, v, m: now_expr)
    assert "not in this space" in outside.examples_held[0]["reason"]


def _model():
    item = DeployedItem(name="revenue_won", display_name="Revenue Won")
    view = DeployedView(view="opportunities_metrics", fqn=VIEW_FQN, readiness="real", plan_revision=3,
                        comment="Opportunities", fields=(DeployedItem(name="region", display_name="Region"),),
                        measures=(item,), approximate=())
    return DeployedModel(project_id="p", model_key="", views=[view])


def test_switch_off_leaves_the_space_byte_identical():
    plain = build_space(_model(), BuildOptions(model_label="AI"))
    again = build_space(_model(), BuildOptions(model_label="AI", example_sqls=[], dictionary_report=None))
    assert plain.checksum == again.checksum and "example_question_sqls" not in plain.serialized_space["instructions"]


def test_examples_and_report_go_into_the_space_when_on():
    spec = build_space(_model(), BuildOptions(model_label="AI", extra_instruction="Business notes …",
                                              example_sqls=[{"question": "Q?", "sql": "SELECT 1"}],
                                              dictionary_report={"rules_sent": []}))
    ex = spec.serialized_space["instructions"]["example_question_sqls"]
    assert ex[0]["question"] == ["Q?"] and ex[0]["sql"] == ["SELECT 1"] and len(ex[0]["id"]) == 32
    assert spec.as_dict()["dictionary"] == {"rules_sent": []}
    assert "Business notes" in spec.serialized_space["instructions"]["text_instructions"][0]["content"][0]


def test_switch_reading():
    from semabridge.api.controllers.databricks_genie_controller import dictionary_on

    assert not dictionary_on({}) and not dictionary_on(None) and not dictionary_on({"genie_dictionary": "false"})
    assert dictionary_on({"genie_dictionary": True}) and dictionary_on({"genie_dictionary": "true"})


# --- certification ----------------------------------------------------------------------------------

@pytest.fixture
def store(monkeypatch):
    from semabridge.ai.bi_truth import suite

    state = {"cases": [{"id": "c1", "platform": "databricks", "project_id": "p", "model_key": "", "status": "approved"}],
             "runs": []}
    monkeypatch.setattr(suite, "_store", lambda: (lambda: state, lambda s: None))
    return state


def _run(state, outcome="pass", reference=None):
    state["runs"].append({"id": "r1", "platform": "databricks", "project_id": "p", "model_key": "", "ran_at": "t",
                          "context": {"plan_revision": 3},
                          "reference": reference or {"engine": "Power BI Desktop", "kind": "live", "power_bi": True},
                          "results": [{"case_id": "c1", "question": "Revenue won?", "expected_sql": "SELECT 1",
                                       "view": "opportunities_metrics", "measure": "revenue_won",
                                       "measure_label": "Revenue Won", "kind": "total",
                                       "semantic": {"outcome": outcome, "rows": [{}]}, "reference_label": "Power BI"}]})


def test_certify_keeps_method_and_provenance(store):
    from semabridge.ai.bi_truth import suite

    _run(store)
    rec = suite.certify("p", "", "databricks", "r1", "c1", user="u1")
    assert rec["method"] == "metric view SQL vs Power BI" and rec["plan_revision"] == 3 and rec["run_id"] == "r1"
    assert rec["certified_by"] == "u1" and store["cases"][0]["certified"] == rec
    assert suite.uncertify("p", "", "databricks", "c1") and "certified" not in store["cases"][0]


def test_only_a_power_bi_match_can_certify(store):
    from semabridge.ai.bi_truth import suite

    _run(store, outcome="fail")
    with pytest.raises(suite.CertifyError, match="did not match"):
        suite.certify("p", "", "databricks", "r1", "c1")
    store["runs"].clear()
    _run(store, reference={"engine": "Baseline", "kind": "baseline", "power_bi": False})
    with pytest.raises(suite.CertifyError, match="only a comparison against Power BI"):
        suite.certify("p", "", "databricks", "r1", "c1")


def test_business_sample_questions_only_when_switched_on():
    gen = DeployedItem(name="sum_of_value", display_name="SUM_OF_VALUE")
    real = DeployedItem(name="revenue_won", display_name="Revenue Won")
    key = DeployedItem(name="account_id", display_name="AccountID")
    region = DeployedItem(name="region", display_name="Region")
    view = DeployedView(view="v", fqn="w.s.v", readiness="real", plan_revision=1, comment="", fields=(key, region),
                        measures=(gen, real), approximate=())
    model = DeployedModel(project_id="p", model_key="", views=[view])
    off = build_space(model, BuildOptions(model_label="AI"))
    on = build_space(model, BuildOptions(model_label="AI", business_questions=True))
    q = lambda spec: spec.serialized_space["config"]["sample_questions"][0]["question"][0]   # noqa: E731
    assert q(off) == "What is SUM_OF_VALUE by AccountID?"          # unchanged without the switch
    assert q(on) == "What is Revenue Won by Region?"


def test_hand_written_measures_are_named_in_the_space_instruction():
    view = DeployedView(view="v", fqn="w.s.v", readiness="real", plan_revision=1, comment="",
                        fields=(DeployedItem(name="region", display_name="Region"),),
                        measures=(DeployedItem(name="fixed_rank", display_name="Fixed Rank"),), approximate=(),
                        custom=("fixed_rank",))
    spec = build_space(DeployedModel(project_id="p", model_key="", views=[view]), BuildOptions(model_label="AI"))
    text = spec.serialized_space["instructions"]["text_instructions"][0]["content"][0]
    assert "Measures written by hand" in text and "v.fixed_rank" in text
    plain = DeployedView(view="v", fqn="w.s.v", readiness="real", plan_revision=1, comment="",
                         fields=view.fields, measures=view.measures, approximate=())
    spec2 = build_space(DeployedModel(project_id="p", model_key="", views=[plain]), BuildOptions(model_label="AI"))
    assert "written by hand" not in spec2.serialized_space["instructions"]["text_instructions"][0]["content"][0]


def test_the_plan_snapshot_of_a_deployed_revision_is_read_first(tmp_path):
    import json

    from semabridge.target_backends.databricks.deployed_views import _plan_of_revision

    (tmp_path / "views" / "3").mkdir(parents=True)
    (tmp_path / "views" / "3" / "plan.json").write_text(json.dumps({"meta": {"revision": 3}, "views": [{"name": "x"}]}))
    (tmp_path / "databricks_view_plan.json").write_text(json.dumps({"meta": {"revision": 9}}))   # moved on
    assert _plan_of_revision(tmp_path, 3)["views"] == [{"name": "x"}]
    assert _plan_of_revision(tmp_path, 4) is None
