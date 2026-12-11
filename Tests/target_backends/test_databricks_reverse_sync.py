"""Reverse sync for Databricks: what was changed in Databricks (live vs deployed), proposed
back to Power BI upgrade-only -- additions, descriptions and synonyms offered; changed or
removed expressions only reported; unverified or unreadable views never guessed."""

from __future__ import annotations

import yaml

from semabridge.target_backends.databricks.deploy.live import LiveError
from semabridge.target_backends.databricks.reverse_sync import preview

DEPLOYED = {"version": "1.1", "source": "c.s.t", "measures": [
    {"name": "revenue", "expr": "SUM(source.`amount`)", "display_name": "Revenue", "comment": "Sales value"},
    {"name": "cost", "expr": "SUM(source.`cost`)", "display_name": "Cost"},
    {"name": "old", "expr": "COUNT(1)", "display_name": "Old"}]}
LIVE = {"version": "1.1", "source": "c.s.t", "measures": [
    {"name": "revenue", "expr": "SUM(source.`amount`)", "display_name": "Revenue", "comment": "Net sales value",
     "synonyms": ["turnover"]},
    {"name": "cost", "expr": "SUM(source.`cost`) * 1.1", "display_name": "Cost"},
    {"name": "margin", "expr": "SUM(source.`amount`) - SUM(source.`cost`)", "display_name": "Margin"}]}


class Store:
    def __init__(self, folder, verified=True):
        self.folder, self.verified = folder, verified

    def bundle_dirs(self, p, m):
        return {4: str(self.folder)}

    def deploy_states(self, p, m, kind="view"):
        v = {"run_id": "r1", "verified": True, "plan_revision": 4}
        latest = v if self.verified else {"run_id": "r2", "verified": False}
        return {"c.s.sales_metrics": {"latest": latest, "verified": v}}


class Live:
    def __init__(self, doc=LIVE, error=False):
        self.doc, self.error = doc, error

    def table_info(self, fqn):
        if self.error:
            raise LiveError("denied")
        return {"id": "x", "view_definition": yaml.safe_dump(self.doc)}

    def show_create(self, fqn):
        return None


def _bundle(tmp_path):
    d = tmp_path / "views" / "4"
    d.mkdir(parents=True)
    (d / "sales_metrics.yaml").write_text(yaml.safe_dump(DEPLOYED), encoding="utf-8")
    return tmp_path


def _by(out):
    return {(u["action"], u["measure"]) for u in out["upgrades"]}


def test_changes_made_in_databricks_are_proposed_upgrade_only(tmp_path):
    out = preview("p", "", Live(), store=Store(_bundle(tmp_path)))
    assert _by(out) == {("ADD_MEASURE", "margin"), ("UPDATE_DESCRIPTION", "revenue"), ("ADD_SYNONYM", "revenue"),
                        ("REVIEW_EXPRESSION", "cost"), ("REMOVED_IN_DATABRICKS", "old")}
    safe = {u["action"] for u in out["upgrades"] if u["safe_additive"]}
    assert safe == {"ADD_MEASURE", "UPDATE_DESCRIPTION", "ADD_SYNONYM"}
    assert "Cost" not in out["tmsl_script"] and "Old" not in out["tmsl_script"]          # never applied
    assert "Margin" in out["tmsl_script"]


def test_unverified_or_unreadable_views_are_not_guessed(tmp_path):
    folder = _bundle(tmp_path)
    out = preview("p", "", Live(), store=Store(folder, verified=False))
    assert out["upgrades"] == [] and "not verified" in out["notes"][0]
    out = preview("p", "", Live(error=True), store=Store(folder))
    assert out["upgrades"] == [] and "could not be read" in out["notes"][0]


def test_nothing_changed_proposes_nothing(tmp_path):
    out = preview("p", "", Live(doc=DEPLOYED), store=Store(_bundle(tmp_path)))
    assert out["upgrades"] == [] and out["views_checked"] == 1
