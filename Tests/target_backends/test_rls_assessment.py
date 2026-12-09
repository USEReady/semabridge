"""RLS migration assessment (Databricks, read-only): SQL preview only when complete --
roles combined with OR, identity mapping known, no unverified relationship propagation,
no existing row filter; otherwise candidates and what is unresolved. Never executes."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_databricks_name_requests import store_sales  # noqa: E402

from semabridge.target_backends.databricks.planner.graph import ModelGraph
from semabridge.target_backends.databricks.rls_assessment import assess, translate


class Bindings:
    def __init__(self, actions):
        self.actions = actions

    def action(self, t):
        return self.actions.get(t, "unbound")

    def uc_table(self, t):
        return f"workspace.raw.{t.lower()}" if self.actions.get(t) == "bind" else None

    def real_column(self, t, c):
        return c.lower()


GRAPH = ModelGraph(store_sales())          # Sales (many) -> Store (one), Sales -> Product
BIND_ALL = Bindings({"Sales": "bind", "Store": "bind", "Product": "bind"})


def _role(name, table, dax):
    return {"name": name, "table_permissions": [{"table": table, "filter_expression": dax}]}


def test_static_filters_translate_to_databricks_sql():
    sql, cols = translate("[Region] = \"EMEA\" && [Year] IN {2024, 2025}", lambda c: c.lower())
    assert sql == "(`region` = 'EMEA' AND `year` IN (2024, 2025))" and ("year", "DOUBLE") in cols


def test_complete_only_when_everything_is_known():
    roles = [_role("EMEA", "Sales", '[Qty] > 0'), _role("BIG", "Sales", '[Amount] >= 100')]
    out = assess(roles, GRAPH, BIND_ALL, group_mapping={"EMEA": "emea_users", "BIG": "big_users"},
                 existing_filter=lambda fqn: {})
    t = out["tables"][0]
    assert t["status"] == "sql_preview" and not t["unresolved"]
    sql = t["sql_preview"]
    assert "is_account_group_member('emea_users') AND `qty` > 0" in sql
    assert "\n  OR (is_account_group_member('big_users')" in sql                 # combined with OR
    assert "ALTER TABLE `workspace`.`raw`.`sales` SET ROW FILTER" in sql and sql.startswith("-- Preview only")


def test_unknown_group_existing_filter_or_unchecked_keep_it_unresolved():
    roles = [_role("EMEA", "Sales", '[Qty] > 0')]
    no_group = assess(roles, GRAPH, BIND_ALL, existing_filter=lambda f: {})["tables"][0]
    assert no_group["status"] == "candidate" and "sql_preview" not in no_group
    assert any("group" in u for u in no_group["unresolved"])
    has_filter = assess(roles, GRAPH, BIND_ALL, group_mapping={"EMEA": "g"},
                        existing_filter=lambda f: {"function_name": "x.y.f"})["tables"][0]
    assert any("already has a row filter" in u for u in has_filter["unresolved"])
    unknown = assess(roles, GRAPH, BIND_ALL, group_mapping={"EMEA": "g"}, existing_filter=lambda f: None)["tables"][0]
    assert any("could not be checked" in u for u in unknown["unresolved"])


def test_relationship_propagation_is_not_assumed():
    roles = [_role("EMEA", "Store", '[StoreName] = "North"')]
    t = assess(roles, GRAPH, BIND_ALL, group_mapping={"EMEA": "g"}, existing_filter=lambda f: {})["tables"][0]
    assert t["filtered_through"] == ["Sales"] and t["status"] == "candidate"
    assert any("not assumed" in u for u in t["unresolved"])
    proven = assess(roles, GRAPH, BIND_ALL, group_mapping={"EMEA": "g"}, existing_filter=lambda f: {},
                    propagation_verified=True)["tables"][0]
    assert proven["status"] == "sql_preview"


def test_dynamic_filters_ols_and_placeholders_are_unresolved():
    dynamic = assess([_role("Me", "Sales", '[Owner] = USERPRINCIPALNAME()')], GRAPH, BIND_ALL,
                     group_mapping={"Me": "g"}, existing_filter=lambda f: {})["tables"][0]
    assert dynamic["status"] == "unresolved" and "cannot be translated" in dynamic["unresolved"][0]
    ols = assess([{"name": "R", "table_permissions": [{"table": "Store", "metadata_permission": "None"}]}],
                 GRAPH, BIND_ALL)
    assert any("object-level security" in n for n in ols["roles"][0]["notes"])
    stub = assess([_role("R", "Sales", '[Qty] > 0')], GRAPH, Bindings({"Sales": "stub"}),
                  group_mapping={"R": "g"})["tables"][0]
    assert any("placeholder" in u for u in stub["unresolved"])


def test_assessment_never_runs_anything():
    calls = []
    assess([_role("R", "Sales", '[Qty] > 0')], GRAPH, BIND_ALL, group_mapping={"R": "g"},
           existing_filter=lambda f: calls.append(f) or {})
    assert calls == ["workspace.raw.sales"]                                  # one read of table info, nothing else
