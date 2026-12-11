"""W4: Power BI / Tableau extractor fidelity — failures surfaced, never silently dropped or faked."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict

import pandas as pd
import pytest

from semabridge.endpoints.bi.powerbi_fabric.discovery import discover_powerbi_files
from semabridge.endpoints.bi.powerbi_fabric.m_source import PhysicalLocation, parse_m_source_location
from semabridge.endpoints.bi.powerbi_fabric.pbix_extractor import tmsl_dict_to_sir_with_issues
from semabridge.endpoints.bi.powerbi_fabric.pbix_reader import read_pbix_as_tmsl
from semabridge.endpoints.bi.powerbi_fabric.extraction_issues import IssueLog
from semabridge.endpoints.bi.powerbi_fabric.plugin import PowerBIEndpointPlugin
from semabridge.endpoints.bi.tableau import emit_tableau_tds_xml, parse_twb_xml_to_sir
from semabridge.sir import AggOp, GrainLockedAgg, JoinCardinality, SynonymOrigin, UnresolvedExpr
from semabridge.spi import RunCredentials


def _sales_tmsl(**model_extra: Any) -> Dict[str, Any]:
    return {
        "name": "W4",
        "model": {
            "tables": [
                {
                    "name": "Sales",
                    "columns": [
                        {"name": "Amount", "dataType": "decimal"},
                        {"name": "Region", "dataType": "string"},
                        {"name": "CustKey", "dataType": "int64"},
                        {"name": "Weird", "dataType": "string", "type": "calculated", "expression": "PATHITEM([Region], 1)"},
                        {"name": "Double", "dataType": "decimal", "type": "calculated", "expression": "[Amount] * 2"},
                    ],
                    "measures": [{"name": "Total", "expression": "SUM(Sales[Amount])"}],
                    "partitions": [{"source": {"type": "m", "expression": (
                        'let Source = Sql.Database("srv", "SalesDb"), t = Source{[Schema="dbo",Item="FactSales"]}[Data] in t'
                    )}}],
                },
                {
                    "name": "Customer",
                    "columns": [{"name": "CustKey", "dataType": "int64"}, {"name": "Name", "dataType": "string"}],
                },
                {
                    "name": "Time Intelligence",
                    "calculationGroup": {"calculationItems": [{"name": "YTD", "expression": "CALCULATE(SELECTEDMEASURE(), DATESYTD('Date'[Date]))"}]},
                    "columns": [{"name": "Name", "dataType": "string"}],
                },
            ],
            "relationships": [
                {"name": "r1", "fromTable": "Sales", "fromColumn": "CustKey", "toTable": "Customer", "toColumn": "CustKey",
                 "fromCardinality": "one", "toCardinality": "one"},
                {"name": "r2", "fromTable": "Sales", "fromColumn": "Weird", "toTable": "Customer", "toColumn": "Name"},
            ],
            **model_extra,
        },
    }


def test_untranslatable_calc_column_is_removed_and_surfaced_not_kept_physical() -> None:
    result = tmsl_dict_to_sir_with_issues(_sales_tmsl())
    sales = result.model.table_map()["sales"]
    assert sales.get_column("weird") is None
    assert [c.column_id for c in sales.calculated_columns] == ["double"]
    codes = {(i.object_type, i.reason_code) for i in result.issues}
    assert ("calculated_column", "calculated_column_untranslatable") in codes
    # The relationship keyed on the dropped calc column is dropped visibly too.
    assert ("relationship", "relationship_endpoint_missing") in codes
    assert [j.join_id for j in result.model.joins] == ["r1"]


def test_one_to_one_cardinality_and_m_source_location() -> None:
    model = tmsl_dict_to_sir_with_issues(_sales_tmsl()).model
    assert model.join_map()["r1"].cardinality == JoinCardinality.ONE_TO_ONE
    sales, customer = model.table_map()["sales"], model.table_map()["customer"]
    # A SQL Server location is kept with its provenance (no target uses it as its own location) and surfaced.
    assert sales.physical_platform == "sqlserver" and sales.physical_table == "FactSales"
    assert "source_location_not_portable" in {i.reason_code for i in model.extraction_issues}
    assert (customer.physical_database, customer.physical_schema, customer.physical_table) == (None, None, None)


def test_calculation_group_excluded_with_reason_including_items() -> None:
    result = tmsl_dict_to_sir_with_issues(_sales_tmsl())
    assert "time_intelligence" not in result.model.table_map()
    calc_group = [i for i in result.issues if i.reason_code == "calculation_group_unsupported"]
    assert {i.object_type for i in calc_group} == {"table", "calculation_item"}
    assert all(i.disposition == "excluded_by_design" for i in calc_group)


def test_rls_roles_become_security_policies_and_perspectives_are_surfaced() -> None:
    roles = [
        {"name": "West", "tablePermissions": [{"name": "Sales", "filterExpression": "[Region] = \"West\""}]},
        {"name": "Me", "tablePermissions": [{"name": "Customer", "filterExpression": "PATHCONTAINS([Name], USERPRINCIPALNAME())"}]},
    ]
    result = tmsl_dict_to_sir_with_issues(_sales_tmsl(roles=roles, perspectives=[{"name": "Exec", "tables": [{"name": "Sales"}]}]))
    assert [(p.role_name, p.table_id) for p in result.model.security_policies] == [("West", "sales")]
    codes = {i.reason_code for i in result.issues}
    assert {"rls_filter_untranslatable", "perspective_unsupported"} <= codes


def test_authored_linguistic_synonyms_extracted_but_suggested_ignored() -> None:
    content = {"Entities": {
        "sales.total": {"Definition": {"Binding": {"ConceptualEntity": "Sales", "ConceptualProperty": "Total"}},
                        "Terms": [{"Revenue": {}}, {"Turnover": {"State": "Suggested"}}]},
        "sales": {"Definition": {"Binding": {"ConceptualEntity": "Sales"}}, "Terms": [{"Orders": {"State": "Authored"}}]},
    }}
    cultures = [{"name": "en-US", "linguisticMetadata": {"content": json.dumps(content), "contentType": "json"}}]
    model = tmsl_dict_to_sir_with_issues(_sales_tmsl(cultures=cultures)).model
    total = model.metric_map()["total"].presentation
    assert total.synonyms == ("Revenue",)
    assert total.synonym_origins["Revenue"] == SynonymOrigin.AUTHORED
    assert model.table_map()["sales"].presentation.synonyms == ("Orders",)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ('let S = Snowflake.Databases("acct.snowflakecomputing.com","WH"), D = S{[Name="SALES_DB",Kind="Database"]}[Data],'
         ' C = D{[Name="PUBLIC",Kind="Schema"]}[Data], T = C{[Name="ORDERS",Kind="Table"]}[Data] in T',
         PhysicalLocation("SALES_DB", "PUBLIC", "ORDERS", "snowflake")),
        ('let S = Databricks.Catalogs("adb.net","/sql/1.0/x",[]), c = S{[Name="main",Kind="Database"]}[Data],'
         ' s = c{[Name="mart",Kind="Schema"]}[Data], t = s{[Name="sales",Kind="Table"]}[Data] in t',
         PhysicalLocation("main", "mart", "sales", "databricks")),
        # A plain native read of one table is that table (F2); any other native SQL has no location.
        ('let S = Sql.Database("srv", "db", [Query="SELECT * FROM x"]) in S', PhysicalLocation("db", None, "x", "sqlserver")),
        ('let S = Sql.Database("srv", "db", [Query="SELECT * FROM x WHERE y = 1"]) in S', None),
        ('let a = Sql.Database("s","d"){[Schema="dbo",Item="A"]}[Data], b = Sql.Database("s","d"){[Schema="dbo",Item="B"]}[Data] in a', None),
        ('let S = Excel.Workbook(File.Contents("x.xlsx")) in S', None),
    ],
)
def test_m_source_parsing(expression: str, expected: Any) -> None:
    assert parse_m_source_location(expression) == expected


class _FakeRay:
    def __init__(self, _path: str) -> None:
        self.schema = pd.DataFrame([{"TableName": "Sales", "ColumnName": "Amount", "PandasDataType": "float64"}])
        self.relationships = pd.DataFrame([{"FromTableName": "Sales", "FromColumnName": "Amount", "ToTableName": "",
                                            "ToColumnName": "", "IsActive": 1, "Cardinality": "1:1", "CrossFilteringBehavior": "Single"}])
        empty = pd.DataFrame()
        for attr in ("dax_columns", "power_query", "dax_tables", "tmschema_calculation_groups", "tmschema_calculation_items",
                     "rls", "perspectives", "tmschema_linguistic_metadata"):
            setattr(self, attr, empty)

    @property
    def dax_measures(self) -> pd.DataFrame:
        raise RuntimeError("corrupt DataModel")


def test_pbix_rowset_failures_are_recorded_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    import pbixray

    monkeypatch.setattr(pbixray, "PBIXRay", _FakeRay)
    log = IssueLog()
    tmsl = read_pbix_as_tmsl(Path("x.pbix"), log)
    assert tmsl["model"]["relationships"] == []
    codes = {i.reason_code for i in log.entries}
    assert {"pbix_measures_unreadable", "relationship_incomplete"} <= codes
    assert any("corrupt DataModel" in i.reason_detail for i in log.entries)


def test_pbix_path_guard_requires_tenant_and_explicit_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plugin = PowerBIEndpointPlugin()
    with pytest.raises(PermissionError, match="tenant"):
        plugin.extract_to_sir({"pbix_path": ".semabridge_runtime/uploads/default/m.pbix"}, RunCredentials())
    bim = tmp_path / "m.bim"
    bim.write_text(json.dumps(_sales_tmsl()), encoding="utf-8")
    with pytest.raises(PermissionError, match="outside allowed"):
        plugin.extract_to_sir({"pbix_path": str(bim)}, RunCredentials())
    monkeypatch.setenv("SEMABRIDGE_MODEL_ROOTS", str(tmp_path))
    assert plugin.extract_to_sir({"pbix_path": str(bim)}, RunCredentials()).table_map()["sales"]


def test_discovery_lists_only_the_callers_tenant_uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for tenant in ("tenant_a", "tenant_b"):
        folder = tmp_path / ".semabridge_runtime" / "uploads" / tenant
        folder.mkdir(parents=True)
        (folder / f"{tenant}.pbix").write_bytes(b"x")
    listed = {Path(o.value).name for o in discover_powerbi_files({"_tenant_id": "tenant_a"})}
    assert listed == {"tenant_a.pbix"}
    assert discover_powerbi_files({}) == []


_TWB = """
<workbook><datasources><datasource name="ds">
  <connection class="federated">
    <relation type="join" join="inner">
      <clause type="join"><expression op="AND">
        <expression op="="><expression op="[Orders].[Cust ID]"/><expression op="[Customers].[Cust ID]"/></expression>
        <expression op="="><expression op="[Orders].[Region]"/><expression op="[Customers].[Region]"/></expression>
      </expression></clause>
      <relation type="join" join="left">
        <clause type="join"><expression op="="><expression op="[Orders].[Prod ID]"/><expression op="[Products].[Prod ID]"/></expression></clause>
        <relation type="table" name="Orders" table="[dbo].[Orders]"/>
        <relation type="table" name="Products" table="[dbo].[Products]"/>
      </relation>
      <relation type="table" name="Customers" table="[dbo].[Customers]"/>
    </relation>
    <relation type="table" name="Products2" table="[dbo].[Products]"/>
  </connection>
  <metadata-records>
    <metadata-record class="column"><remote-name>Sales</remote-name><local-name>[Sales]</local-name><parent-name>[Orders]</parent-name><local-type>real</local-type></metadata-record>
    <metadata-record class="column"><remote-name>Cust ID</remote-name><local-name>[Cust ID]</local-name><parent-name>[Orders]</parent-name><local-type>integer</local-type></metadata-record>
    <metadata-record class="column"><remote-name>Region</remote-name><local-name>[Region]</local-name><parent-name>[Orders]</parent-name><local-type>string</local-type></metadata-record>
    <metadata-record class="column"><remote-name>Prod ID</remote-name><local-name>[Prod ID]</local-name><parent-name>[Orders]</parent-name><local-type>integer</local-type></metadata-record>
    <metadata-record class="column"><remote-name>Cust ID</remote-name><local-name>[Cust ID (Customers)]</local-name><parent-name>[Customers]</parent-name><local-type>integer</local-type></metadata-record>
    <metadata-record class="column"><remote-name>Region</remote-name><local-name>[Region (Customers)]</local-name><parent-name>[Customers]</parent-name><local-type>string</local-type></metadata-record>
    <metadata-record class="column"><remote-name>Segment</remote-name><local-name>[Segment]</local-name><parent-name>[Customers]</parent-name><local-type>string</local-type></metadata-record>
    <metadata-record class="column"><remote-name>Prod ID</remote-name><local-name>[Prod ID (Products)]</local-name><parent-name>[Products]</parent-name><local-type>integer</local-type></metadata-record>
    <metadata-record class="column"><remote-name>Prod ID</remote-name><local-name>[Prod ID (Products2)]</local-name><parent-name>[Products2]</parent-name><local-type>integer</local-type></metadata-record>
  </metadata-records>
  <object-graph><relationships>
    <relationship>
      <expression op="="><expression op="[Prod ID]"/><expression op="[Prod ID (Products2)]"/></expression>
      <first-end-point object-id="Orders"/><second-end-point object-id="Products2" unique-key="true"/>
    </relationship>
  </relationships></object-graph>
  <column caption="Customer Segment" datatype="string" name="[Segment]" role="dimension"/>
  <column caption="Big Sale" datatype="boolean" name="[Calculation_1]" role="dimension"><calculation class="tableau" formula="[Sales] &gt; 100"/></column>
  <column caption="Fixed Dim" datatype="real" name="[Calculation_2]" role="dimension"><calculation class="tableau" formula="{ FIXED [Region] : SUM([Sales]) }"/></column>
  <column caption="Avg Cust Sales" datatype="real" name="[Calculation_3]" role="measure"><calculation class="tableau" formula="AVG({ FIXED [Cust ID] : SUM([Sales]) })"/></column>
  <column caption="Total Sales" datatype="real" name="[Calculation_4]" role="measure"><calculation class="tableau" formula="SUM([Sales])"/></column>
