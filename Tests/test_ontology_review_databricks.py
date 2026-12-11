"""Wizard step 4 for Databricks projects: each model compared only with its own
dictionary, DAX with DAX, readable aggregation text -- and the Snowflake review
exactly as before (no rule from one target reaches the other)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from semabridge.intermediate.models import OSIAggregationType
from semabridge.ontology import review_databricks
from semabridge.ontology.models import DomainMetric, DomainOntology
from semabridge.ontology.quality import analyze_source_metrics, source_metrics_from_osi


def _metric(name, dax=None, column=None, dataset="Sales", agg=OSIAggregationType.SUM):
    return SimpleNamespace(unique_name=name, expression=dax, label=name, description=None, dataset=dataset,
                           source_column=column, aggregation=agg)


def _model(label, *metrics):
    return SimpleNamespace(label=label, unique_name=label, metrics=list(metrics))


SALES = _model("Store_Sales", _metric("TotalSales", "SUM(Sales[Amount])"), _metric("Units", "SUM(Sales[Qty])"),
               _metric("SUM_OF_YEAR", column="YEAR", dataset="Time"))
OWN = DomainOntology(domain="Multi Prefix · Store_Sales", id="d_own", source_project_id="proj-x",
                     source_model_id="store_sales", metrics=[
    DomainMetric(name="TotalSales", dax_expression="SUM(Sales[Amount])", sql_expression='SUM(SALES."AMOUNT"::FLOAT)'),
    DomainMetric(name="Units", dax_expression="SUM(Sales[Qty]) * 2", sql_expression='SUM(SALES."QTY")'),
])
OTHER_PROJECT = DomainOntology(domain="SnowTest", metrics=[
    DomainMetric(name="TotalSales", sql_expression='CASE WHEN (Sales."A") IS NULL THEN NULL END')])


# Same project, other model / shared / other project: must never reach Store_Sales.
OTHER_MODEL = DomainOntology(domain="Multi Prefix · AI Sample", id="d_ai", source_project_id="proj-x",
                             source_model_id="ai_sample", metrics=[DomainMetric(name="Units", dax_expression="COUNT(X[Y])")])
SHARED = DomainOntology(domain="Multi Prefix shared", id="d_shared", source_project_id="proj-x",
                        metrics=[DomainMetric(name="Units", dax_expression="999")])
ELSEWHERE = DomainOntology(domain="Other project · Store_Sales", id="d_else", source_project_id="proj-y",
                           source_model_id="store_sales", metrics=[DomainMetric(name="Units", dax_expression="1")])


@pytest.fixture
def store(monkeypatch):
    from semabridge.ontology.store import ontology_store

    asked = []
    monkeypatch.setattr(ontology_store, "reload_from_disk", lambda: None)
    monkeypatch.setattr(ontology_store, "get_project_attachments", lambda pid: {"models": {}, "shared": ["d_shared"]})
    monkeypatch.setattr(ontology_store, "domains_for",
                        lambda pid, mid=None, **k: asked.append((pid, mid)) or [OWN, OTHER_MODEL, SHARED, ELSEWHERE])
    monkeypatch.setattr(ontology_store, "get_federated_ontology",
                        lambda: SimpleNamespace(domains={"own": OWN, "other": OTHER_PROJECT}))
    return asked


def test_databricks_compares_each_model_with_its_own_dictionary_dax_with_dax(store):
    out = review_databricks.analyze([SALES], "proj-x")
    assert store == [("proj-x", "store_sales")]                          # its own dictionary, per model
    conflicts = {c["name"]: c for c in out["conflicts"]}
    assert set(conflicts) == {"Units"}                                   # real DAX difference only
    assert conflicts["Units"]["existing"]["expression"] == "SUM(Sales[Qty]) * 2"     # DAX shown, not SQL
    assert {g["name"] for g in out["governed"]} == {"TotalSales"}         # same DAX: governed
    assert out["summary"]["scope"] == "per_model"


def test_databricks_aggregation_text_is_readable():
    exprs = {m.name: m.expression for m in review_databricks.source_metrics(SALES)}
    assert exprs["SUM_OF_YEAR"] == "SUM(Time[YEAR])"


def test_a_new_databricks_project_compares_only_its_own_measures(store):
    out = review_databricks.analyze([SALES], None)
    assert out["conflicts"] == [] and out["governed"] == [] and store == []


def test_snowflake_review_is_exactly_as_before(store):
    """Snowflake keeps comparing against every project's dictionary on SQL, and keeps
    its aggregation text: the Databricks rules never apply to it."""
    from semabridge.api.services.ontology_review_service import analyze

    out = analyze([SALES])
    assert {c["name"] for c in out["conflicts"]} == {"TotalSales", "Units"}       # SQL vs DAX, as today
    legacy = {m.name: m.expression for m in source_metrics_from_osi(SALES)}
    assert legacy["SUM_OF_YEAR"].startswith("OSIAGGREGATIONTYPE")              # unchanged Snowflake text
    assert store == []                                                          # never per-model lookups


def test_default_comparison_is_unchanged():
    metrics = source_metrics_from_osi(SALES)
    fed = SimpleNamespace(domains={"own": OWN})
    assert analyze_source_metrics(metrics, fed) == analyze_source_metrics(metrics, fed, compare_on="sql")


def test_the_target_decides_and_a_saved_projects_stored_target_wins(monkeypatch):
    from semabridge.api.routers import domain_ontology_router as r
    from semabridge.api.services import target_features

    monkeypatch.setattr(target_features, "stored_target_type", lambda pid: "snowflake")
    assert r._review_target("proj-1", "databricks") == "snowflake"
    assert r._review_target(None, "Databricks") == "databricks"
    assert r._review_target("preview", None) is None


def test_run_analysis_routes_by_target(monkeypatch, store):
    from semabridge.api.services import ontology_review_service as svc

    async def read(*a, **k):
        return [SALES], []

    monkeypatch.setattr(svc, "read_source_models", read)
    monkeypatch.setattr(svc, "_cache_put", lambda models: "a1")
    dbx = asyncio.run(svc.run_analysis({}, [], "proj-x", target_type="databricks"))
    sf = asyncio.run(svc.run_analysis({}, [], "proj-x"))
    assert dbx["summary"]["scope"] == "per_model" and "scope" not in sf["summary"]
    assert len(sf["conflicts"]) == 2 and len(dbx["conflicts"]) == 1


def test_only_the_models_own_dictionary_counts(store):
    """Another model's, the project's shared and another project's dictionaries are ignored."""
    from semabridge.ontology.review_databricks import own_model_domains

    assert [d.id for d in own_model_domains("proj-x", "Store_Sales")] == ["d_own"]
    assert [d.id for d in own_model_domains("proj-x", "ai_sample")] == ["d_ai"]
    assert own_model_domains("preview", "store_sales") == [] and own_model_domains("proj-x", "") == []


