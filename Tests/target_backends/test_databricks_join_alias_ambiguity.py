"""A root-level join alias never equals a column of the view's main table.

In a metric view the main table's columns can be written without `source.`, so a
join named like one makes `alias`.`x` ambiguous and Databricks refuses the view
(AMBIGUOUS_REFERENCE; seen live: Employee has a `date` column and the join to the
Date table was named `date`). The alias becomes <name>_table; nothing else changes.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from semabridge.target_backends.databricks.planner import names
from semabridge.target_backends.databricks.planner.bindings import Bindings
from semabridge.target_backends.databricks.writer import WriterError, _ViewWriter


# --- join naming --------------------------------------------------------------------------------

def test_without_avoid_names_are_exactly_as_before():
    assert names.join_aliases(["Date", "Gender", "Business unit"]) == {
        "Date": "date", "Gender": "gender", "Business unit": "business_unit"}


def test_alias_named_like_a_main_table_column_becomes_table():
    got = names.join_aliases(["Date", "Gender", "Business unit"],
                             avoid={t: {"date", "gender", "bu"} for t in ("Date", "Gender", "Business unit")})
    assert got == {"Date": "date_table", "Gender": "gender_table", "Business unit": "business_unit"}


def test_clash_ignores_case():
    assert names.join_aliases(["Date"], avoid={"Date": {"DATE"}}) == {"Date": "date_table"}


def test_fallback_skips_names_that_are_also_columns():
    cols = {"date", "date_table", "date_table_2"}
    assert names.join_aliases(["Date"], avoid={"Date": cols}) == {"Date": "date_table_3"}


def test_fallback_never_takes_another_joins_natural_name():
    got = names.join_aliases(["Date", "Date Table"], avoid={"Date": {"date"}, "Date Table": {"date"}})
    assert got["Date Table"] == "date_table"          # keeps its own natural name
    assert got["Date"] == "date_table_2"


def test_only_tables_listed_in_avoid_are_affected():
    # a nested join (not listed) keeps its name even if a main-table column shares it
    got = names.join_aliases(["Date", "Region"], avoid={"Date": {"date", "region"}})
    assert got == {"Date": "date_table", "Region": "region"}


def test_alias_column_clashes():
    assert names.alias_column_clashes(["date", "pay_type"], ["Date", "pay_type_id"]) == ["date"]
    assert names.alias_column_clashes(["date_table"], ["date"]) == []
    assert names.alias_column_clashes([], ["date"]) == []


# --- physical columns used for the check --------------------------------------------------------

def _plan(binding):
    return SimpleNamespace(bindings=[binding], ambiguous_aliases=lambda: [])


def test_bound_table_uses_every_unity_catalog_column_including_unmapped():
    table = SimpleNamespace(columns={"EMPL_ID": ("empl_id", "BIGINT"), "DATE": ("date", "DATE"),
                                     "LOAD_TS": ("load_ts", "TIMESTAMP")},       # LOAD_TS: not in the model
                            full_name="c.s.employee")
    b = SimpleNamespace(dataset="Employee", action="bind", table=table, column_map={"EMPLID": "empl_id"})
    assert Bindings(_plan(b)).physical_columns("Employee") == {"empl_id", "date", "load_ts"}


def test_stub_table_uses_its_columns():
    b = SimpleNamespace(dataset="Employee", action="stub", stub_columns=[("date", "DATE"), ("gender", "STRING")],
                        column_map={})
    assert Bindings(_plan(b)).physical_columns("Employee") == {"date", "gender"}


def test_no_connection_uses_the_model_names():
    assert "gender" in Bindings(None).physical_columns("Employee", ["Gender", "Age"])


# --- writer refuses an ambiguous plan (fail closed) ---------------------------------------------

def _writer(alias):
    view = {"name": "employee_metrics", "source_dataset": "Employee",
            "joins": [{"name": alias, "alias": alias, "parent": "source", "parent_alias": "source",
                       "dataset": "Date", "on_local": f"source.`date` = `{alias}`.`date`"}]}
    locations = {"Employee": ("c", "s", "employee"), "Date": ("c", "s", "date")}
    return _ViewWriter(view, locations, None, names.NAMING, {"Employee": ["empl_id", "date", "gender"]})


def test_writer_refuses_a_join_named_like_a_main_table_column():
    with pytest.raises(WriterError) as exc:
        _writer("date").joins()
    assert exc.value.code == "ambiguous_reference"


def test_writer_accepts_the_renamed_join():
    built, _paths, _aliases = _writer("date_table").joins()
    assert built[0]["name"] == "date_table" and built[0]["source"] == "c.s.date"   # the real table, unchanged


# --- nested joins (seen live: Product has a `manufacturer` column and the Manufacturer
# join under Product was named `manufacturer`, so `product`.`manufacturer` was ambiguous) ---

def test_nested_alias_named_like_a_parent_column_becomes_table():
    got = names.join_aliases(["Store", "District"], avoid={"Store": {"sale_id"}, "District": {"district", "store_id"}},
                             parents={"District": "Store"})
    assert got == {"Store": "store", "District": "district_table"}


def test_alias_column_clashes_ignores_names_of_other_tables():
    # only the parent's columns count: a nested alias equal to a MAIN-table column is fine
    assert names.join_aliases(["District"], avoid={"District": {"store_id"}}, parents={"District": "Store"}) == {
        "District": "district"}


def _nested_writer(alias):
    view = {"name": "sales_metrics", "source_dataset": "Sales",
            "joins": [{"name": "store", "alias": "store", "parent": "source", "parent_alias": "source",
                       "dataset": "Store", "on_local": "source.`store_id` = `store`.`store_id`"},
                      {"name": f"store.{alias}", "alias": alias, "parent": "store", "parent_alias": "store",
                       "dataset": "District", "on_local": f"`store`.`district_id` = `{alias}`.`district_id`"}]}
    locations = {"Sales": ("c", "s", "sales"), "Store": ("c", "s", "store"), "District": ("c", "s", "district")}
    columns = {"Sales": ["sale_id", "store_id"], "Store": ["store_id", "district_id", "district"],
               "District": ["district_id", "district_name"]}
    return _ViewWriter(view, locations, None, names.NAMING, columns)


def test_writer_refuses_a_nested_join_named_like_a_parent_column():
    with pytest.raises(WriterError) as exc:
        _nested_writer("district").joins()
    assert exc.value.code == "ambiguous_reference"
    assert "Store" in str(exc.value)


def test_writer_accepts_the_renamed_nested_join():
    built, _paths, _aliases = _nested_writer("district_table").joins()
    assert built[0]["joins"][0]["name"] == "district_table"


# --- end to end: planner + writer on a model with the nested clash ------------------------------

def _chain(store_has_district_column: bool):
    from Tests.target_backends.test_databricks_writer import chain_model

    model = chain_model()
    if store_has_district_column:
        from Tests.target_backends.test_databricks_writer import col

        store = next(d for d in model.datasets if d.unique_name == "Store")
        store.columns.append(col("District"))
    return model


def _sales_view(model):
    from Tests.target_backends.test_databricks_writer import stub_plan

    plan = stub_plan(model)
    view = next(v for v in plan["views"] if v["source_dataset"] == "Sales")
    return plan, view


def test_planner_renames_a_clashing_nested_join_and_the_view_renders():
    from Tests.target_backends.test_databricks_writer import render

    plan, view = _sales_view(_chain(True))
    nested = [j for j in view["joins"] if j["parent_alias"] != "source"]
    assert [j["alias"] for j in nested] == ["district_table"]
    assert not [b for b in plan.get("blockers", []) if b.get("code") == "ambiguous_reference"]
    rendered = render(plan)
    rv = next(r for r in rendered if r.view == view["name"])          # the writer accepts it
    assert "district_table" in rv.yaml


def test_planner_keeps_nested_names_without_a_clash():
    _plan, view = _sales_view(_chain(False))
    assert [j["alias"] for j in view["joins"] if j["parent_alias"] != "source"] == ["district"]
