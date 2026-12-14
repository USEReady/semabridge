"""Databricks planner: display-name collisions inside one metric view.

Only display_name (and the caption kept as a synonym) may change; technical
names, expressions, joins and order stay exactly as before.
"""

from __future__ import annotations

from typing import List, Optional

from semabridge.sml.models import Cardinality, CrossFilterDirection, SMLColumn, SMLDataset, SMLMetric, SMLModel, \
    SMLRelationship
from semabridge.target_backends.databricks.planner import names, plan_metric_views
from semabridge.target_backends.databricks.planner.model import FieldPlan, MeasurePlan, ViewPlan


# --- builders (same shape as test_databricks_planner) ---------------------------------------


def table(name: str, *cols: str, fact: bool = False) -> SMLDataset:
    return SMLDataset(unique_name=name, label=name, is_fact=fact,
                      columns=[SMLColumn(unique_name=c, label=c) for c in cols])


def rel(many: str, many_col: str, one: str, one_col: str) -> SMLRelationship:
    return SMLRelationship(unique_name=f"{many}_{one}_{many_col}", from_dataset=many, from_columns=[many_col],
                           to_dataset=one, to_columns=[one_col], cardinality=Cardinality("many-to-one"),
                           is_active=True, cross_filter=CrossFilterDirection.SINGLE)


def measure(name: str, home: str, dax: str, sql: str) -> SMLMetric:
    return SMLMetric(unique_name=name, label=name, dataset=home, expression=dax, sql_expression=sql,
                     sync_enabled=True)


CASES = measure("Case Count", "Cases", "COUNTROWS(Cases)", "COUNT(*)")


def cases_model(measures: Optional[List[SMLMetric]] = None) -> SMLModel:
    return SMLModel(
        unique_name="m",
        datasets=[table("Cases", "CaseID", "AccountID", "Status", fact=True),
                  table("Accounts", "AccountID", "IndustryID", "Industry", "City"),
                  table("Industries", "IndustryID", "Industry")],
        relationships=[rel("Cases", "AccountID", "Accounts", "AccountID"),
                       rel("Accounts", "IndustryID", "Industries", "IndustryID")],
        metrics=measures if measures is not None else [CASES],
    )


def fld(label: str, dataset: str, path: str, name: str) -> FieldPlan:
    return FieldPlan(name=name, expr=f"x.`{name}`", display_name=label, dataset=dataset, column=label, path=path,
                     synonyms=[label])


def msr(label: str, grain: str, name: str) -> MeasurePlan:
    return MeasurePlan(name=name, source_name=label, expr="COUNT(*)", display_name=label, placement="A",
                       grain=grain, synonyms=[label])


def view(*items) -> ViewPlan:
    return ViewPlan(name="v", source_dataset="Cases", source_table=None,
                    fields=[i for i in items if isinstance(i, FieldPlan)],
                    measures=[i for i in items if isinstance(i, MeasurePlan)])


# --- through the planner ----------------------------------------------------------------------


def test_same_caption_from_two_tables_is_qualified_by_table():
    v = plan_metric_views(cases_model()).view("cases_metrics")
    ind = {f.dataset: f for f in v.fields if f.column == "Industry"}
    assert ind["Accounts"].display_name == "Industry (Accounts)"
    assert ind["Industries"].display_name == "Industry (Industries)"
    assert {f.name for f in ind.values()} == {"industry", "industries_industry"}     # technical names unchanged
    assert all("Industry" in f.synonyms for f in ind.values())                       # caption still a synonym
    assert sum("display name 'Industry' is used more than once" in n for n in v.notes) == 2
    assert next(f for f in v.fields if f.column == "City").display_name == "City"   # no clash, no change


def test_only_labels_change(monkeypatch):
    fixed = plan_metric_views(cases_model()).as_dict()
    monkeypatch.setattr(names, "disambiguate_labels", lambda view: None)
    before = plan_metric_views(cases_model()).as_dict()
    for vf, vb in zip(fixed["views"], before["views"]):
        assert [j for j in vf["joins"]] == [j for j in vb["joins"]]
        for key in ("fields", "measures"):
            assert len(vf[key]) == len(vb[key])
            for a, b in zip(vf[key], vb[key]):
                strip = lambda e: {k: v for k, v in e.items() if k not in ("display_name", "synonyms")}
                assert strip(a) == strip(b)


