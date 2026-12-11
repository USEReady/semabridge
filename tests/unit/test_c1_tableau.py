"""C1: Tableau calculation syntax, row-level measures, dimensionless FIXED, unique ids, export names, issues."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Dict

import pytest

from semabridge.endpoints.bi.tableau import emit_tableau_tds_xml, parse_twb_xml_to_sir
from semabridge.endpoints.bi.tableau.syntax import tableau_to_dax
from semabridge.sir import AggOp, ContextModifier, MeasureAgg, ScalarCase, UnresolvedExpr
from semabridge.sir.drop_ledger import DropLedger

_RECORDS = "".join(
    f'<metadata-record class="column"><remote-name>{remote}</remote-name><local-name>[{local}]</local-name>'
    f"<parent-name>[{parent}]</parent-name><local-type>{typ}</local-type></metadata-record>"
    for remote, local, parent, typ in (
        ("Cust ID", "Cust ID", "Orders", "integer"), ("Sales", "Sales", "Orders", "real"),
        ("Region", "Region", "Orders", "string"), ("Cust ID", "Cust ID (Customers)", "Customers", "integer"),
        ("Segment", "Segment", "Customers", "string"),
    )
)


def _twb(columns: str, extra_join: str = "") -> str:
    return f"""<workbook><datasources><datasource name="ds"><connection class="snowflake">
<relation type="join" join="inner">
  <clause type="join"><expression op="="><expression op="[Orders].[Cust ID]"/><expression op="[Customers].[Cust ID]"/></expression></clause>
  <relation name="Orders" table="[dbo].[ORDERS]" type="table"/><relation name="Customers" table="[dbo].[CUSTOMERS]" type="table"/>
