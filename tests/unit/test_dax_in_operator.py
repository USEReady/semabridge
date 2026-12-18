"""DAX ``x IN {v1, ..}``: parsing, faithful lowering (BLANK, case, NOT) and SQL checked against PostgreSQL.

Data comes from the numeric-oracle star schema. Per Product[color] group:
Red = sales 1, 2, 6 (customers "a", "b", BLANK; qty 1, 2, 1); Blue = sales 3, 4 (customers BLANK, "a";
qty 3, 4); Green = sale 5 (customer "c", qty 5).
"""

from __future__ import annotations

import pytest

from semabridge.formula.compiler import DaxToSirCompiler
from semabridge.formula.parser import DaxBinOp, DaxSyntaxError, DaxTableCtor, DaxUnOp, parse_dax_formula
from semabridge.sir import ScalarIn, UnresolvedExpr
from semabridge.sql_ast import SqlAstRenderer, SqlDialect
from semabridge.verifier.scratch_db import ScratchDb
from test_w2_numeric_oracle import JOIN, PRODUCT, SALES, _assert_groups, _build_model, _by_color, conn  # noqa: F401


def _unresolved(formula: str) -> UnresolvedExpr:
    expr = _build_model({"Total": "SUM(Sales[amount])", "X": formula}).metric_map()["x"].expr
    assert isinstance(expr, UnresolvedExpr), f"expected a refusal, got {expr}"
    return expr


# ------------------------------------------------------------------ parser


def test_parser_builds_in_over_a_table_constructor() -> None:
    ast = parse_dax_formula('Sales[customer] IN {"a", "b"}')
    assert isinstance(ast, DaxBinOp) and ast.op == "IN"
    assert isinstance(ast.right, DaxTableCtor) and len(ast.right.values) == 2


@pytest.mark.parametrize("formula", ["NOT [a] IN {1, 2}", "NOT [a] = 1"])
def test_not_negates_the_whole_comparison_like_dax(formula: str) -> None:
    ast = parse_dax_formula(formula)
    assert isinstance(ast, DaxUnOp) and ast.op == "NOT" and isinstance(ast.operand, DaxBinOp)


def test_not_still_binds_tighter_than_and() -> None:
    ast = parse_dax_formula("NOT [a] && [b]")
    assert isinstance(ast, DaxBinOp) and ast.op == "AND" and isinstance(ast.left, DaxUnOp)


@pytest.mark.parametrize("formula", ["[a] IN {(1, 2)}", "[a] IN {1, 2", "[a] IN 1, 2}"])
def test_malformed_or_multi_column_constructors_are_syntax_errors(formula: str) -> None:
    with pytest.raises(DaxSyntaxError):
        parse_dax_formula(formula)


# ------------------------------------------------------------------ results match DAX (PostgreSQL)

CASES = {
    # Text is compared case-insensitively: "A" matches "a". Sale 4 matches but its amount is BLANK.
    "Text In": ('SUMX(Sales, IF(Sales[customer] IN {"A", "c"}, Sales[amount], 0))', {"Red": 10.0, "Blue": 0.0, "Green": 0.0}),
    # A BLANK customer is not IN {"a"}, so NOT(..) is TRUE and its qty counts (SQL NOT NULL would drop it).
    "Not In": ('SUMX(Sales, IF(NOT Sales[customer] IN {"a"}, Sales[qty], 0))', {"Red": 3, "Blue": 3, "Green": 5}),
    "Numeric In": ("SUMX(Sales, IF(Sales[qty] IN {1, 5}, 1, 0))", {"Red": 2, "Blue": 0, "Green": 1}),
    # As a CALCULATE filter argument (boolean filter on a column that is not grouped).
    "Filter In": ("CALCULATE([Total], Sales[qty] IN {1, 2})", {"Red": 35.0, "Blue": None, "Green": None}),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_in_matches_hand_computed_dax_per_group(conn: ScratchDb, name: str) -> None:  # noqa: F811
    formula, expected = CASES[name]
    model = _build_model({"Total": "SUM(Sales[amount])", name: formula})
    metric = model.metric_map()[name.lower().replace(" ", "_")]
    assert metric.is_deployable, f"{name} should deploy, got {metric.expr}"
    _assert_groups(_by_color(conn, model, metric.metric_id), expected, name)


def test_calculated_column_with_in_runs_row_by_row(conn: ScratchDb) -> None:  # noqa: F811
    compiler = DaxToSirCompiler({"sales": SALES, "product": PRODUCT}, (JOIN,), {})
    expr = compiler.compile_scalar('IF(Sales[customer] IN {"a", "B"}, "AB", "Other")', "sales")
    sql = SqlAstRenderer(SqlDialect.POSTGRES).render_scalar(expr)
    rows = conn.fetchall(f'SELECT {sql} FROM "sales" ORDER BY sale_id')
    assert [r[0] for r in rows] == ["AB", "AB", "Other", "AB", "Other", "Other"]


@pytest.mark.parametrize("dialect", [SqlDialect.DATABRICKS, SqlDialect.SNOWFLAKE])
def test_both_targets_render_a_sql_in_list(dialect: SqlDialect) -> None:
    compiler = DaxToSirCompiler({"sales": SALES, "product": PRODUCT}, (JOIN,), {})
    expr = compiler.compile_scalar('Sales[customer] IN {"a", "b"}', "sales")
    assert isinstance(expr, ScalarIn)
    assert " IN ('A', 'B')" in SqlAstRenderer(dialect).render_scalar(expr)


# ------------------------------------------------------------------ refusals stay explicit


@pytest.mark.parametrize(
    ("formula", "reason"),
    [
        ('SUMX(Sales, IF(Sales[customer] IN {BLANK(), "a"}, 1, 0))', "BLANK"),
        ('SUMX(Sales, IF(Sales[qty] IN {"1", "2"}, 1, 0))', "different types"),
        ("SUMX(Sales, IF(Sales[qty] IN {}, 1, 0))", "at least one value"),
        ("SUMX(Sales, IF(Sales[qty] IN VALUES(Sales[qty]), 1, 0))", "table expression"),
        ("IF([Total] IN {10, 20}, 1, 0)", "measure values"),
    ],
)
def test_unsupported_in_shapes_fail_closed_with_a_reason(formula: str, reason: str) -> None:
    assert reason in _unresolved(formula).reason_detail
