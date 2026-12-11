"""F2: Power BI physical source provenance, Power Query transforms and sourceColumn renames."""

from __future__ import annotations

from typing import Any, Dict

from semabridge.endpoints.bi.powerbi_fabric.m_source import m_column_renames, m_transform_steps, parse_m_source_location
from semabridge.endpoints.bi.powerbi_fabric.pbix_extractor import tmsl_dict_to_sir
from semabridge.endpoints.data.snowflake.compiler import compile_snowflake_plan
from semabridge.sir import DropLedger

_SF_M = (
    'let Source = Snowflake.Databases("acct.snowflakecomputing.com","WH"), '
    'DB = Source{[Name="PROD",Kind="Database"]}[Data], S = DB{[Name="SALES",Kind="Schema"]}[Data], '
    'T = S{[Name="ORDERS",Kind="Table"]}[Data], F = Table.SelectRows(T, each [STATUS] <> "CANCELLED"), '
    'R = Table.RenameColumns(F,{{"AMT","Amount"}}) in R'
)
_DBX_M = (
    'let Source = Databricks.Catalogs("host", "/sql/1.0/warehouses/x"), C = Source{[Name="main",Kind="Database"]}[Data], '
    'S = C{[Name="gold",Kind="Schema"]}[Data], T = S{[Name="orders",Kind="Table"]}[Data] in T'
)
_SQL_M = 'let Source = Sql.Database("srv", "AdventureWorks"), T = Source{[Schema="dbo",Item="DimCustomer"]}[Data] in T'


def _bim(expression: str, columns: Any = None) -> Dict[str, Any]:
    cols = columns or [
        {"name": "Amount", "dataType": "double", "sourceColumn": "Amount"},
        {"name": "Status", "dataType": "string", "sourceColumn": "STATUS"},
    ]
    return {
        "model": {
            "tables": [
                {
                    "name": "Orders",
                    "columns": cols,
                    "partitions": [{"name": "p", "source": {"type": "m", "expression": expression}}],
                    "measures": [{"name": "Total", "expression": "SUM(Orders[Amount])"}],
                }
            ]
        }
    }


def test_physical_platform_follows_the_m_connector() -> None:
    for expr, platform in ((_SF_M, "snowflake"), (_DBX_M, "databricks"), (_SQL_M, "sqlserver")):
        (table,) = tmsl_dict_to_sir(_bim(expr)).tables
        assert table.physical_platform == platform, expr
    (unknown,) = tmsl_dict_to_sir(_bim('let S = Csv.Document(File.Contents("x.csv")) in S')).tables
    assert unknown.physical_platform is None and unknown.physical_database is None


def test_snowflake_location_from_m_is_used_by_the_snowflake_target() -> None:
    model = tmsl_dict_to_sir(_bim(_SF_M))
    sql = compile_snowflake_plan(model, {"database": "AN", "schema": "S"}).artifacts["semantic_view.sql"]
    assert '"PROD"."SALES"."ORDERS"' in sql


def test_row_changing_power_query_steps_are_recorded_per_table() -> None:
    model = tmsl_dict_to_sir(_bim(_SF_M))
    entry = next(e for e in DropLedger.from_model(model).entries if e.reason_code == "power_query_transform_not_migrated")
    assert entry.object_id == "orders" and "Table.SelectRows" in entry.reason_detail
    assert "Table.RenameColumns" not in entry.reason_detail  # renames are mapped, not lost
    assert m_transform_steps(_DBX_M) == []


def test_source_column_and_m_renames_map_to_the_physical_column() -> None:
    assert m_column_renames(_SF_M) == {"Amount": "AMT"}
    model = tmsl_dict_to_sir(_bim(_SF_M))
    cols = {c.column_id: c for c in model.tables[0].columns}
    assert (cols["amount"].source_name, cols["amount"].presentation.label) == ("AMT", "Amount")
    assert (cols["status"].source_name, cols["status"].presentation.label) == ("STATUS", "Status")
    # The DAX measure still resolves the display name.
    assert model.metric_map()["total"].is_deployable
    sql = compile_snowflake_plan(model, {}).artifacts["semantic_view.sql"]
    assert 'ORDERS."AMT"' in sql


def test_parse_location_carries_platform() -> None:
    loc = parse_m_source_location(_SF_M)
    assert loc is not None and (loc.database, loc.schema, loc.table, loc.platform) == ("PROD", "SALES", "ORDERS", "snowflake")


# ---- Row/value-changing Power Query steps fail closed per metric ------------------------------------------

from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin  # noqa: E402
from semabridge.engine.post_deploy import demote_for_target  # noqa: E402

_NAV = (
    'let Source = Snowflake.Databases("a","WH"), DB = Source{[Name="PROD",Kind="Database"]}[Data], '
    'S = DB{[Name="SALES",Kind="Schema"]}[Data], T = S{[Name="ORDERS",Kind="Table"]}[Data]'
)


def _deployed(expression: str) -> Dict[str, str]:
    model = demote_for_target(tmsl_dict_to_sir(_bim(expression)), "snowflake", SnowflakeEndpointPlugin())
    return {m.metric_id: getattr(m.expr, "reason_code", "deployable") for m in model.metrics}


def test_metric_over_filtered_source_table_is_demoted_naming_the_step() -> None:
    model = demote_for_target(tmsl_dict_to_sir(_bim(_SF_M)), "snowflake", SnowflakeEndpointPlugin())
    total = model.metric_map()["total"]
    assert total.expr.reason_code == "power_query_transform_not_migrated"
    assert "Table.SelectRows" in total.expr.reason_detail


def test_renames_selection_ordering_and_lossless_types_do_not_demote() -> None:
    steps = (
        ', A = Table.RenameColumns(T,{{"AMT","Amount"}}), B = Table.SelectColumns(A,{"Amount","STATUS"}), '
        'C = Table.RemoveColumns(B,{"X"}), D = Table.ReorderColumns(C,{"STATUS","Amount"}), '
        'E = Table.TransformColumnTypes(D,{{"Amount", type number},{"STATUS", type text}}), '
        'F = Table.Sort(E,{{"Amount", Order.Ascending}}), G = Table.Buffer(F) in G'
    )
    assert m_transform_steps(_NAV + steps) == []
    assert _deployed(_NAV + steps) == {"total": "deployable"}


def test_lossy_type_cast_demotes_over_any_source() -> None:
    # Power BI rounds a DECIMAL warehouse column cast to Int64; the target would read the unrounded column.
    typed = _NAV + ', A = Table.TransformColumnTypes(T,{{"Amount", Int64.Type}}) in A'
    assert m_transform_steps(typed) == ["Table.TransformColumnTypes (to Int64.Type)"]
    assert _deployed(typed) != {"total": "deployable"}
    csv = 'let S = Csv.Document(File.Contents("x.csv")), A = Table.TransformColumnTypes(S,{{"Amount", Int64.Type}}) in A'
    assert m_transform_steps(csv) == ["Table.TransformColumnTypes (to Int64.Type)"]


def test_native_sql_and_unknown_table_functions_demote() -> None:
    native = 'let Source = Sql.Database("s", "db", [Query="SELECT a, dateadd(month, 6, d) d FROM t"]) in Source'
    assert m_transform_steps(native) == ["native SQL query"]
    unknown = _NAV + ', A = Table.SomeFutureFunction(T) in A'
    assert m_transform_steps(unknown) == ["Table.SomeFutureFunction"]
