"""Genie space: reading what is deployed, building the definition, syncing
without overwriting edits made in Genie. Fake store, fake Genie client."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from semabridge.target_backends.databricks.deployed_views import (
    DeployedItem,
    DeployedModel,
    DeployedView,
    deployed_model,
)
from semabridge.target_backends.databricks.genie.client import GenieApiError
from semabridge.target_backends.databricks.genie.space_builder import BuildOptions, build_space, canonical
from semabridge.target_backends.databricks.genie.space_sync import (
    EDITED,
    MISSING,
    NEEDS_UPDATE,
    NOT_CREATED,
    UP_TO_DATE,
    GenieSpaceSync,
    SpaceSyncError,
    latest_record,
)

YAML_A = """version: 1.1
comment: Cases metrics
source: c.s.cases
fields:
- name: status
  expr: source.`status`
  display_name: Status
  synonyms: [Status, case state]
measures:
- name: case_count
  expr: COUNT(1)
  display_name: Case Count
  synonyms: [Case Count]
"""


class FakeStore:
    def __init__(self) -> None:
        self.states: Dict[str, Dict[str, Any]] = {}
        self.dirs: Dict[int, str] = {}
        self.records: List[Dict[str, Any]] = []
        self.runs: List[Dict[str, Any]] = []

    # deployed views
    def deploy_states(self, project_id, model_key, kind="view"):
        return self.states

    def bundle_dirs(self, project_id, model_key):
        return self.dirs

    def deployed_model_keys(self, project_id):
        return [""]

    # genie records
    def owned_objects(self, project_id, model_key):
        out = {}
        for r in reversed(self.records):
            if r["model_key"] == model_key and r["fqn"] not in out:
                out[r["fqn"]] = {"kind": r["kind"], "fqn": r["fqn"], "body_sha256": r["body_sha256"],
                                 "definition_hash": r["definition_hash"], "outcome": r["outcome"],
                                 "details": r["details"]}
        return out

    def start_run(self, **kw):
        self.runs.append({**kw, "status": "running"})

    def record_object(self, **kw):
        self.records.append(kw)

    def finish_run(self, run_id, status, summary):
        self.runs[-1]["status"] = status

    # leases (the Genie create / retitle lock)
    leases: Dict[str, str] = {}

    def acquire_lease(self, key, holder):
        if key in self.leases and self.leases[key] != holder:
            return False
        self.leases[key] = holder
        return True

    def release_lease(self, key, holder):
        if self.leases.get(key) == holder:
            del self.leases[key]


def _bundle(tmp_path: Path, store: FakeStore, *, revision=7, yaml_text=YAML_A, readiness="real",
            plan_measures=None) -> str:
    folder = tmp_path / "out"
    b = folder / "views" / str(revision)
    b.mkdir(parents=True)
    (b / "cases_metrics.yaml").write_bytes(yaml_text.encode())
    sha = hashlib.sha256(yaml_text.encode()).hexdigest()
    (b / "manifest.json").write_text(json.dumps({"views": [{"view": "cases_metrics",
                                                             "fqn": "`c`.`s`.`cases_metrics`",
                                                             "file": "cases_metrics.yaml", "body_sha256": sha,
                                                             "readiness": readiness}]}))
    if plan_measures is not None:
        (folder / "databricks_view_plan.json").write_text(json.dumps(
            {"meta": {"revision": revision}, "views": [{"name": "cases_metrics", "measures": plan_measures}]}))
    state = {"run_id": "r1", "outcome": "created", "verified": True, "body_sha256": sha, "plan_revision": revision}
    store.states["c.s.cases_metrics"] = {"latest": state, "verified": state}
    store.dirs[revision] = str(folder)
    return sha


# --- deployed views -----------------------------------------------------------------------------------

def test_reads_exactly_the_deployed_yaml(tmp_path) -> None:
    store = FakeStore()
    _bundle(tmp_path, store, plan_measures=[{"name": "case_count", "semantic_status": "approximate"}])
    m = deployed_model("p", "", store=store)
    assert not m.left_out and len(m.views) == 1
    v = m.views[0]
    assert v.view == "cases_metrics" and v.fqn == "c.s.cases_metrics" and v.comment == "Cases metrics"
    assert v.measures[0].display_name == "Case Count" and "case state" in v.fields[0].synonyms
    assert v.approximate == ("case_count",)


def test_left_out_reasons(tmp_path) -> None:
    store = FakeStore()
    _bundle(tmp_path, store)
    unverified = {"run_id": "r2", "outcome": "applied_unverified", "verified": False}
    store.states["c.s.other"] = {"latest": unverified, "verified": None}
    store.states["c.s.cases_metrics"]["latest"] = {**unverified}          # newer change not verified
    m = deployed_model("p", "", store=store)
    assert not m.views and {x["fqn"] for x in m.left_out} == {"c.s.other", "c.s.cases_metrics"}


def test_pruned_bundle_and_hash_mismatch(tmp_path) -> None:
    store = FakeStore()
    _bundle(tmp_path, store)
    store.dirs = {7: str(tmp_path / "gone")}
    assert "no longer on disk" in deployed_model("p", "", store=store).left_out[0]["reason"]
    store2 = FakeStore()
    _bundle(tmp_path / "x", store2)
    store2.states["c.s.cases_metrics"]["verified"]["body_sha256"] = "0" * 64
    assert "does not match" in deployed_model("p", "", store=store2).left_out[0]["reason"]


def test_no_plan_of_that_revision_means_labels_unknown(tmp_path) -> None:
    store = FakeStore()
    _bundle(tmp_path, store)                       # no plan file
    assert deployed_model("p", "", store=store).views[0].approximate is None


# --- builder --------------------------------------------------------------------------------------------

def _view(name, readiness="real", approximate=()):
    return DeployedView(view=name, fqn=f"c.s.{name}", readiness=readiness, plan_revision=1, comment=f"{name} view",
                        fields=(DeployedItem("region", "Region"),), measures=(DeployedItem("rev", "Revenue"),),
                        approximate=approximate)


def test_builder_is_deterministic_and_sorted() -> None:
    model = DeployedModel("p", "sales", views=[_view("b_metrics"), _view("a_metrics")])
    s1 = build_space(model, BuildOptions(model_label="Sales"))
    s2 = build_space(DeployedModel("p", "sales", views=list(reversed(model.views))), BuildOptions(model_label="Sales"))
    assert canonical(s1.serialized_space) == canonical(s2.serialized_space) and s1.checksum == s2.checksum
    sp = s1.serialized_space
    assert sp["version"] == 2
    assert [t["identifier"] for t in sp["data_sources"]["tables"]] == ["c.s.a_metrics", "c.s.b_metrics"]
    ids = [q["id"] for q in sp["config"]["sample_questions"]] + [i["id"] for i in sp["instructions"]["text_instructions"]]
    assert all(len(i) == 32 and all(ch in "0123456789abcdef" for ch in i) for i in ids)
    assert [q["id"] for q in sp["config"]["sample_questions"]] == sorted(q["id"] for q in sp["config"]["sample_questions"])
    assert len(sp["instructions"]["text_instructions"]) == 1
    assert s1.title == "SemaBridge: Sales"


def test_incomplete_views_left_out_unless_included() -> None:
    model = DeployedModel("p", "", views=[_view("real_metrics"), _view("stub_metrics", readiness="structure_only")])
    s = build_space(model, BuildOptions(model_label="M"))
    assert s.included == ("c.s.real_metrics",) and "placeholder" in s.left_out[0]["reason"]
    s2 = build_space(model, BuildOptions(model_label="M", include_incomplete=True))
    assert len(s2.included) == 2
    assert "INCOMPLETE" in s2.serialized_space["instructions"]["text_instructions"][0]["content"][0]


def test_approximate_labelled_and_fifty_view_limit() -> None:
    model = DeployedModel("p", "", views=[_view(f"v{i:02d}", approximate=("rev",) if i == 0 else ())
                                          for i in range(52)])
    s = build_space(model, BuildOptions(model_label="M"))
    assert len(s.included) == 50 and sum("at most 50" in x["reason"] for x in s.left_out) == 2
    assert "v00.rev" in s.serialized_space["instructions"]["text_instructions"][0]["content"][0]


# --- sync -------------------------------------------------------------------------------------------------

class FakeGenie:
    def __init__(self) -> None:
        self.spaces: Dict[str, Dict[str, Any]] = {}
        self.calls: List[str] = []
        self.fail_create: Exception | None = None

    def list_spaces(self, token=None):
        self.calls.append("list")
        return {"spaces": [{"space_id": k, "title": v["title"]} for k, v in self.spaces.items()]}

    def get_space(self, space_id, include_serialized_space=True):
        self.calls.append(f"get {space_id}")
        if space_id not in self.spaces:
            raise GenieApiError("not found", http_status=404)
        return dict(self.spaces[space_id])

    def create_space(self, body):
        self.calls.append("create")
        if self.fail_create:
            raise self.fail_create
        sid = f"{len(self.spaces) + 1:032x}"
        # Genie may add defaults: the stored hash is taken from what it returns
        self.spaces[sid] = {**{k: body[k] for k in ("title", "description", "serialized_space")}, "extra": 1}
        return {"space_id": sid}

    def update_space(self, space_id, body):
        self.calls.append(f"update {space_id}")
        self.spaces[space_id].update({k: body[k] for k in ("title", "description", "serialized_space")})
        return {}


def _sync(genie, store):
    return GenieSpaceSync(genie, store, project_id="p", model_key="", catalog="c", schema="s", warehouse_id="w1",
                          workspace_host="adb-1.azuredatabricks.net", identity="pat:abc")


def _spec(n=1):
    return build_space(DeployedModel("p", "", views=[_view(f"v{i}") for i in range(n)]), BuildOptions(model_label="M"))


def test_create_then_no_op_then_update() -> None:
    genie, store = FakeGenie(), FakeStore()
    sync = _sync(genie, store)
    assert sync.status(_spec())["state"] == NOT_CREATED
    out = sync.sync(_spec(), plan_revision=7, user_id="u1")
    assert out["outcome"] == "created" and store.runs[-1]["status"] == "succeeded"
    rec = latest_record(store, "p", "")
    assert rec.space_id == out["space_id"] and store.records[-1]["model_key"] == "genie::"
    assert store.records[-1]["kind"] == "genie_space"
    assert sync.status(_spec())["state"] == UP_TO_DATE
    assert sync.sync(_spec(), plan_revision=7, user_id="u1")["outcome"] == "no_op"
    assert sync.status(_spec(2))["state"] == NEEDS_UPDATE
    assert sync.sync(_spec(2), plan_revision=8, user_id="u1")["outcome"] == "updated"
    assert sync.status(_spec(2))["state"] == UP_TO_DATE


def test_edits_in_genie_are_never_overwritten() -> None:
    genie, store = FakeGenie(), FakeStore()
    sync = _sync(genie, store)
    sid = sync.sync(_spec(), plan_revision=1, user_id=None)["space_id"]
    genie.spaces[sid]["description"] = "edited by a person"
    assert sync.status(_spec(2))["state"] == EDITED
    out = sync.sync(_spec(2), plan_revision=2, user_id=None)
    assert out["outcome"] == "skipped" and not any(c.startswith("update") for c in genie.calls)


def test_deleted_in_genie_is_recreated_and_duplicate_title_refused() -> None:
    genie, store = FakeGenie(), FakeStore()
    sync = _sync(genie, store)
    sid = sync.sync(_spec(), plan_revision=1, user_id=None)["space_id"]
    del genie.spaces[sid]
    assert sync.status(_spec())["state"] == MISSING
    assert sync.sync(_spec(), plan_revision=1, user_id=None)["outcome"] == "created"

    genie2, store2 = FakeGenie(), FakeStore()
    genie2.spaces["f" * 32] = {"title": _spec().title, "description": "", "serialized_space": "{}"}
    with pytest.raises(SpaceSyncError) as e:
        _sync(genie2, store2).sync(_spec(), plan_revision=1, user_id=None)
    assert e.value.code == "genie_space_title_exists" and "create" not in genie2.calls


def test_uncertain_create_records_nothing_and_says_check_first() -> None:
    genie, store = FakeGenie(), FakeStore()
    genie.fail_create = GenieApiError("read timeout", uncertain=True)
    with pytest.raises(SpaceSyncError) as e:
        _sync(genie, store).sync(_spec(), plan_revision=1, user_id=None)
    assert e.value.uncertain and "Check the space" in str(e.value) and not store.records


def test_nothing_to_sync_without_views() -> None:
    with pytest.raises(SpaceSyncError, match="No verified"):
        _sync(FakeGenie(), FakeStore()).sync(_spec(0), plan_revision=1, user_id=None)
