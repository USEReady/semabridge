"""C1: Power BI source locations, relationship direction, DAX escaping, Fabric receipts and PBIP/TMDL input."""

from __future__ import annotations

from pathlib import Path

import pytest

from semabridge.endpoints.bi.powerbi_fabric.pbix_extractor import extract_pbix, tmsl_dict_to_sir, tmsl_dict_to_sir_with_issues
from semabridge.endpoints.bi.powerbi_fabric.plugin import FabricEndpointPlugin, PowerBIEndpointPlugin
from semabridge.endpoints.data.snowflake.compiler import compile_snowflake_plan
from semabridge.sir import JoinCardinality, ScalarCase, SIRModel
from semabridge.sir.drop_ledger import DropLedger
from semabridge.spi import RunCredentials

_SNOWFLAKE_M = ('let S = Snowflake.Databases("a.snowflakecomputing.com","WH"), D = S{[Name="SALES_DB",Kind="Database"]}[Data],'
                ' C = D{[Name="PUBLIC",Kind="Schema"]}[Data], T = C{[Name="Orders",Kind="Table"]}[Data] in T')
_SQLSERVER_M = 'let Source = Sql.Database("srv", "AdventureWorks"), t = Source{[Schema="dbo",Item="DimCustomer"]}[Data] in t'


def _tmsl(from_card: str = "many", to_card: str = "one", swap: bool = False) -> dict:
    rel = {"name": "r", "fromTable": "Orders", "fromColumn": "CustID", "toTable": "Customer", "toColumn": "CustID",
           "fromCardinality": from_card, "toCardinality": to_card}
    if swap:
        rel.update(fromTable="Customer", toTable="Orders")
    return {"model": {"tables": [
        {"name": "Orders", "columns": [{"name": "CustID", "dataType": "int64"}, {"name": "Amount", "dataType": "decimal"}],
         "measures": [{"name": "Total", "expression": "SUM(Orders[Amount])"}],
         "partitions": [{"source": {"type": "m", "expression": _SNOWFLAKE_M}}]},
        {"name": "Customer", "columns": [{"name": "CustID", "dataType": "int64"}, {"name": "Region", "dataType": "string"}],
         "partitions": [{"source": {"type": "m", "expression": _SQLSERVER_M}}]},
    ], "relationships": [rel]}}


def test_only_warehouse_platform_locations_are_trusted_and_casing_is_preserved() -> None:
    result = tmsl_dict_to_sir_with_issues(_tmsl())
    tables = result.model.table_map()
    orders, customer = tables["orders"], tables["customer"]
    assert (orders.physical_database, orders.physical_schema, orders.physical_table) == ("SALES_DB", "PUBLIC", "Orders")
    # A SQL Server location is kept with its provenance; targets only use locations from their own platform.
    assert (customer.physical_database, customer.physical_schema, customer.physical_table) == ("AdventureWorks", "dbo", "DimCustomer")
    assert (orders.physical_platform, customer.physical_platform) == ("snowflake", "sqlserver")
    issue = next(i for i in result.model.extraction_issues if i.reason_code == "source_location_not_portable")
    assert issue.object_id == "customer" and "AdventureWorks.dbo.DimCustomer" in issue.reason_detail
    sql = compile_snowflake_plan(result.model, {"database": "AN", "schema": "S"}).artifacts["semantic_view.sql"]
    assert "AdventureWorks" not in sql and '"dbo"' not in sql


def test_one_to_many_relationship_is_normalised_to_many_to_one() -> None:
    model = tmsl_dict_to_sir(_tmsl("one", "many", swap=True))
    (join,) = model.joins
    assert (join.from_table_id, join.to_table_id, join.cardinality) == ("orders", "customer", JoinCardinality.MANY_TO_ONE)
    assert [(k.from_column_id, k.to_column_id) for k in join.keys] == [("custid", "custid")]
    assert {t.table_id: t.is_fact for t in model.tables} == {"orders": True, "customer": False}
    sql = compile_snowflake_plan(model, {"database": "AN", "schema": "S"}).artifacts["semantic_view.sql"]
    assert 'ORDERS ("CUSTID") REFERENCES CUSTOMER ("CUSTID")' in sql