def test_an_attached_dictionary_counts_for_its_model_only(store, monkeypatch):
    from semabridge.ontology.review_databricks import own_model_domains
    from semabridge.ontology.store import ontology_store

    monkeypatch.setattr(ontology_store, "get_project_attachments",
                        lambda pid: {"models": {"store_sales": ["d_shared"]}, "shared": []})
    assert {d.id for d in own_model_domains("proj-x", "store_sales")} == {"d_own", "d_shared"}
    assert [d.id for d in own_model_domains("proj-x", "ai_sample")] == ["d_ai"]


def test_findings_are_tagged_with_their_model(store):
    ai = _model("AI_Sample", _metric("Units", "COUNT(X[Z])"))
    out = review_databricks.analyze([SALES, ai], "proj-x")
    assert [m["id"] for m in out["models"]] == ["store_sales", "ai_sample"]
    assert {(c["name"], c["model_id"]) for c in out["conflicts"]} == {("Units", "store_sales"), ("Units", "ai_sample")}
    assert all(g["model_id"] for g in out["glossary_gaps"])
    assert out["summary"]["measures_found"] == 4


def test_genie_gets_only_its_models_dictionary(store, monkeypatch):
    from semabridge.api.controllers import databricks_genie_controller as ctl
    from semabridge.target_backends.databricks import active_plans
    from semabridge.target_backends.databricks.genie import dictionary

    monkeypatch.setattr(active_plans, "saved_config", lambda pid: {})
    monkeypatch.setattr(active_plans, "model_slots", lambda cfg: [
        {"model_key": "SB_SALES", "source_entry": "uploads/Store_Sales.pbix"},
        {"model_key": "SB_AI", "source_entry": "uploads/AI_Sample.pbix"}])
    assert [d.id for d in dictionary.own_domains("proj-x", ctl._source_entry("proj-x", "sb_sales"))] == ["d_own"]
    assert [d.id for d in dictionary.own_domains("proj-x", ctl._source_entry("proj-x", "SB_AI"))] == ["d_ai"]
    assert ctl._source_entry("proj-x", "SB_UNKNOWN") is None
    assert dictionary.own_domains("proj-x", None) == []


