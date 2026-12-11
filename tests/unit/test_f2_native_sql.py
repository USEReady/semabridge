"""F2: native SQL recognised as a plain read of one table (row- and value-preserving) by a small parser."""

from __future__ import annotations

from typing import Optional

import pytest

from semabridge.endpoints.bi.powerbi_fabric.m_source import PhysicalLocation, m_transform_steps, parse_m_source_location
from semabridge.endpoints.bi.powerbi_fabric.native_sql import PlainTableRead, native_sql_text, parse_plain_table_read

DEVICE = (
    'let Source = Value.NativeQuery(Snowflake.Databases("acct.azure", "COMPUTE_WAREHOUSE"){[Name="ANALYTICS_DB"]}[Data]'
    '{[Name="SEMANTIC_LAYER", Kind="Schema"]}[Data], "SELECT * FROM ""SEMANTIC_LAYER"".""DEVICE_INVENTORY""", null, '
    "[EnableFolding=true]) in Source"
)
INVENTORY = (
    'let x = Value.NativeQuery(Databricks.Catalogs(Hostname, HTTPPath, [Catalog=null]){[Name=Database,Kind="Database"]}'
    '[Data], "select * from "&Database&".ent_fdp_all_gold.t_period_dim", null, [EnableFolding=true]) in x'
)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ('SELECT * FROM "S"."T"', PlainTableRead(None, "S", "T")),
        ("select * from [db].[dbo].[Fact];", PlainTableRead("db", "dbo", "Fact")),
        ("SELECT `a`, b AS `B b`, t.c c2 FROM cat.sch.t", PlainTableRead("cat", "sch", "t", {"B b": "b", "c2": "c"})),
        ("SELECT [S].[Date].* FROM [S].[Date]", PlainTableRead(None, "S", "Date")),
        ("select distinct a from t", None),
        ("select * from t where a = 1", None),
        ("select * from a join b on a.x = b.x", None),
        ("select top 10 * from t", None),
        ("select * from t limit 5", None),
        ("select * from t union select * from u", None),
        ("select dateadd(month, 6, d) d from t", None),
        ("select a + 1 from t", None),
        ("select * from t -- note", None),
        ("select * from t /* c */", None),
        ("select *, a from t", None),
        ("select * from a.b.c.d", None),
    ],
)
def test_plain_table_read_parser(sql: str, expected: Optional[PlainTableRead]) -> None:
    assert parse_plain_table_read(sql) == expected


def test_native_query_text_keeps_literals_and_marks_m_parameters() -> None:
    assert native_sql_text(DEVICE) == (True, 'SELECT * FROM "SEMANTIC_LAYER"."DEVICE_INVENTORY"')
    uses, sql = native_sql_text(INVENTORY)
    assert uses and parse_plain_table_read(sql or "") == PlainTableRead(None, "ent_fdp_all_gold", "t_period_dim")
    assert native_sql_text('Sql.Database("s", "IP", [Query="SELECT *#(lf)FROM [S].[T]"])') == (True, "SELECT *\nFROM [S].[T]")


def test_plain_native_reads_are_not_flagged_and_carry_their_location() -> None:
    assert m_transform_steps(DEVICE) == [] and m_transform_steps(INVENTORY) == []
    assert parse_m_source_location(DEVICE) == PhysicalLocation("ANALYTICS_DB", "SEMANTIC_LAYER", "DEVICE_INVENTORY", "snowflake")
    assert parse_m_source_location(INVENTORY) == PhysicalLocation(None, "ent_fdp_all_gold", "t_period_dim", "databricks")
    shifted = 'Sql.Database(".", "IP", [Query="SELECT [ProductID], dateadd(month, 6, [DATE]) [Date] FROM [S].[F]"])'
    assert m_transform_steps(shifted) == ["native SQL query"] and parse_m_source_location(shifted) is None


def test_promote_headers_is_header_handling_not_a_transform() -> None:
    csv = 'let S = Csv.Document(File.Contents("x.csv")), P = Table.PromoteHeaders(S, [PromoteAllScalars=true]) in P'
    assert m_transform_steps(csv) == []


def test_native_aliases_map_display_columns_to_physical_columns() -> None:
    from semabridge.endpoints.bi.powerbi_fabric.m_source import physical_column_names

    expr = 'Value.NativeQuery(D, "select CAL_DAY as `Calendar Date`, QTY from "&Database&".s.t", null)'
    cols = [{"name": "Calendar Date", "sourceColumn": "Calendar Date"}, {"name": "Qty", "sourceColumn": "QTY"}]
    assert physical_column_names(cols, [expr]) == {"Calendar Date": "CAL_DAY", "Qty": "QTY"}