def test_dax_metric_query_escapes_identifiers_and_strings() -> None:
    plugin = FabricEndpointPlugin()
    query = plugin.build_metric_query("v", ['Odd "x"] name'], dimensions=["'Cust''s'[Reg]]ion]", "Sales[Region]"])
    assert query == ("EVALUATE SUMMARIZECOLUMNS('Cust''s'[Reg]]ion], 'Sales'[Region], "
                     '"Odd ""x""] name", [Odd "x"]] name])')
    assert plugin.build_metric_query("v", ["Total"]) == 'EVALUATE ROW("Total", [Total])'
    with pytest.raises(ValueError):
        plugin.build_metric_query("v", ["Total"], dimensions=["Region) , EVALUATE x"])
    with pytest.raises(ValueError):
        plugin.build_metric_query("v", ["Total"], where_sql="1=1")


def test_fabric_deploy_does_not_claim_a_publish() -> None:
    model = SIRModel(model_id="m", name="m")
    receipt = FabricEndpointPlugin().deploy_from_sir(model, {"workspace_id": "w", "model_name": "m"}, RunCredentials())
    assert receipt["status"] == "not_published" and "not implemented" in receipt["error"]
    assert PowerBIEndpointPlugin().deploy_from_sir(model, {}, RunCredentials())["status"] == "dry_run"


_TABLE_TMDL = """table Sales
\tlineageTag: 1

\t/// Total revenue
\tmeasure 'Total Sales' = SUM(Sales[Amount])
\t\tformatString: #,0
\t\tdisplayFolder: KPIs

\tmeasure 'Big Total' =
\t\t\tVAR t = [Total Sales]
\t\t\tRETURN IF(t > 100, t, 0)
\t\tisHidden

\tcolumn Amount
\t\tdataType: decimal
\t\tsourceColumn: Amount

\tcolumn CustKey
\t\tdataType: int64
\t\tsourceColumn: CustKey

\tcolumn Band = IF([Amount] > 10, "Big", "Small")
\t\tdataType: string

\tpartition Sales = m
\t\tmode: import
\t\tsource =
\t\t\t\tlet
\t\t\t\t    Source = Snowflake.Databases("a.snowflakecomputing.com","WH"),
\t\t\t\t    D = Source{[Name="DB",Kind="Database"]}[Data],
\t\t\t\t    S = D{[Name="MART",Kind="Schema"]}[Data],
\t\t\t\t    T = S{[Name="FACT_SALES",Kind="Table"]}[Data]
\t\t\t\tin
\t\t\t\t    T
"""
_CUSTOMER_TMDL = """table 'Customer Dim'
\tcolumn CustKey
\t\tdataType: int64
\t\tisKey
\tcolumn Region
\t\tdataType: string

\thierarchy Geo
\t\tlevel Region
\t\t\tcolumn: Region
"""
_RELATIONSHIPS_TMDL = """relationship 7d1c-guid
\tfromColumn: 'Customer Dim'.CustKey
\ttoColumn: Sales.CustKey
\tfromCardinality: one
\ttoCardinality: many
\tcrossFilteringBehavior: bothDirections
"""
_ROLES_TMDL = """role West
\tmodelPermission: read
\ttablePermission 'Customer Dim' = [Region] = "West"
"""


def _write_pbip(root: Path) -> Path:
    definition = root / "Shop.SemanticModel" / "definition"
    (definition / "tables").mkdir(parents=True)
    (definition / "roles").mkdir()
    (definition / "model.tmdl").write_text("model Model\n\tculture: en-US\n\nref table Sales\n")
    (definition / "tables" / "Sales.tmdl").write_text(_TABLE_TMDL)
    (definition / "tables" / "Customer Dim.tmdl").write_text(_CUSTOMER_TMDL)
    (definition / "relationships.tmdl").write_text(_RELATIONSHIPS_TMDL)
    (definition / "roles" / "West.tmdl").write_text(_ROLES_TMDL)
    (root / "Shop.pbip").write_text('{"artifacts": [{"report": {"path": "Shop.Report"}}]}')
    return root / "Shop.pbip"


def test_pbip_tmdl_project_is_read_into_sir(tmp_path: Path) -> None:
    pbip = _write_pbip(tmp_path)
    result = extract_pbix(pbip)
    model = result.model
    sales, customer = model.table_map()["sales"], model.table_map()["customer_dim"]
    assert (sales.physical_database, sales.physical_schema, sales.physical_table) == ("DB", "MART", "FACT_SALES")
    assert isinstance(sales.calculated_columns[0].expr, ScalarCase)
    total = model.metric_map()["total_sales"]
    assert total.is_deployable and total.presentation.format_string == "#,0"
    assert total.presentation.description == "Total revenue" and total.presentation.display_folder == "KPIs"
    assert model.metric_map()["big_total"].presentation.is_hidden
    (join,) = model.joins
    assert (join.from_table_id, join.to_table_id, join.cardinality) == ("sales", "customer_dim", JoinCardinality.MANY_TO_ONE)
    assert customer.get_column("custkey").is_key and model.hierarchies[0].levels[0].column_id == "region"
    assert [(p.role_name, p.table_id) for p in model.security_policies] == [("West", "customer_dim")]
    assert extract_pbix(tmp_path / "Shop.SemanticModel").model.metric_map().keys() == model.metric_map().keys()