def test_genie_gets_nothing_when_the_settings_cant_be_read(monkeypatch):
    from semabridge.api.controllers import databricks_genie_controller as ctl
    from semabridge.target_backends.databricks import active_plans

    def boom(pid):
        raise OSError("unreadable")

    monkeypatch.setattr(active_plans, "saved_config", boom)
    assert ctl._source_entry("proj-x", "SB_SALES") is None


# ---------------------------------------------------------------------------
# Wizard: dictionaries saved in step 4 BEFORE the project existed are linked to
# the new project and to their own model (Databricks only).
# ---------------------------------------------------------------------------

@pytest.fixture
def claim_store(monkeypatch, tmp_path):
    from semabridge.ontology.store import ontology_store

    monkeypatch.setattr(review_databricks, "_drafts_path", lambda: tmp_path / "_wizard_drafts.json")
    doms = {
        "single": DomainOntology(domain="Fabric HR Test", id="single"),
        "m_a": DomainOntology(domain="New · A", id="m_a", source_model_id="model_a"),
        "m_b": DomainOntology(domain="New · B", id="m_b", source_model_id="model_b"),
        "foreign": DomainOntology(domain="Other", id="foreign", source_project_id="proj-other"),
        "stray": DomainOntology(domain="Stray", id="stray", source_model_id="not_in_project"),
        "legacy": DomainOntology(domain="Legacy draft", id="legacy"),
        "mine_done": DomainOntology(domain="Done", id="mine_done", source_project_id="proj-new",
                                    source_model_id="model_a"),
    }
    log = {"saved": {}, "model": [], "shared": []}

    def _save(dom, save_to_disk=True, original=None, **_k):
        doms[dom.id] = dom
        log["saved"][dom.id] = dom

    monkeypatch.setattr(ontology_store, "get_domain", lambda key: doms.get(key))
    monkeypatch.setattr(ontology_store, "add_or_update_domain", _save)
    monkeypatch.setattr(ontology_store, "attach_model_domain", lambda p, m, d: log["model"].append((p, m, d)))
    monkeypatch.setattr(ontology_store, "attach_shared_domain", lambda p, d: log["shared"].append((p, d)))
    review_databricks.record_wizard_drafts(["single", "m_a", "m_b", "stray"], "alice")
    return log


def _claim(*a, **k):
    return {r["id"]: r for r in review_databricks.claim_reviewed_domains(*a, **k)}


def test_single_model_project_dictionary_gets_project_and_its_model(claim_store):
    out = review_databricks.claim_reviewed_domains("proj-hr", ["single"], ["Human Resources Sample PBIX 2"],
                                                   user_id="alice", auth_enabled=True)
    assert [(r["id"], r["model_id"], r["status"]) for r in out] == [
        ("single", "human_resources_sample_pbix_2", "attached_to_model")]
    saved = claim_store["saved"]["single"]
    assert (saved.source_project_id, saved.source_model_id) == ("proj-hr", "human_resources_sample_pbix_2")
    assert claim_store["model"] == [("proj-hr", "human_resources_sample_pbix_2", "single")]
    assert review_databricks.wizard_draft("single") is None             # claimed: no longer a draft


def test_multi_model_project_every_dictionary_to_its_own_model(claim_store):
    out = _claim("proj-new", ["m_a", "m_b"], ["model_a", "model_b"], user_id="alice", auth_enabled=True)
    assert {k: (v["model_id"], v["status"]) for k, v in out.items()} == {
        "m_a": ("model_a", "attached_to_model"), "m_b": ("model_b", "attached_to_model")}
    assert claim_store["model"] == [("proj-new", "model_a", "m_a"), ("proj-new", "model_b", "m_b")]


def test_ambiguous_is_reported_never_shared_never_guessed(claim_store):
    out = _claim("proj-new", ["single", "stray", "foreign", "missing", "legacy"], ["model_a", "model_b"])
    assert out["single"]["status"] == "needs_model"       # no model named, two models: not guessed
    assert out["stray"]["status"] == "needs_model"        # its model is not one of the project's
    assert out["foreign"]["status"] == "other_project"
    assert out["missing"]["status"] == "unknown_domain"
    assert out["legacy"]["status"] == "not_a_wizard_draft"   # never claimable by id alone
    assert claim_store["shared"] == [] and claim_store["model"] == [] and claim_store["saved"] == {}
    assert review_databricks.wizard_draft("single") is not None      # still waiting to be linked


