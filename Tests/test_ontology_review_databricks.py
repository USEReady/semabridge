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
