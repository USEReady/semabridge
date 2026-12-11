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