def test_only_the_user_who_saved_the_draft_can_claim_it(claim_store):
    out = _claim("proj-hr", ["single"], ["hr"], user_id="mallory", auth_enabled=True)
    assert out["single"]["status"] == "not_yours"
    assert claim_store["saved"] == {} and claim_store["model"] == []
    assert _claim("proj-hr", ["single"], ["hr"], user_id="alice", auth_enabled=True)["single"]["status"] \
        == "attached_to_model"


def test_user_choice_links_an_ambiguous_draft_but_never_re_files_a_model(claim_store):
    out = _claim("proj-new", ["single", "m_a"], ["model_a", "model_b"],
                 assignments={"single": "model_b", "m_a": "model_b"})
    assert (out["single"]["model_id"], out["single"]["status"]) == ("model_b", "attached_to_model")
    assert out["m_a"]["status"] == "needs_model"            # it was saved from model_a: never moved


def test_retry_after_a_partial_link_finishes_it(claim_store):
    out = _claim("proj-new", ["mine_done"], ["model_a", "model_b"])
    assert out["mine_done"]["status"] == "already_linked"
    assert claim_store["model"] == [("proj-new", "model_a", "mine_done")]
    assert claim_store["saved"] == {}                       # nothing to stamp again


def test_unlinked_drafts_lists_only_this_users_unclaimed_drafts(claim_store):
    review_databricks.record_wizard_drafts(["legacy"], "bob")
    _claim("proj-new", ["m_a"], ["model_a", "model_b"], user_id="alice", auth_enabled=True)
    ids = [d["id"] for d in review_databricks.unlinked_wizard_drafts("alice", auth_enabled=True)]
    assert sorted(ids) == ["m_b", "single", "stray"]        # m_a claimed; legacy is bob's


def test_claim_needs_a_real_project():
    out = review_databricks.claim_reviewed_domains("preview", ["single"], ["m"])
    assert [r["status"] for r in out] == ["no_project"]


def test_claim_endpoint_is_databricks_only(monkeypatch):
    from fastapi import HTTPException
    from semabridge.api.routers import domain_ontology_router as r

    monkeypatch.setattr(r, "_review_access", lambda request, pid: None)
    called = []
    monkeypatch.setattr(review_databricks, "claim_reviewed_domains", lambda *a, **k: called.append((a, k)) or [])
    req = r.ReviewClaimRequest(project_id="proj-sf", domain_ids=["d"])
    monkeypatch.setattr(r, "_review_target", lambda pid, requested: "snowflake")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(r.claim_review_domains(req, SimpleNamespace(state=SimpleNamespace())))
    assert exc.value.status_code == 409 and called == []          # Snowflake: refused, nothing changed
    with pytest.raises(HTTPException) as exc:
        asyncio.run(r.claim_review_domains(r.ReviewClaimRequest(project_id="preview"), None))
    assert exc.value.status_code == 422
    monkeypatch.setattr(r, "_review_target", lambda pid, requested: "databricks")
    monkeypatch.setattr(r, "_project_model_ids", lambda pid: ["model_a"])
    assert asyncio.run(r.claim_review_domains(req, SimpleNamespace(state=SimpleNamespace()))) \
        == {"project_id": "proj-sf", "results": []}
    assert called[0][0] == ("proj-sf", ["d"], ["model_a"])


@pytest.mark.parametrize("target, recorded", [("databricks", True), ("snowflake", False), (None, False)])
def test_wizard_save_records_a_draft_only_for_databricks(monkeypatch, tmp_path, target, recorded):
    from semabridge.api.routers import domain_ontology_router as r

    monkeypatch.setattr(review_databricks, "_drafts_path", lambda: tmp_path / "_wizard_drafts.json")
    saved = {"success": True, "domain": "D", "id": "d1"}

    async def _fake(req, request):
        return dict(saved)

    monkeypatch.setattr(r, "_apply_review", _fake)
    req = r.ReviewApplyRequest(domain_name="D", project_id="preview", target_type=target)
    out = asyncio.run(r.apply_review(req, SimpleNamespace(state=SimpleNamespace())))
    assert out == saved                                            # the save's answer is unchanged
    assert (review_databricks.wizard_draft("d1") is not None) is recorded