</datasource></datasources></workbook>
"""


def test_tableau_columns_belong_to_their_metadata_record_parent() -> None:
    tables = parse_twb_xml_to_sir(_TWB, "w4").table_map()
    assert {c.column_id for c in tables["orders"].columns} >= {"sales", "cust_id", "region", "prod_id"}
    assert {c.column_id for c in tables["customers"].columns} == {"cust_id", "region", "segment"}
    assert tables["customers"].get_column("segment").presentation.label == "Customer Segment"
    assert (tables["orders"].physical_schema, tables["orders"].physical_table) == ("dbo", "Orders")


def test_tableau_multi_clause_nested_and_object_model_joins_with_unique_ids() -> None:
    model = parse_twb_xml_to_sir(_TWB, "w4")
    by_pair = {(j.from_table_id, j.to_table_id): j for j in model.joins}
    assert [(k.from_column_id, k.to_column_id) for k in by_pair[("orders", "customers")].keys] == [
        ("cust_id", "cust_id"), ("region", "region")]
    assert ("orders", "products") in by_pair
    assert by_pair[("orders", "products2")].cardinality == JoinCardinality.MANY_TO_ONE
    assert len({j.join_id for j in model.joins}) == len(model.joins)


def test_tableau_dimension_calcs_and_fixed_lod_outer_aggregation() -> None:
    model = parse_twb_xml_to_sir(_TWB, "w4")
    orders = model.table_map()["orders"]
    assert [c.column_id for c in orders.calculated_columns] == ["big_sale"]
    metrics = model.metric_map()
    assert "big_sale" not in metrics
    assert isinstance(metrics["fixed_dim"].expr, UnresolvedExpr)
    assert metrics["fixed_dim"].expr.reason_code == "calculated_dimension_untranslatable"
    avg_lod = metrics["avg_cust_sales"].expr
    assert isinstance(avg_lod, GrainLockedAgg) and avg_lod.outer_agg == AggOp.AVG
    assert metrics["total_sales"].is_deployable


def test_tableau_duplicate_table_pairs_get_unique_join_ids() -> None:
    xml = """<datasource><connection>
      <relation type="join"><clause type="join"><expression op="="><expression op="[A].[k]"/><expression op="[B].[k]"/></expression></clause>
        <relation type="table" name="A"/><relation type="table" name="B"/></relation>
      <relation type="join"><clause type="join"><expression op="="><expression op="[A].[k2]"/><expression op="[B].[k2]"/></expression></clause>
        <relation type="table" name="A"/><relation type="table" name="B"/></relation>
    </connection></datasource>"""
    ids = [j.join_id for j in parse_twb_xml_to_sir(xml, "dup").joins]
    assert ids == ["j_a_b", "j_a_b_2"]


def test_tableau_export_writes_relations_joins_and_roles() -> None:
    model = parse_twb_xml_to_sir(_TWB, "w4")
    ds = ET.fromstring(emit_tableau_tds_xml(model))
    rel_names = {r.attrib.get("name") for r in ds.iter("relation") if r.attrib.get("type") == "table"}
    assert {"Orders", "Customers", "Products"} <= rel_names
    assert any(e.attrib.get("op") == "AND" for e in ds.iter("expression"))
    roles = {c.attrib["name"]: c.attrib["role"] for c in ds.findall("column")}
    assert roles["[Segment]"] == "dimension"
    assert roles["[Sales]"] == "measure"
    formulas = [c.find("calculation").attrib["formula"] for c in ds.findall("column") if c.find("calculation") is not None]
    assert "AVG({ FIXED [Cust ID] : SUM([Sales]) })" in formulas
    assert "0" not in formulas