</relation>{extra_join}
<metadata-records>{_RECORDS}</metadata-records></connection>{columns}</datasource></datasources></workbook>"""


def _calc(name: str, caption: str, role: str, formula: str, aggregation: str = "") -> str:
    agg = f' aggregation="{aggregation}"' if aggregation else ""
    formula = formula.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    return (f'<column name="[{name}]" caption="{caption}" role="{role}" datatype="real"{agg}>'
            f'<calculation class="tableau" formula="{formula}"/></column>')


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("IF [a] > 1 THEN 'x' ELSEIF [a] = 0 THEN \"y\" ELSE 'z' END", 'IF([a] > 1, "x", IF([a] = 0, "y", "z"))'),
        ("IF [a] == 1 THEN 1 END", "IF([a] = 1, 1)"),
        ("CASE [r] WHEN 'E' THEN 1 WHEN 'W' THEN 2 ELSE 0 END", 'IF(([r]) = ("E"), 1, IF(([r]) = ("W"), 2, 0))'),
        ("IIF([a] != 1, ZN([b]), NULL)", "IF([a] <> 1, COALESCE([b], 0), BLANK())"),
        ("COUNTD([c]) // trailing comment", "DISTINCTCOUNTNOBLANK ([c])"),  # COUNTD ignores NULLs
    ],
)
def test_tableau_statement_syntax_translates(formula: str, expected: str) -> None:
    assert tableau_to_dax(formula, lambda n: f"[{n}]") == expected


@pytest.mark.parametrize("formula", ["[a] % 2", "IIF([a], 1, 2, 3)", "IF [a] THEN 1", "SUM({FIXED : SUM([a])}) / 2"])
def test_tableau_unsupported_syntax_raises(formula: str) -> None:
    with pytest.raises(ValueError):
        tableau_to_dax(formula, lambda n: f"[{n}]")


def _parse(columns: str, extra_join: str = ""):  # noqa: ANN202
    return parse_twb_xml_to_sir(_twb(columns, extra_join), "wb")


def test_if_elseif_dimension_becomes_calculated_column() -> None:
    model = _parse(_calc("Calculation_1", "Band", "dimension",
                         "IF [Sales] > 100 THEN 'High' ELSEIF [Sales] > 10 THEN 'Mid' ELSE 'Low' END"))
    orders = model.table_map()["orders"]
    assert [c.column_id for c in orders.calculated_columns] == ["band"]
    assert isinstance(orders.calculated_columns[0].expr, ScalarCase)


def test_row_level_measure_is_aggregated_over_the_row_expression() -> None:
    model = _parse(_calc("Calculation_6", "Line", "measure", "[Sales] * 2", "Sum")
                   + _calc("Calculation_7", "Line Avg", "measure", "[Calculation_6] + 1", "Avg")
                   + _calc("Calculation_8", "Ratio", "measure", "SUM([Calculation_6]) / SUM([Sales])"))
    metrics = model.metric_map()
    line = metrics["line"].expr
    assert isinstance(line, MeasureAgg) and line.op == AggOp.SUM and line.table_id == "orders"
    nested = metrics["line_avg"].expr
    assert isinstance(nested, MeasureAgg) and nested.op == AggOp.AVG
    assert "sales" in nested.model_dump_json()  # the referenced row-level calc is inlined
    assert all(m.is_deployable for m in model.metrics)


def test_dimensionless_fixed_is_a_table_scoped_total_not_a_plain_sum() -> None:
    model = _parse(_calc("Calculation_4", "Grand", "measure", "{FIXED : SUM([Sales])}")
                   + _calc("Calculation_5", "Grand Count", "measure", "COUNT({FIXED : SUM([Sales])})"))
    grand = model.metric_map()["grand"].expr
    assert isinstance(grand, ContextModifier) and set(grand.clear_tables) == {"orders", "customers"}
    assert isinstance(model.metric_map()["grand_count"].expr, UnresolvedExpr)
    ds = ET.fromstring(emit_tableau_tds_xml(model))
    formulas = {c.attrib["caption"]: c.find("calculation").attrib["formula"] for c in ds.findall("column") if c.find("calculation") is not None}
    assert formulas["Grand"] == "{ FIXED : SUM([Sales]) }"


def test_duplicate_captions_get_unique_ids_and_keep_their_own_formulas() -> None:
    model = _parse(_calc("Calculation_2", "Total Sales", "measure", "SUM([Sales])")
                   + _calc("Calculation_5", "Total Sales", "measure", "SUM([Sales]) * 2"))
    by_formula: Dict[str, str] = {m.source_formula: m.metric_id for m in model.metrics}
    assert by_formula == {"SUM([Sales])": "total_sales", "SUM([Sales]) * 2": "total_sales_calculation_5"}
    assert isinstance(model.metric_map()["total_sales"].expr, MeasureAgg)
    assert model.metric_map()["total_sales_calculation_5"].expr.kind == "metric_op"


def test_export_keeps_original_field_names_unless_they_collide() -> None:
    model = _parse(_calc("Calculation_3", "Seg Sales", "measure", "{FIXED [Segment] : SUM([Sales])}", "Avg"))
    ds = ET.fromstring(emit_tableau_tds_xml(model))
    names = {c.attrib["name"] for c in ds.findall("column")}
    assert {"[Cust ID]", "[Sales]", "[Segment]", "[Cust ID (Customers)]"} <= names
    assert "[Cust ID (Orders)]" not in names
    formulas = [c.find("calculation").attrib["formula"] for c in ds.findall("column") if c.find("calculation") is not None]
    assert "AVG({ FIXED [Segment] : SUM([Sales]) })" in formulas


def test_skipped_joins_and_columns_are_extraction_issues_in_the_drop_ledger() -> None:
    bad_join = """<relation type="join" join="inner"><clause type="join"><expression op="&gt;">
<expression op="[Orders].[Sales]"/><expression op="[Customers].[Segment]"/></expression></clause>
<relation name="Orders" table="[dbo].[ORDERS]" type="table"/><relation name="Customers" table="[dbo].[CUSTOMERS]" type="table"/></relation>
<metadata-records><metadata-record class="column"><remote-name>X</remote-name><local-name>[X]</local-name>
<parent-name>[Ghost]</parent-name></metadata-record></metadata-records>"""
    model = _parse('<column name="[Orphan]" datatype="string" role="dimension"/>', bad_join)
    codes = {(i.object_type, i.reason_code) for i in model.extraction_issues}
    assert ("join", "join_condition_unsupported") in codes
    assert ("table", "column_owner_unknown") in codes
    ledger_codes = {e.reason_code for e in DropLedger.from_model(model).entries}
    assert {"join_condition_unsupported", "column_owner_unknown"} <= ledger_codes
