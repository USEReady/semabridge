"""Indentation-based TMDL (Tabular Model Definition Language) parser -> generic object tree.

TMDL lines are ``keyword name [= expression]`` objects, ``property: value`` pairs,
``property = expression`` pairs and bare boolean flags (``isHidden``). Children are indented
one level deeper than their parent; multi-line expressions two levels deeper (or fenced in
triple back-ticks). ``///`` lines document the object that follows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

OBJECT_KEYWORDS = frozenset({
    "model", "database", "table", "column", "measure", "partition", "hierarchy", "level", "relationship",
    "role", "member", "tablePermission", "columnPermission", "calculationGroup", "calculationItem",
    "perspective", "perspectiveTable", "perspectiveColumn", "perspectiveMeasure", "perspectiveHierarchy",
    "culture", "expression", "annotation", "changedProperty", "extendedProperty", "ref", "variation",
    "formatStringDefinition", "dataSource", "queryGroup", "alternateOf", "refreshPolicy",
})
_PROPERTY = re.compile(r"^([A-Za-z_]\w*)\s*:\s*(.*)$")
_PROPERTY_EXPR = re.compile(r"^([A-Za-z_]\w*)\s*=\s*(.*)$")
_FENCE = "```"


class TmdlSyntaxError(ValueError):
    """Raised when a TMDL document cannot be parsed."""


@dataclass
class TmdlNode:
    keyword: str
    name: str = ""
    expression: Optional[str] = None
    props: Dict[str, str] = field(default_factory=dict)
    children: List["TmdlNode"] = field(default_factory=list)
    description: str = ""

    def objects(self, keyword: str) -> List["TmdlNode"]:
        return [c for c in self.children if c.keyword == keyword]


def _depth(line: str) -> int:
    depth, spaces = 0, 0
    for ch in line:
        if ch == "\t":
            depth += 1
        elif ch == " ":
            spaces += 1
        else:
            break
    return depth + spaces // 4


def split_name(text: str) -> Tuple[str, str]:
    """Split ``'Quoted ''Name''' = rest`` / ``Bare = rest`` into (name, rest-after-name)."""
    text = text.strip()
    if text.startswith("'"):
        buf: List[str] = []
        i = 1
        while i < len(text):
            if text[i] == "'" and text[i + 1 : i + 2] == "'":
                buf.append("'")
                i += 2
            elif text[i] == "'":
                return "".join(buf), text[i + 1 :].strip()
            else:
                buf.append(text[i])
                i += 1
        raise TmdlSyntaxError(f"Unterminated quoted name: {text[:60]!r}")
    match = re.match(r"([^=]*?)\s*(=.*)?$", text)
    return (match.group(1).strip(), (match.group(2) or "").strip()) if match else (text, "")


def split_dotted_ref(ref: str) -> Tuple[str, str]:
    """``'Sales Table'.'Cust Key'`` / ``Sales.CustKey`` -> (table, column)."""
    table, rest = split_name(ref)
    if not rest.startswith("."):
        if "." not in table:
            raise TmdlSyntaxError(f"Expected Table.Column reference, got {ref!r}")
        table, rest = table.split(".", 1)
        return table.strip(), split_name(rest)[0]
    return table, split_name(rest[1:])[0]


class _Reader:
    def __init__(self, text: str) -> None:
        self.lines = text.replace("\r\n", "\n").split("\n")
        self.pos = 0

    def _collect_expression(self, first: str, owner_depth: int) -> str:
        """The expression after ``=``: same-line text, fenced block, or lines indented 2+ levels deeper."""
        if first.strip() == _FENCE:
            out: List[str] = []
            while self.pos < len(self.lines) and self.lines[self.pos].strip() != _FENCE:
                out.append(self.lines[self.pos].strip())
                self.pos += 1
            if self.pos >= len(self.lines):
                raise TmdlSyntaxError("Unterminated ``` expression block.")
            self.pos += 1
            return "\n".join(out).strip()
        out = [first.strip()] if first.strip() else []
        while self.pos < len(self.lines):
            line = self.lines[self.pos]
            if line.strip() and _depth(line) < owner_depth + 2:
                break
            out.append(line.strip())
            self.pos += 1
        return "\n".join(out).strip()

    def parse(self) -> TmdlNode:
        root = TmdlNode(keyword="")
        stack: List[Tuple[int, TmdlNode]] = [(-1, root)]
        doc: List[str] = []
        while self.pos < len(self.lines):
            raw = self.lines[self.pos]
            self.pos += 1
            line = raw.strip()
            if not line:
                continue
            depth = _depth(raw)
            if line.startswith("///"):
                doc.append(line[3:].strip())
                continue
            if line.startswith("//"):
                continue
            while stack[-1][0] >= depth:
                stack.pop()
            parent = stack[-1][1]
            keyword, _, rest = line.partition(" ")
            if keyword in OBJECT_KEYWORDS and (rest.strip() or keyword == "calculationGroup"):
                name, tail = split_name(rest)
                expr = self._collect_expression(tail[1:], depth) if tail.startswith("=") else None
                node = TmdlNode(keyword=keyword, name=name, expression=expr, description="\n".join(doc))
                doc = []
                parent.children.append(node)
                stack.append((depth, node))
                continue
            doc = []
            prop = _PROPERTY.match(line)
            prop_expr = _PROPERTY_EXPR.match(line)
            if prop_expr:
                parent.props[prop_expr.group(1)] = self._collect_expression(prop_expr.group(2), depth)
            elif prop:
                parent.props[prop.group(1)] = prop.group(2).strip()
            elif re.fullmatch(r"[A-Za-z_]\w*", line):
                parent.props[line] = "true"
            else:
                raise TmdlSyntaxError(f"Unrecognised TMDL line {self.pos}: {line[:80]!r}")
        return root


def parse_tmdl(text: str) -> TmdlNode:
    """Parse one TMDL document into a root node whose children are its top-level objects."""
    return _Reader(text).parse()
