"""F2 (display only): what changed since the last deploy. Canonical definition hashes on
both sides, per-view comparison with each view's last verified revision, actual
destinations, separate target and source-model sections, write-once snapshots in the
bundle, the historical fallback -- and deploy's own bundle check unaffected."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from semabridge.target_backends.databricks import bundle
from semabridge.target_backends.databricks.change_summary import change_summary, model_changes, target_changes
from semabridge.target_backends.databricks.deploy.definitions import definition_hash
from semabridge.target_backends.databricks.replan import CACHE_FILE


def _yaml(measures, fields=("account_name",), comment="c"):
    lines = ["version: 1.1", "source: workspace.raw.t", f"comment: {comment}", "dimensions:"]
    lines += [f"  - name: {f}\n    expr: {f}" for f in fields]
    lines += ["measures:"] + [f"  - name: {m}\n    expr: SUM({m})" for m in measures]
    return "\n".join(lines) + "\n"


def _view(name, text, schema="out"):
    return SimpleNamespace(view=name, fqn=f"workspace.{schema}.{name}", yaml=text,
                           body_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(), tables=[], warnings=[])


MODEL = {"unique_name": "m", "label": "M", "datasets": [], "metrics": [
    {"unique_name": "Revenue", "label": "Revenue", "dataset": "Sales", "expression": "SUM(x)"}], "dimensions": [],
    "relationships": []}


def _bundle(out_dir: Path, revision: int, views, *, model=MODEL, schema="out"):
    out_dir.mkdir(parents=True, exist_ok=True)
    if model is not None:
        (out_dir / CACHE_FILE).write_text(json.dumps({"sml_model": model}), encoding="utf-8")
    elif (out_dir / CACHE_FILE).exists():
        (out_dir / CACHE_FILE).unlink()
    plan = {"views": [{"name": v.view} for v in views], "tables": [], "meta": {"revision": revision}}
    bundle.write_bundle(out_dir, plan, views, plan_revision=revision, catalog="workspace", schema=schema)
    bundle.set_current(out_dir, revision, reset=True)


class Store:
    def __init__(self, folder: str):
        self.states, self.folder, self.revisions = {}, folder, set()

    def deployed(self, fqn, revision, text, *, verified=True, run="r1", with_def_hash=True):
        state = {"run_id": run, "verified": verified, "plan_revision": revision,
                 "definition_hash": definition_hash(text) if with_def_hash else None,
                 "body_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
        self.states[fqn] = {"latest": state, "verified": state if verified else None}
        self.revisions.add(revision)

    def deploy_states(self, project_id, model_key, kind="view"):
        return self.states

    def bundle_dirs(self, project_id, model_key):
        return {r: self.folder for r in self.revisions}


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return Path("output") / "databricks" / "proj" / "M"


def test_nothing_changed_by_canonical_definition(out):
    a = _yaml(["revenue"])
    _bundle(out, 1, [_view("accounts_metrics", a)])
    store = Store(str(out))
    # the deployed text differs only in key order and spacing: canonically the same definition
    reordered = a.replace("source: workspace.raw.t\ncomment: c\n", "comment:   c\nsource: workspace.raw.t\n")
    assert reordered != a
    store.deployed("workspace.out.accounts_metrics", 1, reordered)
    t = target_changes("proj", "M", out, 1, store=store)
    assert t["status"] == "matches" and t["views"][0]["status"] == "unchanged"
    assert t["views"][0]["compared_by"] == "definition"


def test_measure_added_and_removed_is_a_breaking_change(out):
    old, new = _yaml(["revenue", "old_margin"]), _yaml(["revenue", "avg_deal_size"])
    _bundle(out, 1, [_view("opportunities_metrics", old)])
    _bundle(out, 2, [_view("opportunities_metrics", new)])
    store = Store(str(out))
    store.deployed("workspace.out.opportunities_metrics", 1, old)
    v = target_changes("proj", "M", out, 2, store=store)["views"][0]
    assert v["status"] == "changed" and v["breaking"] is True
    assert v["removed_names"] == ["old_margin"] and v["added_names"] == ["avg_deal_size"]


def test_partial_deploy_compares_each_view_with_its_own_last_verified_revision(out):
    a, b_old, b_new = _yaml(["revenue"]), _yaml(["cases"]), _yaml(["cases", "open_cases"])
    _bundle(out, 1, [_view("accounts_metrics", a), _view("cases_metrics", b_old)])
    _bundle(out, 2, [_view("accounts_metrics", a), _view("cases_metrics", b_new)])
    _bundle(out, 3, [_view("accounts_metrics", a), _view("cases_metrics", b_new), _view("new_metrics", a)])
    store = Store(str(out))
    store.deployed("workspace.out.accounts_metrics", 2, a, run="r2")     # verified at revision 2
    store.deployed("workspace.out.cases_metrics", 1, b_old, run="r1")    # last verified at revision 1
    t = target_changes("proj", "M", out, 3, store=store)
    by = {v["view"]: v for v in t["views"]}
    assert by["accounts_metrics"]["status"] == "unchanged" and by["accounts_metrics"]["deployed_revision"] == 2
    assert by["cases_metrics"]["status"] == "changed" and by["cases_metrics"]["deployed_revision"] == 1
    assert by["new_metrics"]["status"] == "new"
    assert t["counts"] == {"unchanged": 1, "changed": 1, "new": 1}


def test_unverified_latest_deploy_is_never_shown_as_unchanged(out):
    a = _yaml(["revenue"])
    _bundle(out, 1, [_view("accounts_metrics", a)])
    store = Store(str(out))
    store.deployed("workspace.out.accounts_metrics", 1, a, verified=False)
    assert target_changes("proj", "M", out, 1, store=store)["views"][0]["status"] == "not_verified"


def test_destination_change_is_shown_as_such(out):
    a = _yaml(["revenue"])
    _bundle(out, 1, [_view("accounts_metrics", a, schema="new_schema")], schema="new_schema")
    store = Store(str(out))
    store.deployed("workspace.old_schema.accounts_metrics", 1, a)
    t = target_changes("proj", "M", out, 1, store=store)
    assert t["destination_change"] == {"from": ["workspace.old_schema"], "to": "workspace.new_schema"}
    assert t["views"][0]["status"] == "new" and t["removed"] == [{"fqn": "workspace.old_schema.accounts_metrics", "elsewhere": True}]
    assert t["status"] == "differs"


def test_model_changes_are_a_separate_section(out):
    a = _yaml(["revenue"])
    _bundle(out, 1, [_view("accounts_metrics", a)])
    newer = json.loads(json.dumps(MODEL))
    newer["metrics"].append({"unique_name": "Avg Deal Size", "label": "Avg Deal Size", "dataset": "Sales",
                             "expression": "AVG(y)"})
    _bundle(out, 2, [_view("accounts_metrics", a)], model=newer)          # same views, model changed
    store = Store(str(out))
    store.deployed("workspace.out.accounts_metrics", 1, a)
    s = change_summary("proj", "M", out, 2, store=store)
    assert s["target"]["status"] == "matches"                             # not presented as a deploy change
    assert s["model"]["status"] == "changed" and "Avg Deal Size" in s["model"]["kinds"]["metrics"]["added"]


def test_historical_fallback_without_a_model_snapshot(out):
    a = _yaml(["revenue"])
    _bundle(out, 1, [_view("accounts_metrics", a)], model=None)           # an older deploy: no snapshot
    _bundle(out, 2, [_view("accounts_metrics", a)])
    store = Store(str(out))
    store.deployed("workspace.out.accounts_metrics", 1, a)
    m = model_changes("proj", "M", out, 2, store=store)
    assert m["status"] == "unavailable" and "next deploy" in m["message"]
    assert target_changes("proj", "M", out, 2, store=store)["status"] == "matches"


def test_snapshots_are_in_the_write_once_bundle_and_deploy_check_is_unchanged(out):
    a = _yaml(["revenue"])
    _bundle(out, 5, [_view("accounts_metrics", a)])
    folder = out / "views" / "5"
    assert {p.name for p in folder.iterdir()} == {"accounts_metrics.yaml", "manifest.json", "plan.json", "model.json"}
    assert json.loads((folder / "model.json").read_text(encoding="utf-8")) == MODEL
    assert "definitions" not in json.loads((folder / "plan.json").read_text(encoding="utf-8"))
    assert bundle.deployable_bundle(out, 5)["plan_revision"] == 5         # deploy's own check still passes
    with pytest.raises(bundle.BundleError):
        _bundle(out, 5, [_view("accounts_metrics", _yaml(["other"]))])   # write-once
    assert not list((out / "views").glob(".tmp-*"))                       # no temp folder left behind


def test_probe_bundles_get_no_snapshots(out):
    out.mkdir(parents=True)
    a = _yaml(["revenue"])
    bundle.write_bundle(out, {"views": [], "tables": []}, [_view("p", a)], plan_revision=9, catalog="w", schema="s",
                        probe=True)
    assert {p.name for p in (out / "probes" / "9").iterdir()} == {"p.yaml", "manifest.json"}


def test_file_hash_fallback_for_records_without_a_definition_hash(out):
    a = _yaml(["revenue"])
    _bundle(out, 1, [_view("accounts_metrics", a)])
    store = Store(str(out))
    store.deployed("workspace.out.accounts_metrics", 1, a, with_def_hash=False)
    v = target_changes("proj", "M", out, 1, store=store)["views"][0]
    assert v["status"] == "unchanged" and v["compared_by"] == "file"
