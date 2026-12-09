"""Drift detection is read-only and reports identity, definition, missing and
unreadable separately -- never "no drift" when it could not check."""

from __future__ import annotations

from semabridge.target_backends.databricks.deploy import drift
from semabridge.target_backends.databricks.deploy.definitions import definition_hash
from semabridge.target_backends.databricks.deploy.live import LiveError

YAML = "version: 1.1\nsource: c.s.t\nmeasures:\n  - name: m\n    expr: SUM(x)\n"
CHANGED_YAML = YAML.replace("SUM(x)", "SUM(y)")


class Live:
    def __init__(self, objects):
        self.objects = objects            # fqn -> {"id", "yaml"} | None | "error"
        self.calls = []

    def table_info(self, fqn):
        self.calls.append(("table_info", fqn))
        o = self.objects.get(fqn)
        if o == "error":
            raise LiveError("permission denied")
        return None if o is None else {"id": o["id"], "view_definition": o["yaml"]}

    def show_create(self, fqn):
        o = self.objects.get(fqn)
        return o["yaml"] if isinstance(o, dict) else None


class Store:
    def __init__(self, states):
        self.states = states

    def deploy_states(self, project_id, model_key, kind="view"):
        return self.states


def _state(verified=True, uc_id="id-1", text=YAML, same_run=True):
    v = {"run_id": "r1", "verified": True, "plan_revision": 4, "uc_object_id": uc_id,
         "definition_hash": definition_hash(text) if text else None}
    latest = v if same_run else {"run_id": "r2", "verified": False, "plan_revision": 5}
    return {"latest": latest, "verified": v if verified else None}


def _run(states, objects):
    live = Live(objects)
    return drift.detect_drift("p", "", live, store=Store(states)), live


def test_each_kind_of_drift_is_reported_separately():
    states = {"c.s.same": _state(), "c.s.edited": _state(), "c.s.recreated": _state(), "c.s.gone": _state(),
              "c.s.unreadable": _state()}
    objects = {"c.s.same": {"id": "id-1", "yaml": YAML}, "c.s.edited": {"id": "id-1", "yaml": CHANGED_YAML},
               "c.s.recreated": {"id": "id-NEW", "yaml": YAML}, "c.s.gone": None, "c.s.unreadable": "error"}
    out, _ = _run(states, objects)
    by = {v["fqn"]: v["status"] for v in out["views"]}
    assert by == {"c.s.same": "in_sync", "c.s.edited": "changed", "c.s.recreated": "recreated",
                  "c.s.gone": "missing", "c.s.unreadable": "unreadable"}
    assert out["drifted"] == 3 and out["summary"]["unreadable"] == 1


def test_unverified_views_are_not_compared():
    out, live = _run({"c.s.v": _state(same_run=False)}, {"c.s.v": {"id": "id-1", "yaml": YAML}})
    assert out["views"][0]["status"] == "not_verified" and live.calls == []


def test_missing_records_mean_could_not_check_not_in_sync():
    out, _ = _run({"c.s.v": _state(uc_id=None)}, {"c.s.v": {"id": "id-1", "yaml": YAML}})
    assert out["views"][0]["status"] == "unreadable"
    out, _ = _run({"c.s.v": _state(text=None)}, {"c.s.v": {"id": "id-1", "yaml": YAML}})
    assert out["views"][0]["status"] == "unreadable"


def test_only_reads_are_used():
    out, live = _run({"c.s.v": _state()}, {"c.s.v": {"id": "id-1", "yaml": YAML}})
    assert {c[0] for c in live.calls} == {"table_info"}            # plus show_create through live_body: reads only