def test_pbip_without_definition_is_a_clear_unsupported_error(tmp_path: Path) -> None:
    (tmp_path / "Empty.SemanticModel").mkdir()
    (tmp_path / "Empty.pbip").write_text("{}")
    with pytest.raises(ValueError, match="Unsupported PBIP semantic model"):
        extract_pbix(tmp_path / "Empty.pbip")
    (tmp_path / "Lonely.pbip").write_text("{}")
    with pytest.raises(ValueError, match="no sibling"):
        extract_pbix(tmp_path / "Lonely.pbip")


def test_pbip_symlinked_definition_file_cannot_escape(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    _write_pbip(project)
    secret = tmp_path / "secret.tmdl"
    secret.write_text(_ROLES_TMDL)
    (project / "Shop.SemanticModel" / "definition" / "roles" / "Leak.tmdl").symlink_to(secret)
    with pytest.raises(PermissionError, match="outside"):
        extract_pbix(project / "Shop.pbip")


def test_pbip_drop_ledger_lists_unsupported_tmdl_objects(tmp_path: Path) -> None:
    pbip = _write_pbip(tmp_path)
    (tmp_path / "Shop.SemanticModel" / "definition" / "dataSources.tmdl").write_text("dataSource Legacy\n\tconnectionString: x\n")
    (tmp_path / "Shop.SemanticModel" / "definition" / "extra.tmdl").write_text("queryGroup G\n\tannotation a = 1\n")
    model = extract_pbix(pbip).model
    assert DropLedger.from_model(model) is not None


def test_auto_date_relationships_skipped_and_dax_call_scalar_lowering() -> None:
    from semabridge.endpoints.bi.powerbi_fabric.extraction_issues import IssueLog
    from semabridge.endpoints.bi.powerbi_fabric.tmsl_relationships import build_joins
    from semabridge.formula import parse_formula
    from semabridge.formula.scalar import ast_to_scalar
    from semabridge.sir import (
        SIRColumn,
        SIRDataType,
        SIRTable,
        ScalarCase,
        ScalarFunc,
        ScalarFuncName,
        ScalarOp,
    )

    tbl = SIRTable(
        table_id="t_emp",
        source_name="Employee",
        columns=(
            SIRColumn(column_id="hiredate", source_name="HireDate", data_type=SIRDataType.DATE),
            SIRColumn(column_id="termdate", source_name="TermDate", data_type=SIRDataType.DATE),
            SIRColumn(column_id="code", source_name="Code", data_type=SIRDataType.STRING),
            SIRColumn(column_id="name", source_name="Name", data_type=SIRDataType.STRING),
        ),
    )
    log = IssueLog()
    joins = build_joins(
        [
            {"fromTable": "Employee", "fromColumn": "HireDate", "toTable": "LocalDateTable_abc123", "toColumn": "Date"},
            {"fromTable": "DateTableTemplate_xyz", "fromColumn": "Date", "toTable": "Employee", "toColumn": "TermDate"},
        ],
        {"t_emp": tbl},
        log,
    )
    assert joins == []
    assert [i for i in log.entries if i.reason_code == "relationship_endpoint_missing"] == []

    tables_by_key = {"employee": tbl, "t_emp": tbl}
    for expr_text, expected_cls in (
        ("CONCATENATE(Employee[Code], Employee[Name])", ScalarOp),
        ('SWITCH(Employee[Code], "A", "Alpha", "Other")', ScalarCase),
        ("DATEDIFF(Employee[HireDate], Employee[TermDate], DAY)", ScalarFunc),
        ("LEFT(Employee[Code], 3)", ScalarFunc),
        ("MID(Employee[Name], 2, 4)", ScalarFunc),
    ):
        sc = ast_to_scalar(parse_formula(expr_text), "t_emp", tables_by_key, ())
        assert isinstance(sc, expected_cls)
    dd = ast_to_scalar(parse_formula("DATEDIFF(Employee[HireDate], Employee[TermDate], DAY)"), "t_emp", tables_by_key, ())
    assert dd.func == ScalarFuncName.DATE_DIFF
