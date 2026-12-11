"""Multi-pbix name prefixes (Databricks) and Genie space naming + the same-model guard.

* Multi-pbix models: metric views and placeholder tables get the model's prefix
  (north_sales_metrics, north_sales); real source tables never do. Single-model
  projects and models deployed before prefixes existed keep plain names.
* The naming policy is decided once and kept (deploy records), through
  deploy -> re-plan -> partial deploy -> new table.
* Genie: "SemaBridge: <model name> (<catalog>.<schema>)"; no second space for the
  same pbix (fingerprint) in the same workspace, verified against Genie.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from semabridge.sml.models import (
    Cardinality,
    CrossFilterDirection,
    SMLColumn,
    SMLDataset,
    SMLMetric,
    SMLModel,
    SMLRelationship,
)
from semabridge.target_backends.databricks.deploy import names as dnames
from semabridge.target_backends.databricks.deploy.names import (
    name_prefix_for,
    names_from_bundle_views,
    naming_policy,
    reserved_from_rows,
)
from semabridge.target_backends.databricks.planner import PlannerSettings, plan_metric_views
from semabridge.target_backends.databricks.planner.names import prefixed_name, view_names
from semabridge.target_backends.databricks.tables import UcTable, plan_tables

# --- model builders (as in test_databricks_planner) ----------------------------------------------


def col(name: str) -> SMLColumn:
    return SMLColumn(unique_name=name, label=name)


def table(name: str, *cols, fact: bool = False) -> SMLDataset:
    return SMLDataset(unique_name=name, label=name, columns=[col(c) for c in cols], is_fact=fact)


def rel(many, many_col, one, one_col) -> SMLRelationship:
    return SMLRelationship(unique_name=f"{many}_{one}_{many_col}", from_dataset=many, from_columns=[many_col],
                           to_dataset=one, to_columns=[one_col], cardinality=Cardinality("many-to-one"),
                           is_active=True, cross_filter=CrossFilterDirection.SINGLE)


def measure(name, home, dax, sql) -> SMLMetric:
    return SMLMetric(unique_name=name, label=name, dataset=home, expression=dax, sql_expression=sql,
                     sync_enabled=True, advisory_categories=[], sync_failure_reason=None)


REVENUE = measure("Total Revenue", "Sales", "SUM(Sales[Amount])", "SUM(SALES.`AMOUNT`::DOUBLE)")
CAPACITY = measure("Total Capacity", "Store", "SUM(Store[Capacity])", "SUM(STORE.`CAPACITY`::DOUBLE)")
RETURNS = measure("Total Returns", "Returns", "SUM(Returns[Qty])", "SUM(RETURNS.`QTY`::DOUBLE)")


def store_sales(extra_returns: bool = False) -> SMLModel:
    tables = [table("Store", "StoreID", "StoreName", "Capacity"),
              table("Sales", "SaleID", "StoreID", "Amount", fact=True)]
    rels = [rel("Sales", "StoreID", "Store", "StoreID")]
    measures = [REVENUE, CAPACITY]
    if extra_returns:
        tables.append(table("Returns", "ReturnID", "StoreID", "Qty", fact=True))
        rels.append(rel("Returns", "StoreID", "Store", "StoreID"))
        measures.append(RETURNS)
    return SMLModel(unique_name="m", datasets=tables, relationships=rels, metrics=measures)


def all_stubs(mdl):
    return plan_tables(mdl, {}, source_schemas=[("w", "s")], on_missing_source="stub")


def settings(prefix: Optional[str] = None, **kw) -> PlannerSettings:
    naming = {"policy": "prefixed", "prefix": prefix, "decided_by": "test"} if prefix else {}
    return PlannerSettings(output_catalog="w", output_schema="s", name_prefix=prefix, naming=naming, **kw)


def names_of(result) -> Dict[str, Any]:
    plan = result.as_dict()
    return {"views": sorted(v["name"] for v in plan["views"]),
            "tables": sorted(t["name"] for t in plan["tables"] if t["status"] != "bound")}


# --- the prefix itself ----------------------------------------------------------------------------


def test_prefix_is_naming_v2_and_never_empty_or_illegal():
    assert name_prefix_for("NORTH") == "north"
    assert name_prefix_for("SALES2") == "sales2"
    assert name_prefix_for("ARTIFICIAL_INTELLIGENCE_SAMPLE_2") == "artificial_intelligence_sample_2"
    assert name_prefix_for("2024_SALES") == "m_2024_sales"          # never starts with a digit
    assert name_prefix_for("METADATA_X").startswith("m_")            # protected Databricks prefix avoided
    assert name_prefix_for("") is None and name_prefix_for(None) is None   # single-model project
    long = name_prefix_for("A" * 300)
    assert len(long) <= 48 and long == name_prefix_for("A" * 300)    # bounded and stable


def test_namespaces_stay_unique_after_databricks_normalization():
    from semabridge.utils.project_models import assign_physical_namespaces

    spaces = assign_physical_namespaces(["Sales", "Sales", "Sales West", "SALES_WEST_2", "Store-Sales", "store sales"])
    prefixes = [name_prefix_for(n) for n in spaces]
    assert len(set(prefixes)) == len(prefixes)
    for a in prefixes:                                       # <a>_<x> can never equal <b>_<y>
        assert not any(b != a and b.startswith(f"{a}_") for b in prefixes)


def test_long_names_keep_the_metrics_suffix():
    name = prefixed_name("north", "t" * 300, "_metrics", ("view", "T"))
    assert len(name) <= 255 and name.endswith("_metrics") and name.startswith("north_")
    assert name == prefixed_name("north", "t" * 300, "_metrics", ("view", "T"))   # stable


# --- planner: views and placeholders --------------------------------------------------------------


def test_single_model_names_are_unchanged():
    r = plan_metric_views(store_sales(), all_stubs(store_sales()), settings())
    assert names_of(r) == {"views": ["sales_metrics", "store_metrics"], "tables": ["sales", "store"]}
    assert "naming" not in r.as_dict()["settings"]             # single-model plans identical to before


def test_multi_pbix_model_prefixes_views_and_placeholders_only():
    r = plan_metric_views(store_sales(), all_stubs(store_sales()), settings("north"))
    assert names_of(r) == {"views": ["north_sales_metrics", "north_store_metrics"],
                           "tables": ["north_sales", "north_store"]}
    assert r.as_dict()["settings"]["naming"]["prefix"] == "north"
    v = r.view("north_sales_metrics")
    assert v.fields and not any(f.name.startswith("north") for f in v.fields)   # fields keep their names
    assert {m.name for m in v.measures} == {"total_revenue"}


def test_real_source_tables_are_never_prefixed():
    mdl = store_sales()
    uc = {("w", "s"): {"SALES": UcTable("w", "s", "sales", columns={
        "SALEID": ("SaleID", "BIGINT"), "STOREID": ("StoreID", "BIGINT"), "AMOUNT": ("Amount", "DOUBLE")})}}
    r = plan_metric_views(mdl, plan_tables(mdl, uc, source_schemas=[("w", "s")], on_missing_source="stub"),
                          settings("north"))
    tables = {t["dataset"]: t for t in r.as_dict()["tables"]}
    assert tables["Sales"]["status"] == "bound" and tables["Sales"]["name"] == "sales"
    assert tables["Store"]["name"] == "north_store"


def test_two_pbix_with_the_same_tables_never_clash():
    a = names_of(plan_metric_views(store_sales(), all_stubs(store_sales()), settings("north")))
    b = names_of(plan_metric_views(store_sales(), all_stubs(store_sales()), settings("south")))
    assert not (set(a["views"]) | set(a["tables"])) & (set(b["views"]) | set(b["tables"]))


def test_prefixed_collision_fallback_keeps_the_prefix():
    out, _ = view_names(["Sales", "SALES"], {}, prefix="north")
    assert sorted(out.values()) == ["north_sales_2_metrics", "north_sales_metrics"]


# --- full lifecycle: deploy -> re-plan -> partial deploy -> new table -----------------------------


def _deploy(result, views: Optional[List[str]] = None) -> Dict[str, Any]:
    """The reserved names a deploy of these views (and every placeholder) would record."""
    plan = result.as_dict()
    done = views if views is not None else [v["name"] for v in plan["views"]]
    rows = names_from_bundle_views(plan["views"], done, plan["tables"],
                                   [t["dataset"] for t in plan["tables"] if t["status"] != "bound"])
    return reserved_from_rows(rows)


def test_lifecycle_keeps_prefixed_names_stable(monkeypatch):
    mdl = store_sales()
    first = plan_metric_views(mdl, all_stubs(mdl), settings("north"))
    reserved = _deploy(first)
    # cache cleared, history only: the policy comes back from the deploy record
    history = [{"status": "succeeded", "naming": {"policy": "prefixed", "prefix": "north"}}]
    monkeypatch.setattr("semabridge.target_backends.databricks.deploy.store.naming_history", lambda p, k: history)
    pol = naming_policy("proj", "NORTH")
    assert pol["policy"] == "prefixed" and pol["prefix"] == "north" and pol["decided_by"] == "deploy_history"
    again = plan_metric_views(mdl, all_stubs(mdl), settings(pol["prefix"], **reserved))
    assert names_of(again) == names_of(first)
    # partial deploy (only one view recorded): re-plan is still identical
    partial = _deploy(first, views=["north_sales_metrics"])
    assert names_of(plan_metric_views(mdl, all_stubs(mdl), settings("north", **partial))) == names_of(first)
    # a new table later: its objects are prefixed too; existing names unchanged
    bigger = store_sales(extra_returns=True)
    grown = names_of(plan_metric_views(bigger, all_stubs(bigger), settings("north", **reserved)))
    assert set(names_of(first)["views"]) <= set(grown["views"]) and "north_returns_metrics" in grown["views"]
    assert "north_returns" in grown["tables"]


def test_prefixed_placeholders_are_recognised_as_semabridge_tables():
    """A deployed north_sales placeholder is never bound as real source data (recognised by its
    deploy record + Unity Catalog id, not by its name): the dataset stays a placeholder."""
    mdl = store_sales()
    cols = {"SALEID": ("sale_id", "BIGINT"), "STOREID": ("store_id", "BIGINT"), "AMOUNT": ("amount", "DOUBLE")}
    uc = {("w", "s"): {"NORTH_SALES": UcTable("w", "s", "north_sales", columns=cols, table_id="uc-1")}}
    plan = plan_tables(mdl, uc, source_schemas=[("w", "s")], on_missing_source="stub",
                       semabridge_tables={"w.s.north_sales": ""})
    assert {b.dataset: b.action for b in plan.bindings}["Sales"] == "stub"


# --- the naming policy -----------------------------------------------------------------------------


@pytest.fixture
def history(monkeypatch):
    state: Dict[str, Any] = {"runs": [], "owned": {}, "error": None}

    def naming_history(project_id, model_key):
        if state["error"]:
            raise state["error"]
        return list(state["runs"])

    monkeypatch.setattr("semabridge.target_backends.databricks.deploy.store.naming_history", naming_history)
    monkeypatch.setattr("semabridge.target_backends.databricks.deploy.store.owned_objects",
                        lambda p, k: dict(state["owned"]))
    return state


def test_policy_new_multi_model_is_prefixed_single_model_plain(history):
    assert naming_policy("p", "") == {"policy": "plain", "prefix": None, "decided_by": "single_model"}
    pol = naming_policy("p", "NORTH")
    assert pol["policy"] == "prefixed" and pol["prefix"] == "north" and pol["decided_by"] == "new_model"


def test_policy_model_deployed_before_prefixes_stays_plain_forever(history):
    history["runs"] = [{"status": "succeeded", "naming": None}]
    history["owned"] = {"w.s.sales_metrics": {}, "w.s.sales": {}}
    assert naming_policy("p", "NORTH")["policy"] == "plain"
    assert naming_policy("p", "NORTH", cached={"policy": "prefixed", "prefix": "north"})["policy"] == "plain"


def test_policy_prefixed_model_is_kept_even_without_a_naming_record(history):
    """A prefixed model whose run summary came from reconcile (no naming record):
    its recorded objects all carry the prefix, so it stays prefixed."""
    history["runs"] = [{"status": "succeeded", "naming": None}]
    history["owned"] = {"w.s.north_sales_metrics": {}, "w.s.north_sales": {}}
    pol = naming_policy("p", "NORTH")
    assert pol == {"policy": "prefixed", "prefix": "north", "decided_by": "deployed_objects"}


def test_policy_recorded_prefix_wins_over_a_changed_namespace(history):
    history["runs"] = [{"status": "failed", "naming": None},
                       {"status": "succeeded", "naming": {"policy": "prefixed", "prefix": "north"}}]
    assert naming_policy("p", "NORTH2")["prefix"] == "north"


def test_policy_failed_runs_do_not_bind_and_unreadable_history_never_guesses(history):
    history["runs"] = [{"status": "failed", "naming": None}]
    assert naming_policy("p", "NORTH")["policy"] == "prefixed"
    history["error"] = RuntimeError("db down")
    # review fix G2: an unreadable history is never decided -- not even from the cache
    pol = naming_policy("p", "NORTH", cached={"policy": "prefixed", "prefix": "north"})
    assert pol == {"policy": "unknown", "prefix": None, "decided_by": "history_unreadable"}


def test_deploy_records_the_naming_it_used():
    from semabridge.target_backends.databricks.deploy.execute import DeployExecution

    class Store:
        summary = None

        def finish_run(self, run_id, status, summary):
            Store.summary = summary

        def journal(self, run_id):
            return []

    plan = {"settings": {"naming": {"policy": "prefixed", "prefix": "north", "decided_by": "new_model"}}}
    ex = DeployExecution({"run_id": "r1"}, plan=plan, live=None, write_client=lambda *_: None, store=Store())
    ex._finish("succeeded", {})
    assert Store.summary["naming"] == {"policy": "prefixed", "prefix": "north"}
    ex2 = DeployExecution({"run_id": "r2"}, plan={"settings": {}}, live=None, write_client=lambda *_: None,
                          store=Store())
    ex2._finish("succeeded", {})
    assert "naming" not in Store.summary                      # single-model deploys unchanged


# --- Genie: names ----------------------------------------------------------------------------------


def test_genie_title_has_the_model_name_and_location():
    from semabridge.target_backends.databricks.deployed_views import DeployedItem, DeployedModel, DeployedView
    from semabridge.target_backends.databricks.genie.space_builder import BuildOptions, build_space

    model = DeployedModel("p", "NORTH", views=[DeployedView(view="north_sales_metrics",
                                                             fqn="semabridge_dev.multi.north_sales_metrics",
                                                             readiness="real", plan_revision=1, comment="",
                                                             fields=(DeployedItem("region", "Region"),),
                                                             measures=(DeployedItem("rev", "Revenue"),))])
    spec = build_space(model, BuildOptions(model_label="North", location="semabridge_dev.multi"))
    assert spec.title == "SemaBridge: North (semabridge_dev.multi)"
    assert "'North'" in spec.description
    assert "'North'" in spec.serialized_space["instructions"]["text_instructions"][0]["content"][0]


def test_genie_model_label_is_unique_within_a_multi_pbix_project(monkeypatch):
    from semabridge.api import ai_wiring

    monkeypatch.setattr(ai_wiring, "_multi_models", lambda pid: [
        {"model_key": "SALES", "path": "a/abc_Sales.pbix", "name": "Sales"},
        {"model_key": "SALES2", "path": "b/Sales.pbix", "name": "Sales"},
        {"model_key": "NORTH", "path": "North.pbix", "name": "North"}])
    assert ai_wiring.genie_model_label("p", "SALES") == "Sales"
    assert ai_wiring.genie_model_label("p", "SALES2") == "Sales 2"
    assert ai_wiring.genie_model_label("p", "NORTH") == "North"


def test_genie_model_label_single_model_uses_the_pbix_name(monkeypatch):
    from semabridge.api import ai_wiring

    monkeypatch.setattr(ai_wiring, "_multi_models", lambda pid: [])
    monkeypatch.setattr(ai_wiring, "_project_pbix",
                        lambda pid, mk: "output/uploads/projects/p/3b26533e7b5b42fe82835ce43d7235c1_Store_Sales.pbix")
    assert ai_wiring.genie_model_label("p", "") == "Store_Sales"
    monkeypatch.setattr(ai_wiring, "_project_pbix", lambda pid, mk: None)
    assert ai_wiring.genie_model_label("p", "") == "Model"


# --- Genie: the same-model guard -------------------------------------------------------------------

from semabridge.target_backends.databricks.genie.client import GenieApiError  # noqa: E402
from semabridge.target_backends.databricks.genie.same_model import (  # noqa: E402
    SAME_MODEL_EXISTS,
    SAME_MODEL_UNVERIFIED,
    same_model_conflict,
)


class Genie:
    def __init__(self, spaces=(), error=None):
        self.spaces, self.error = set(spaces), error

    def get_space(self, space_id, include_serialized_space=True):
        if self.error:
            raise self.error
        if space_id not in self.spaces:
            raise GenieApiError("not found", http_status=404)
        return {"space_id": space_id}


def rec(project="A", model="", space="s1", fp="fp1", deleted=False):
    return {"project_id": project, "model_key": model, "space_id": space, "title": "t", "fingerprint": fp,
            "project_deleted": deleted}


def guard(records, genie, fp="fp1", visible=True, fingerprint_of=lambda p, m: None, project="B", model=""):
    return same_model_conflict(client=genie, records=records, project_id=project, model_key=model, fingerprint=fp,
                               fingerprint_of=fingerprint_of, project_label=lambda p: f"Proj {p}" if visible else None)


def test_same_pbix_elsewhere_is_refused_naming_the_project_only_if_visible():
    code, msg = guard([rec()], Genie({"s1"}))
    assert code == SAME_MODEL_EXISTS and "Project 'Proj A'" in msg
    code, msg = guard([rec()], Genie({"s1"}), visible=False)
    assert code == SAME_MODEL_EXISTS and msg.startswith("Another project") and "Proj A" not in msg


def test_different_pbix_with_the_same_name_is_not_a_conflict():
    assert guard([rec(fp="other")], Genie({"s1"})) is None


def test_unknown_identity_is_never_guessed_from_the_name():
    assert guard([rec()], Genie({"s1"}), fp=None) is None                       # this model unknown
    assert guard([rec(fp=None)], Genie({"s1"})) is None                         # theirs unknown, unrecoverable
    code, _ = guard([rec(fp=None)], Genie({"s1"}), fingerprint_of=lambda p, m: "fp1")   # recovered
    assert code == SAME_MODEL_EXISTS


def test_stale_records_deleted_spaces_and_deleted_projects():
    assert guard([rec()], Genie(set())) is None                                 # confirmed gone (404)
    # review fix G1: a deleted project's space that still EXISTS in Genie still counts
    code, msg = guard([rec(deleted=True)], Genie({"s1"}))
    assert code == SAME_MODEL_EXISTS and "deleted project" in msg and "Delete it in Genie" in msg
    assert guard([rec(deleted=True)], Genie(set())) is None                     # deleted project, space gone
    code, msg = guard([rec()], Genie(error=GenieApiError("forbidden", http_status=403)))
    assert code == SAME_MODEL_UNVERIFIED and "Try again" in msg               # cannot verify: never guessed
    code, _ = guard([rec()], Genie(error=TimeoutError()))
    assert code == SAME_MODEL_UNVERIFIED


def test_same_project_other_model_counts_and_own_record_does_not():
    code, msg = guard([rec(project="B", model="NORTH")], Genie({"s1"}), project="B", model="SOUTH")
    assert code == SAME_MODEL_EXISTS and msg.startswith("Another model of this project")
    assert guard([rec(project="B", model="")], Genie({"s1"}), project="B", model="") is None


def test_sync_runs_the_guard_before_create_and_records_the_fingerprint():
    import importlib.util
    from pathlib import Path

    spec_ = importlib.util.spec_from_file_location("_genie_fakes", Path(__file__).with_name("test_genie_space.py"))
    fakes = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(fakes)
    from semabridge.target_backends.databricks.genie.space_sync import GenieSpaceSync, SpaceSyncError

    genie, store = fakes.FakeGenie(), fakes.FakeStore()

    def make(conflict):
        return GenieSpaceSync(genie, store, project_id="p", model_key="", catalog="c", schema="s", warehouse_id="w",
                              workspace_host="h", identity="i", fingerprint="fp1",
                              same_model_guard=lambda: conflict)

    with pytest.raises(SpaceSyncError) as exc:
        make((SAME_MODEL_EXISTS, "Project 'A' already has a Genie space for this model")).sync(
            fakes._spec(), plan_revision=1, user_id="u")
    assert exc.value.code == SAME_MODEL_EXISTS and "create" not in genie.calls
    out = make(None).sync(fakes._spec(), plan_revision=1, user_id="u")
    assert out["outcome"] == "created" and store.records[-1]["details"]["fingerprint"] == "fp1"
    # an update of its own space never runs the guard
    assert make((SAME_MODEL_EXISTS, "x")).sync(fakes._spec(2), plan_revision=2, user_id="u")["outcome"] == "updated"


# --- the settings builders pass the decision through ------------------------------------------------


def test_replan_settings_use_the_same_decision(monkeypatch):
    from semabridge.target_backends.databricks import replan

    monkeypatch.setattr("semabridge.target_backends.databricks.deploy.store.naming_history", lambda p, k: [])
    monkeypatch.setattr("semabridge.target_backends.databricks.deploy.store.deployed_names", lambda p, k: [])
    cache = {"defaults": {"calculate_mode": "approximate", "view_mode": "separate_views", "capabilities": []},
             "output": {"catalog": "w", "schema": "s", "naming": {"policy": "prefixed", "prefix": "north"}},
             "cache_ref": {"project_id": "preview-x", "binding_project_id": "proj", "model_subdir": "NORTH"}}
    st = replan._settings(cache, [], None)
    assert st.name_prefix == "north" and st.naming["decided_by"] == "plan_cache"
    cache["cache_ref"]["model_subdir"] = None
    cache["output"].pop("naming")
    assert replan._settings(cache, [], None).name_prefix is None          # single-model project


def test_dry_run_settings_use_the_model_namespace(monkeypatch):
    from types import SimpleNamespace

    from semabridge.core.engine.targets import databricks as target

    monkeypatch.setattr("semabridge.target_backends.databricks.deploy.store.naming_history", lambda p, k: [])
    monkeypatch.setattr("semabridge.target_backends.databricks.deploy.store.deployed_names", lambda p, k: [])
    monkeypatch.setattr(target, "_capability_proof", lambda ctx, allow: (set(), {}))
    ctx = SimpleNamespace(project_id="preview-1", physical_namespace="NORTH", config_payload={"binding_project_id": "proj"},
                          config=SimpleNamespace(target=SimpleNamespace(catalog="w", schema="s")),
                          behavior=SimpleNamespace(databricks=None), databricks_existing_objects=None,
                          osi_model=None, source_type="pbix", source_format=None)
    st = target.databricks_planner_settings(ctx)
    assert st.name_prefix == "north" and st.naming["policy"] == "prefixed"
    ctx.physical_namespace = None
    assert target.databricks_planner_settings(ctx).name_prefix is None
