"""DAX ``^``, scientific-notation numbers and ``]]`` in bracketed names.

DAX rules used (Microsoft DAX operator reference; SQLBI "Blank handling in DAX"):
* ``^`` binds tighter than the sign: ``-2^2`` is -4, ``(-2)^2`` is 4; equal precedence runs left to right.
* ``BLANK() ^ 1`` is BLANK (the base propagates, like SQL NULL); ``1 ^ BLANK()`` is 1 (a BLANK exponent is 0).

Numeric-oracle star schema per Product[color]: Total = 35 / 30 / 0, Rows = 3 / 2 / 1 (Red / Blue / Green);
qty values Red 1, 2, 1 / Blue 3, 4 / Green 5. "Big Only" and "Big Flag" are BLANK for Green.
"""

from __future__ import annotations

import pytest

from semabridge.formula.compiler import DaxToSirCompiler
from semabridge.formula.parser import DaxBinOp, DaxColRef, DaxLit, DaxSyntaxError, DaxUnOp, parse_dax_formula
from semabridge.sir import SIRColumn, SIRDataType, SIRTable, UnresolvedExpr
from semabridge.sql_ast import SqlAstRenderer, SqlDialect
from semabridge.verifier.scratch_db import ScratchDb
from test_w2_numeric_oracle import MEASURES, _assert_groups, _build_model, _by_color, conn  # noqa: F401

BASE = {name: MEASURES[name] for name in ("Total", "Rows", "Big Only", "Big Flag")}

# ------------------------------------------------------------------ parser


def test_power_binds_tighter_than_the_sign() -> None:
    neg = parse_dax_formula("-2^2")
    assert isinstance(neg, DaxUnOp) and isinstance(neg.operand, DaxBinOp) and neg.operand.op == "^"
    pos = parse_dax_formula("(-2)^2")
    assert isinstance(pos, DaxBinOp) and isinstance(pos.left, DaxUnOp)


def test_power_chains_left_to_right_and_allows_a_signed_exponent() -> None:
    chain = parse_dax_formula("2^3^2")
    assert isinstance(chain, DaxBinOp) and isinstance(chain.left, DaxBinOp) and chain.right == DaxLit(2)
    signed = parse_dax_formula("2^-1")
    assert isinstance(signed, DaxBinOp) and signed.right == DaxUnOp("-", DaxLit(1))


@pytest.mark.parametrize(("text", "value"), [("1E6", 1_000_000.0), ("2.5e-3", 0.0025), ("1E+3", 1000.0), ("42", 42)])
def test_scientific_notation_is_one_number(text: str, value: float) -> None:
    assert parse_dax_formula(text) == DaxLit(value)


@pytest.mark.parametrize("text", ["1E", "[a] * 1e"])
def test_a_dangling_exponent_marker_is_still_a_syntax_error(text: str) -> None:
    with pytest.raises(DaxSyntaxError):
        parse_dax_formula(text)


def test_double_right_bracket_is_a_literal_bracket_in_a_name() -> None:
    assert parse_dax_formula("'States'[Population 2019[2]]]") == DaxColRef("States", "Population 2019[2]")
    assert parse_dax_formula("[a]]] + 1") == DaxBinOp("+", DaxColRef(None, "a]"), DaxLit(1))


# ------------------------------------------------------------------ results match DAX (PostgreSQL)

CASES = {
    "Sq": ("[Total]^2", {"Red": 1225.0, "Blue": 900.0, "Green": 0.0}),
    # -x^2 is -(x^2), not (-x)^2.
    "Neg Sq": ("-[Rows]^2", {"Red": -9.0, "Blue": -4.0, "Green": -1.0}),
    # Left to right: (r^2)^3 = r^6 (right-to-left would be r^8 = 6561 for Red).
    "Chain": ("[Rows]^2^3", {"Red": 729.0, "Blue": 64.0, "Green": 1.0}),
    "Qty Sq": ("SUMX(Sales, Sales[qty]^2)", {"Red": 6, "Blue": 25, "Green": 25}),
    # BLANK exponent counts as 0: 2 ^ BLANK = 1.
    "Blank Exp": ("2^[Big Flag]", {"Red": 2.0, "Blue": 2.0, "Green": 1.0}),
    # BLANK base stays BLANK.
    "Blank Base": ("[Big Only]^2", {"Red": 1225.0, "Blue": 900.0, "Green": None}),
    "Sci Div": ("[Total] / 1E1", {"Red": 3.5, "Blue": 3.0, "Green": 0.0}),
    "Sci Mul": ("[Total] * 2.5e-1", {"Red": 8.75, "Blue": 7.5, "Green": 0.0}),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_power_and_literals_match_hand_computed_dax(conn: ScratchDb, name: str) -> None:  # noqa: F811
    formula, expected = CASES[name]
    model = _build_model({**BASE, name: formula})
    metric = model.metric_map()[name.lower().replace(" ", "_")]
    assert metric.is_deployable, f"{name} should deploy, got {metric.expr}"
    _assert_groups(_by_color(conn, model, metric.metric_id), expected, name)


@pytest.mark.parametrize("dialect", [SqlDialect.DATABRICKS, SqlDialect.SNOWFLAKE])
def test_both_targets_render_power_not_the_caret(dialect: SqlDialect) -> None:
    """``^`` is bitwise XOR in Databricks SQL, so it must never be emitted for DAX exponentiation."""
    model = _build_model({**BASE, "Sq": "[Total]^2", "Qty Sq": "SUMX(Sales, Sales[qty]^2)"})
    renderer = SqlAstRenderer(dialect, model=model)
    for mid in ("sq", "qty_sq"):
        sql = renderer.render_metric(model.metric_map()[mid].expr)
        assert "POWER(" in sql and "^" not in sql


def test_text_operand_of_power_fails_closed() -> None:
    expr = _build_model({**BASE, "X": "SUMX(Sales, IF(Sales[customer]^2 > 1, 1, 0))"}).metric_map()["x"].expr
    assert isinstance(expr, UnresolvedExpr) and "text" in expr.reason_detail


def test_bracketed_name_with_a_bracket_resolves_to_its_column() -> None:
    states = SIRTable(
        table_id="states",
        source_name="States",
        columns=(SIRColumn(column_id="pop_2019_2", source_name="Population 2019[2]", data_type=SIRDataType.FLOAT),),
    )
    expr = DaxToSirCompiler({"states": states}, (), {}).compile_scalar("'States'[Population 2019[2]]] / 1E6", "states")
    sql = SqlAstRenderer(SqlDialect.DATABRICKS).render_scalar(expr)
    assert sql == "(`states`.`pop_2019_2` / NULLIF(1000000.0, 0))"
