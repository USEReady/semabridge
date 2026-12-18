"""Dry-Run checks on PostgreSQL: the Postgres SQL spelling gives DAX results, and the scratch
database keeps nothing, recovers after a failing query, and reports a missing or unreachable server."""

from __future__ import annotations

from typing import Any, List, Optional

import pytest

from semabridge.sir import SIRDataType
from semabridge.sql_ast import SIRRenderError, SqlDialect
from semabridge.sql_ast.dialect import render_date_binary_op, render_scalar_func_sql
from semabridge.verifier import VerifierUnavailableError
from semabridge.verifier.scratch_db import ScratchDb, VerifierSqlError, open_scratch_db, verifier_database_url

PG = SqlDialect.POSTGRES
D = SIRDataType.DATE


def _value(db: ScratchDb, sql: str) -> Any:
    row = db.fetchone(f"SELECT {sql}")
    assert row is not None
    return row[0]


def _date(text: str) -> str:
    return f"DATE '{text}'"


def _fn(name: str, args: List[str], types: Optional[List[Optional[SIRDataType]]] = None) -> str:
    return render_scalar_func_sql(name, args, PG, types or [])


# ------------------------------------------------------------------ spelling gives DAX results


@pytest.mark.parametrize(
    ("unit", "start", "end", "expected"),
    [
        ("day", "2024-01-31", "2024-02-01", 1),
        ("day", "2024-03-01", "2024-02-28", -2),  # leap year, negative span
        ("week", "2024-01-07", "2024-01-08", 1),  # Sunday -> Monday crosses a week boundary
        ("week", "2024-01-08", "2024-01-14", 0),
        ("month", "2024-01-31", "2024-02-01", 1),  # boundaries crossed, not whole months
        ("month", "2023-11-15", "2024-02-15", 3),
        ("quarter", "2024-03-31", "2024-04-01", 1),
        ("quarter", "2023-12-31", "2024-12-31", 4),
        ("year", "2023-12-31", "2024-01-01", 1),
        ("year", "2024-06-01", "2024-12-31", 0),
        ("hour", "2024-01-01", "2024-01-02", 24),
        ("minute", "2024-01-01", "2024-01-02", 1440),
        ("second", "2024-01-01", "2024-01-01", 0),
    ],
)
def test_date_diff_counts_boundaries_like_dax(scratch_db: ScratchDb, unit: str, start: str, end: str, expected: int) -> None:
    sql = _fn("date_diff", [f"'{unit}'", _date(start), _date(end)], [None, D, D])
    assert _value(scratch_db, sql) == expected


def test_unknown_date_unit_is_refused() -> None:
    with pytest.raises(SIRRenderError, match="(?i)fortnight"):
        _fn("date_diff", ["'fortnight'", _date("2024-01-01"), _date("2024-01-02")], [None, D, D])


@pytest.mark.parametrize(("part", "expected"), [("year", 2024), ("quarter", 3), ("month", 8), ("day", 9)])
def test_date_parts_are_integers(scratch_db: ScratchDb, part: str, expected: int) -> None:
    sql = _fn(part, [_date("2024-08-09")], [D])
    got = _value(scratch_db, sql)
    assert got == expected and isinstance(got, int)


@pytest.mark.parametrize(
    ("unit", "amount", "expected"),
    [("day", "-1", "2024-02-28"), ("week", "1", "2024-03-07"), ("month", "1", "2024-03-29"),
     ("quarter", "1", "2024-05-29"), ("year", "1", "2025-02-28")],
)
def test_date_add_shifts_by_the_unit(scratch_db: ScratchDb, unit: str, amount: str, expected: str) -> None:
    sql = _fn("date_add", [f"'{unit}'", amount, _date("2024-02-29")], [None, None, D])
    assert str(_value(scratch_db, f"CAST({sql} AS DATE)")) == expected


def test_date_arithmetic_minus_and_plus_days(scratch_db: ScratchDb) -> None:
    diff = render_date_binary_op("-", _date("2024-03-01"), _date("2024-02-01"), D, D, PG)
    shifted = render_date_binary_op("+", _date("2024-02-28"), "2", D, None, PG)
    assert diff is not None and shifted is not None
    assert _value(scratch_db, diff) == 29
    assert str(_value(scratch_db, f"CAST({shifted} AS DATE)")) == "2024-03-01"


