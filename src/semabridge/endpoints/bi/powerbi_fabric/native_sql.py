"""Power Query native SQL (``Value.NativeQuery`` / ``[Query="..."]``) recognised as a plain table read.

Only ``SELECT * | <col> [[AS] <alias>], ... FROM <qualified table> [;]`` is accepted: every column a plain
(optionally qualified) identifier, no WHERE / JOIN / DISTINCT / GROUP / TOP / LIMIT / UNION, no function
calls, literals, operators or comments. Such a query is row- and value-preserving: it is the table itself
(aliases only rename columns). Anything else returns None and stays a flagged transform.

Identifiers may be bare, ``"quoted"``, ``[bracketed]`` or ```backticked```. Parts spliced in from M
parameters (``"... from "&Database&".sch.tbl"``) are kept as ``None`` (resolved from target config).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

PARAM = "\x00param\x00"  # placeholder for an M parameter spliced into the SQL text

_M_ESCAPES = {"#(lf)": "\n", "#(cr)": "\r", "#(tab)": "\t", "#(cr,lf)": "\r\n"}
_M_STRING = re.compile(r'"((?:[^"]|"")*)"')
_TOKEN = re.compile(
    r'\s+|(?P<q>"(?:[^"]|"")*")|(?P<b>\[[^\]]*\])|(?P<t>`(?:[^`]|``)*`)|(?P<w>[A-Za-z_][A-Za-z0-9_$#@]*)'
    r"|(?P<p>\x00param\x00)|(?P<s>[.,*;])|(?P<x>.)",
    re.DOTALL,
)
_KEYWORDS = frozenset({"select", "from", "as"})
# Bare words that make a query more than a plain read (or are ambiguous); quoted they are identifiers.
_RESERVED = frozenset(
    {
        "all", "and", "by", "case", "cross", "distinct", "except", "fetch", "full", "group", "having", "in",
        "inner", "intersect", "into", "is", "join", "lateral", "left", "like", "limit", "minus", "natural", "not",
        "null", "offset", "on", "or", "order", "outer", "over", "pivot", "qualify", "right", "sample",
        "tablesample", "top", "union", "unpivot", "using", "values", "when", "where", "window", "with",
    }
)


@dataclass(frozen=True)
class PlainTableRead:
    """A native query that reads one table unchanged; ``None`` parts come from M parameters."""

    database: Optional[str]
    schema: Optional[str]
    table: str
    column_aliases: Dict[str, str] = field(default_factory=dict)  # output alias -> physical column


def m_string_value(expr: str) -> Optional[str]:
    """Evaluate an M text expression of literals and ``&``-joined parameter names (others: None)."""
    parts: List[str] = []
    pos, text = 0, expr.strip()
    while pos < len(text):
        lit = _M_STRING.match(text, pos)
        if lit:
            value = lit.group(1).replace('""', '"')
            for esc, char in _M_ESCAPES.items():
                value = value.replace(esc, char)
            parts.append(value)
            pos = lit.end()
        else:
            ident = re.match(r"\s*(#\"(?:[^\"]|\"\")*\"|[A-Za-z_][\w.]*)\s*", text[pos:])
            if not ident or not ident.group(1):
                return None
            parts.append(PARAM)
            pos += ident.end()
        amp = re.match(r"\s*&\s*", text[pos:])
        if amp:
            pos += amp.end()
        elif pos < len(text):
            return None
    return "".join(parts) if parts else None


def _tokens(sql: str) -> Optional[List[Tuple[str, str]]]:
    out: List[Tuple[str, str]] = []
    for m in _TOKEN.finditer(sql):
        kind = m.lastgroup
        if kind is None:
            continue
        if kind == "x":
            return None  # operators, literals, parentheses, comments: not a plain read
        raw = m.group(kind)
        if kind == "q":
            out.append(("id", raw[1:-1].replace('""', '"')))
        elif kind == "b":
            out.append(("id", raw[1:-1]))
        elif kind == "t":
            out.append(("id", raw[1:-1].replace("``", "`")))
        elif kind == "w":
            if raw.lower() in _RESERVED:
                return None
            out.append(("kw", raw.lower()) if raw.lower() in _KEYWORDS else ("id", raw))
        elif kind == "p":
            out.append(("param", ""))
        else:
            out.append(("sym", raw))
    return out


class _Parser:
    def __init__(self, tokens: List[Tuple[str, str]]) -> None:
        self.toks, self.i = tokens, 0

    def peek(self) -> Tuple[str, str]:
        return self.toks[self.i] if self.i < len(self.toks) else ("eof", "")

    def take(self, kind: str, value: Optional[str] = None) -> Optional[str]:
        tok = self.peek()
        if tok[0] == kind and (value is None or tok[1] == value):
            self.i += 1
            return tok[1]
        return None

    def name(self, allow_star: bool = False) -> Optional[List[Optional[str]]]:
        """Dotted name; a ``param`` part becomes None; ``*`` only as the last part when allowed."""
        parts: List[Optional[str]] = []
        while True:
            if self.take("param") is not None:
                parts.append(None)
            elif (ident := self.take("id")) is not None:
                parts.append(ident)
            elif allow_star and self.take("sym", "*") is not None:
                return [*parts, "*"]
            else:
                return None
            if self.take("sym", ".") is None:
                return parts


def parse_plain_table_read(sql: str) -> Optional[PlainTableRead]:
    tokens = _tokens(sql)
    if tokens is None:
        return None
    p = _Parser(tokens)
    if p.take("kw", "select") is None:
        return None
    columns: List[Tuple[List[Optional[str]], Optional[str]]] = []
    while True:
        col = p.name(allow_star=True)
        if col is None or (None in col):
            return None
        alias = None
        if col[-1] != "*" and (p.take("kw", "as") is not None or p.peek()[0] == "id"):
            alias = p.take("id")
            if alias is None:
                return None
        columns.append((col, alias))
        if p.take("sym", ",") is None:
            break
    if p.take("kw", "from") is None:
        return None
    table = p.name()
    p.take("sym", ";")
    if table is None or p.peek()[0] != "eof" or not 1 <= len(table) <= 3 or table[-1] is None:
        return None
    if any(c[-1] == "*" for c, _ in columns) and len(columns) > 1:
        return None
    aliases = {alias: str(col[-1]) for col, alias in columns if alias and col[-1] != "*"}
    padded: List[Optional[str]] = [None] * (3 - len(table)) + table
    return PlainTableRead(database=padded[0], schema=padded[1], table=str(padded[2]), column_aliases=aliases)


def _split_args(text: str, start: int) -> Optional[List[str]]:
    """Top-level comma-separated arguments of the call whose ``(`` is at ``start``."""
    args, depth, buf, i = [], 0, [], start + 1
    while i < len(text):
        ch = text[i]
        if ch == '"':
            end = _M_STRING.match(text, i)
            if end is None:
                return None
            buf.append(end.group(0))
            i = end.end()
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                args.append("".join(buf))
                return args
            depth -= 1
        elif ch == "," and depth == 0:
            args.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    return None


_NATIVE_CALL = re.compile(r"\bValue\.NativeQuery\s*\(")
_QUERY_OPTION = re.compile(r"\bQuery\s*=\s*")


def native_sql_text(expression: str) -> Tuple[bool, Optional[str]]:
    """(uses native SQL, its text when it is a literal/parameter M string expression)."""
    text = expression or ""
    call = _NATIVE_CALL.search(text)
    if call is not None:
        args = _split_args(text, call.end() - 1)
        return True, m_string_value(args[1]) if args and len(args) >= 2 else None
    option = _QUERY_OPTION.search(text)
    if option is None:
        return False, None
    # The option value runs to the enclosing record's next top-level ``,`` or ``]``.
    args = _split_args("(" + text[option.end():], 0)
    return True, m_string_value(args[0]) if args else None
