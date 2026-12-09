"""Tiny SQL expression parser for warehouse semantic-layer expressions (metric / dimension ``expr``).

Covers the subset needed to read Snowflake semantic-view YAML and Databricks metric-view YAML back:
identifiers (bare, ``"quoted"``, ```backtick```, dotted paths), numeric / string / NULL / boolean
literals, ``+ - * / ||``, comparisons, ``AND / OR / NOT``, ``IS [NOT] NULL``, ``[NOT] IN (..)``,
``CASE WHEN .. THEN .. [ELSE ..] END``, ``CAST(x AS type)``, ``COUNT(*)``, ``COUNT(DISTINCT x)`` and
generic function calls. Anything else raises ``SqlParseError``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple, Union


class SqlParseError(ValueError):
    """The expression is outside the supported SQL subset."""


@dataclass(frozen=True)
class SqlIdent:
    parts: Tuple[str, ...]  # dotted path, unquoted


@dataclass(frozen=True)
class SqlLit:
    value: Optional[Union[str, int, float, bool]]


@dataclass(frozen=True)
class SqlStar:
    pass


@dataclass(frozen=True)
class SqlCall:
    name: str  # upper-case
    args: Tuple["SqlNode", ...]
    distinct: bool = False


@dataclass(frozen=True)
class SqlCast:
    expr: "SqlNode"
    type_name: str  # upper-case, e.g. DOUBLE, NUMBER(38, 0)


@dataclass(frozen=True)
class SqlBin:
    op: str  # + - * / || = != < <= > >= AND OR
    left: "SqlNode"
    right: "SqlNode"


@dataclass(frozen=True)
class SqlUnary:
    op: str  # - or NOT
    operand: "SqlNode"


@dataclass(frozen=True)
class SqlIsNull:
    expr: "SqlNode"
    negated: bool


@dataclass(frozen=True)
class SqlIn:
    expr: "SqlNode"
    values: Tuple["SqlNode", ...]
    negated: bool


@dataclass(frozen=True)
class SqlCase:
    branches: Tuple[Tuple["SqlNode", "SqlNode"], ...]
    else_expr: Optional["SqlNode"]


SqlNode = Union[SqlIdent, SqlLit, SqlStar, SqlCall, SqlCast, SqlBin, SqlUnary, SqlIsNull, SqlIn, SqlCase]

_TOKEN = re.compile(
    r"\s*(?:(?P<num>\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)|(?P<str>'(?:[^']|'')*')|(?P<dq>\"(?:[^\"]|\"\")*\")"
    r"|(?P<bq>`(?:[^`]|``)*`)|(?P<word>[A-Za-z_][A-Za-z0-9_$]*)|(?P<op><>|!=|<=|>=|\|\||[-+*/=<>(),.]))"
)
_KEYWORDS = frozenset({"AND", "OR", "NOT", "IS", "NULL", "IN", "CASE", "WHEN", "THEN", "ELSE", "END", "AS", "DISTINCT", "TRUE", "FALSE"})
_CMP = {"=": "=", "<>": "!=", "!=": "!=", "<": "<", "<=": "<=", ">": ">", ">=": ">="}

Token = Tuple[str, str]  # (kind, text): kind in num/str/ident/kw/op


def _tokenize(text: str) -> List[Token]:
    tokens: List[Token] = []
    pos = 0
    text = text.rstrip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if m is None or m.end() == pos:
            raise SqlParseError(f"Unexpected character {text[pos:pos + 10]!r} in SQL expression.")
        pos = m.end()
        kind = m.lastgroup or ""
        raw = m.group(kind)
        if kind == "str":
            tokens.append(("str", raw[1:-1].replace("''", "'")))
        elif kind == "dq":
            tokens.append(("ident", raw[1:-1].replace('""', '"')))
        elif kind == "bq":
            tokens.append(("ident", raw[1:-1].replace("``", "`")))
        elif kind == "word":
            tokens.append(("kw", raw.upper()) if raw.upper() in _KEYWORDS else ("ident", raw))
        else:
            tokens.append((kind, raw))
    return tokens


class _Parser:
    def __init__(self, tokens: List[Token]) -> None:
        self.toks = tokens
        self.i = 0

    def peek(self, offset: int = 0) -> Token:
        j = self.i + offset
        return self.toks[j] if j < len(self.toks) else ("eof", "")

    def take(self) -> Token:
        tok = self.peek()
        self.i += 1
        return tok

    def accept(self, kind: str, text: Optional[str] = None) -> bool:
        k, t = self.peek()
        if k == kind and (text is None or t == text):
            self.i += 1
            return True
        return False

    def expect(self, kind: str, text: Optional[str] = None) -> str:
        k, t = self.take()
        if k != kind or (text is not None and t != text):
            raise SqlParseError(f"Expected {text or kind}, found {t or 'end of expression'!r}.")
        return t

    def parse(self) -> SqlNode:
        node = self.or_expr()
        if self.peek()[0] != "eof":
            raise SqlParseError(f"Unexpected trailing token {self.peek()[1]!r}.")
        return node

    def or_expr(self) -> SqlNode:
        node = self.and_expr()
        while self.accept("kw", "OR"):
            node = SqlBin("OR", node, self.and_expr())
        return node

    def and_expr(self) -> SqlNode:
        node = self.not_expr()
        while self.accept("kw", "AND"):
            node = SqlBin("AND", node, self.not_expr())
        return node

    def not_expr(self) -> SqlNode:
        if self.accept("kw", "NOT"):
            return SqlUnary("NOT", self.not_expr())
        return self.comparison()

    def comparison(self) -> SqlNode:
        node = self.additive()
        k, t = self.peek()
        if k == "op" and t in _CMP:
            self.take()
            return SqlBin(_CMP[t], node, self.additive())
        if self.accept("kw", "IS"):
            negated = self.accept("kw", "NOT")
            self.expect("kw", "NULL")
            return SqlIsNull(node, negated)
        negated = self.peek() == ("kw", "NOT") and self.peek(1) == ("kw", "IN")
        if negated:
            self.take()
        if self.accept("kw", "IN"):
            self.expect("op", "(")
            values = [self.or_expr()]
            while self.accept("op", ","):
                values.append(self.or_expr())
            self.expect("op", ")")
            return SqlIn(node, tuple(values), negated)
        return node

    def additive(self) -> SqlNode:
        node = self.term()
        while self.peek()[0] == "op" and self.peek()[1] in {"+", "-", "||"}:
            node = SqlBin(self.take()[1], node, self.term())
        return node

    def term(self) -> SqlNode:
        node = self.unary()
        while self.peek()[0] == "op" and self.peek()[1] in {"*", "/"}:
            node = SqlBin(self.take()[1], node, self.unary())
        return node

    def unary(self) -> SqlNode:
        if self.accept("op", "-"):
            operand = self.unary()
            if isinstance(operand, SqlLit) and isinstance(operand.value, (int, float)) and not isinstance(operand.value, bool):
                return SqlLit(-operand.value)
            return SqlUnary("-", operand)
        if self.accept("op", "+"):
            return self.unary()
        return self.primary()

    def primary(self) -> SqlNode:
        k, t = self.take()
        if k == "num":
            return SqlLit(float(t) if any(c in t for c in ".eE") else int(t))
        if k == "str":
            return SqlLit(t)
        if k == "op" and t == "(":
            node = self.or_expr()
            self.expect("op", ")")
            return node
        if k == "op" and t == "*":
            return SqlStar()
        if k == "kw" and t in {"NULL", "TRUE", "FALSE"}:
            return SqlLit(None if t == "NULL" else t == "TRUE")
        if k == "kw" and t == "CASE":
            return self.case()
        if k == "ident":
            if self.peek() == ("op", "("):
                return self.call(t)
            parts = [t]
            while self.accept("op", "."):
                parts.append(self.expect("ident"))
            return SqlIdent(tuple(parts))
        raise SqlParseError(f"Unexpected token {t or 'end of expression'!r}.")

    def call(self, name: str) -> SqlNode:
        self.expect("op", "(")
        upper = name.upper()
        if upper in {"CAST", "TRY_CAST"}:
            expr = self.or_expr()
            self.expect("kw", "AS")
            type_name = self._type_name()
            self.expect("op", ")")
            return SqlCast(expr, type_name)
        distinct = self.accept("kw", "DISTINCT")
        args: List[SqlNode] = []
        if not self.accept("op", ")"):
            args.append(self.or_expr())
            while self.accept("op", ","):
                args.append(self.or_expr())
            self.expect("op", ")")
        return SqlCall(upper, tuple(args), distinct)

    def _type_name(self) -> str:
        words = [self.expect("ident").upper()]
        if self.accept("op", "("):
            sizes = [self.expect("num")]
            while self.accept("op", ","):
                sizes.append(self.expect("num"))
            self.expect("op", ")")
            words.append(f"({', '.join(sizes)})")
        return "".join(words)

    def case(self) -> SqlNode:
        branches: List[Tuple[SqlNode, SqlNode]] = []
        while self.accept("kw", "WHEN"):
            cond = self.or_expr()
            self.expect("kw", "THEN")
            branches.append((cond, self.or_expr()))
        if not branches:
            raise SqlParseError("CASE without WHEN (simple CASE <expr> WHEN is not supported).")
        else_expr = self.or_expr() if self.accept("kw", "ELSE") else None
        self.expect("kw", "END")
        return SqlCase(tuple(branches), else_expr)


def parse_sql_expression(text: str) -> SqlNode:
    """Parse one SQL scalar / aggregate expression into the small ``SqlNode`` AST."""
    return _Parser(_tokenize(text or "")).parse()