def test_round_and_ceiling_to_significance(scratch_db: ScratchDb) -> None:
    # DAX ROUND rounds half away from zero; PostgreSQL ROUND on NUMERIC does too (DOUBLE would not even run).
    assert float(_value(scratch_db, _fn("round", ["CAST(2.345 AS DOUBLE PRECISION)", "2"]))) == pytest.approx(2.35)
    assert float(_value(scratch_db, _fn("round", ["-2.5", "0"]))) == pytest.approx(-3.0)
    assert float(_value(scratch_db, _fn("ceil", ["7", "5"]))) == pytest.approx(10.0)
    assert float(_value(scratch_db, _fn("floor", ["7", "5"]))) == pytest.approx(5.0)


def test_scalar_division_never_truncates(scratch_db: ScratchDb) -> None:
    from semabridge.sir import Literal, ScalarOp
    from semabridge.sir.types import ScalarBinaryOperator
    from semabridge.sql_ast import SqlAstRenderer

    def lit(v: int) -> Literal:
        return Literal(value=v, data_type=SIRDataType.INTEGER)

    r = SqlAstRenderer(PG)
    half = r.render_scalar(ScalarOp(op=ScalarBinaryOperator.DIV, left=lit(5), right=lit(2)))
    by_zero = r.render_scalar(ScalarOp(op=ScalarBinaryOperator.DIV, left=lit(5), right=lit(0)))
    assert _value(scratch_db, half) == pytest.approx(2.5)  # PostgreSQL integer / integer would give 2
    assert _value(scratch_db, by_zero) is None  # DAX "/" by zero has no value here; DIVIDE handles it


def test_other_targets_keep_their_spelling() -> None:
    from semabridge.sir import StatAgg, StatOp
    from semabridge.sir.scalar import ColumnRef
    from semabridge.sql_ast import SqlAstRenderer

    med = StatAgg(op=StatOp.MEDIAN, table_id="t", expr=ColumnRef(table_id="t", column_id="x"))
    assert SqlAstRenderer(SqlDialect.SNOWFLAKE).render_metric(med).startswith("MEDIAN(")
    assert "PERCENTILE_CONT(0.5) WITHIN GROUP" in SqlAstRenderer(SqlDialect.DATABRICKS).render_metric(med)
    assert "PERCENTILE_CONT(0.5) WITHIN GROUP" in SqlAstRenderer(PG).render_metric(med)
    assert render_scalar_func_sql("year", ["d"], SqlDialect.DATABRICKS, [D]) == "YEAR(d)"
    assert render_scalar_func_sql("round", ["x", "2"], SqlDialect.SNOWFLAKE) == "ROUND(x, 2)"
    assert render_date_binary_op("-", "a", "b", D, D, SqlDialect.SNOWFLAKE) == "DATEDIFF('day', b, a)"


# ------------------------------------------------------------------ scratch database behaviour


def test_failing_query_does_not_break_the_next_check(scratch_db: ScratchDb) -> None:
    scratch_db.execute("CREATE TEMPORARY TABLE recover_check (x INTEGER)")
    scratch_db.insert_rows("recover_check", [(1,), (2,)])
    with pytest.raises(VerifierSqlError):
        scratch_db.fetchall("SELECT no_such_column FROM recover_check")
    assert scratch_db.fetchone("SELECT SUM(x) FROM recover_check") == (3,)


def test_nothing_is_kept_after_a_check() -> None:
    with open_scratch_db() as db:
        db.execute("CREATE TEMPORARY TABLE kept_check (x INTEGER)")
        db.execute("CREATE TABLE plain_check (x INTEGER)")  # unqualified CREATE also lands in pg_temp
        assert db.fetchone("SELECT to_regclass('pg_temp.plain_check') IS NOT NULL") == (True,)
    with open_scratch_db() as db:
        assert db.fetchone("SELECT to_regclass('pg_temp.kept_check'), to_regclass('public.plain_check')") == (None, None)


def test_missing_url_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SEMABRIDGE_VERIFIER_DATABASE_URL", raising=False)
    monkeypatch.setenv("SEMABRIDGE_DISABLE_DOTENV", "1")
    with pytest.raises(VerifierUnavailableError, match="SEMABRIDGE_VERIFIER_DATABASE_URL"):
        verifier_database_url()


def test_non_postgres_url_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_VERIFIER_DATABASE_URL", "sqlite:///x.db")
    with pytest.raises(VerifierUnavailableError, match="postgresql://"):
        verifier_database_url()


def test_sqlalchemy_style_url_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEMABRIDGE_VERIFIER_DATABASE_URL", "postgresql+psycopg2://u:p%40w@h:5432/db")
    assert verifier_database_url() == "postgresql://u:p%40w@h:5432/db"


def test_unreachable_server_is_a_clear_error() -> None:
    with pytest.raises(VerifierUnavailableError, match="cannot reach PostgreSQL"):
        with open_scratch_db("postgresql://nobody:nothing@127.0.0.1:1/none"):
            pass