def test_planner_is_deterministic():
    assert plan_metric_views(cases_model()).as_dict() == plan_metric_views(cases_model()).as_dict()


# --- the pass on its own ----------------------------------------------------------------------


def test_no_clash_changes_nothing():
    v = view(fld("Status", "Cases", "source", "status"), fld("City", "Accounts", "accounts", "city"),
             msr("Case Count", "Cases", "case_count"))
    names.disambiguate_labels(v)
    assert [i.display_name for i in (*v.fields, *v.measures)] == ["Status", "City", "Case Count"]
    assert v.notes == []


def test_case_and_space_insensitive():
    v = view(fld("Region", "Accounts", "accounts", "region"), fld(" region ", "Owners", "owners", "owners_region"))
    names.disambiguate_labels(v)
    assert {f.display_name for f in v.fields} == {"Region (Accounts)", "region (Owners)"}


def test_generated_label_checked_against_every_label():
    # 'Industry (Accounts)' already exists on another field, so Accounts cannot take it
    acc = fld("Industry", "Accounts", "accounts", "industry")
    ind = fld("Industry", "Industries", "accounts.industries", "industries_industry")
    cust = fld("Industry (Accounts)", "Customers", "customers", "customers_industry")
    v = view(acc, ind, cust)
    names.disambiguate_labels(v)
    assert cust.display_name == "Industry (Accounts)"
    assert ind.display_name == "Industry (Industries)"
    assert acc.display_name == "Industry (2)"
    labels = [f.display_name.casefold() for f in v.fields]
    assert len(set(labels)) == len(labels)


def test_same_table_joined_twice_uses_join_name():
    a = fld("Date", "Calendar", "order_calendar", "date")
    b = fld("Date", "Calendar", "ship_calendar", "ship_calendar_date")
    v = view(a, b)
    names.disambiguate_labels(v)
    assert (a.display_name, b.display_name) == ("Date (order_calendar)", "Date (ship_calendar)")


def test_field_and_measure_with_the_same_caption():
    f = fld("CSAT", "Cases", "source", "csat")
    m = msr("CSAT", "Cases", "csat_2")
    v = view(f, m)
    names.disambiguate_labels(v)
    assert m.display_name == "CSAT (measure)"
    assert f.display_name == "CSAT (Cases)"       # offered again once the measure moved on


def test_technical_name_looking_label_is_not_reused():
    # the numbered fallback skips labels already present, whatever they look like
    a = fld("Day", "Calendar", "source", "day")
    b = fld("Day", "Calendar", "source", "calendar_day")
    c = fld("Day (2)", "Other", "other", "other_day")
    v = view(a, b, c)
    names.disambiguate_labels(v)
    labels = [x.display_name for x in v.fields]
    assert labels[2] == "Day (2)" and len({s.casefold() for s in labels}) == 3
    assert set(labels[:2]) == {"Day (3)", "Day (4)"}


def test_long_caption_keeps_the_qualifier_and_limit():
    long = "x" * 255
    a = fld(long, "Accounts", "accounts", "a")
    b = fld(long, "Industries", "industries", "b")
    v = view(a, b)
    names.disambiguate_labels(v)
    for f, t in ((a, "Accounts"), (b, "Industries")):
        assert len(f.display_name) <= names.MAX_LABEL and f.display_name.endswith(f"({t})")
    assert a.display_name != b.display_name


def test_synonym_added_only_when_missing_and_room():
    a = fld("Industry", "Accounts", "accounts", "industry")
    a.synonyms = []
    b = fld("Industry", "Industries", "industries", "industries_industry")
    b.synonyms = [f"s{i}" for i in range(names.MAX_SYNONYMS)]
    v = view(a, b)
    names.disambiguate_labels(v)
    assert a.synonyms == ["Industry"]
    assert len(b.synonyms) == names.MAX_SYNONYMS and "Industry" not in b.synonyms
