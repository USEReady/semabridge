"""Stage 0: what each measure counts, read from its DAX tree.

For every aggregate the planner records the table it counts over (its grain):
``SUM(T[c])`` -> T, ``COUNTROWS(T)`` -> T, ``SUMX(T, ...)`` -> T (values pulled
in with RELATED are one row each, many-to-one). Measure references are
followed, each referenced measure staying a separate component. Tables used
only in filters are condition tables.

Only known shapes are accepted (allow-list). Anything else gives an issue and
the measure is left out; nothing is guessed. A bounded cross-check then
compares the tree with the converted SQL: every table the SQL names must be in
the tree, and the SQL's COUNT(*)s must equal the tree's row counts.

No recursion ACROSS measures: each measure's own DAX is read once on its own (its
aggregates, conditions, flags and -- in order -- the measures it references);
references are then resolved with an explicit stack, in exactly the order a
depth-first read would follow them, so a chain of any length works and the
results are those of the depth-first read. "Built only from constants" comes from
the reference graph's strongly connected components (planner.scc, the same
analysis as the stage-1 loop check), decided once per measure, dependencies first.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

from semabridge.target_backends.databricks.planner import dax_view as dv
from semabridge.target_backends.databricks.planner import sqltext
from semabridge.target_backends.databricks.planner.graph import ModelGraph
from semabridge.target_backends.databricks.planner.model import Aggregate, MeasureSemantics
from semabridge.target_backends.databricks.planner.scc import is_loop, strongly_connected

COLUMN_AGGREGATES = {
    "SUM", "AVERAGE", "AVG", "MIN", "MAX", "COUNT", "COUNTA", "COUNTBLANK",
    "DISTINCTCOUNT", "DISTINCTCOUNTNOBLANK",
}
ITERATORS = {"SUMX", "AVERAGEX", "MINX", "MAXX", "COUNTX", "COUNTAX"}
SCALAR_FUNCTIONS = {
    "DIVIDE", "IF", "SWITCH", "BLANK", "ISBLANK", "ABS", "ROUND", "INT", "COALESCE",
    "TRUE", "FALSE", "NOT", "AND", "OR", "ROUNDUP", "ROUNDDOWN", "TRUNC", "SIGN",
    "MROUND", "CEILING", "FLOOR", "POWER", "SQRT", "EXP", "LN", "LOG", "LOG10", "MOD",
}
# Row-level functions (one value per row): allowed inside iterator and FILTER
# expressions, where they cannot change which rows are counted.
ROW_FUNCTIONS = {
    "VALUE", "LEFT", "RIGHT", "MID", "LEN", "UPPER", "LOWER", "TRIM", "CONCATENATE", "SUBSTITUTE",
    "YEAR", "MONTH", "DAY", "QUARTER", "WEEKDAY", "DATE", "CONTAINSSTRING", "STARTSWITH", "IN",
}
FILTER_REMOVAL = {"ALL", "ALLNOBLANKROW", "REMOVEFILTERS", "ALLEXCEPT", "ALLSELECTED"}
TIME_FILTERS = {
    "SAMEPERIODLASTYEAR", "DATEADD", "PARALLELPERIOD", "PREVIOUSYEAR", "PREVIOUSQUARTER",
    "PREVIOUSMONTH", "PREVIOUSDAY", "NEXTYEAR", "NEXTQUARTER", "NEXTMONTH", "NEXTDAY",
    "DATESYTD", "DATESQTD", "DATESMTD", "DATESINPERIOD", "DATESBETWEEN",
}
TIME_TOTALS = {"TOTALYTD", "TOTALQTD", "TOTALMTD"}

UNRECOGNISED = "unrecognised_pattern"
MISMATCH = "analysis_mismatch"
CYCLE = "dependency_cycle"


class _Issue(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class _Acc:
    """What one measure's own walk collects. ``ops`` keeps its aggregates and its
    measure references in walk order, so referenced measures' aggregates are merged
    in exactly the place the reference appears."""

    def __init__(self) -> None:
        self.ops: List[Tuple[str, Any]] = []      # ("agg", Aggregate) | ("ref", measure name)
        self.conditions: Set[str] = set()
        self.refs: List[str] = []
        self.calculate = False
        self.removal = False
        self.time = False

    def add(self, aggregate: Aggregate) -> None:
        self.ops.append(("agg", aggregate))


@dataclass
class _Own:
    """One measure's own reading (no other measure involved)."""

    name: str
    acc: _Acc = field(default_factory=_Acc)
    constant: Optional[str] = None
    issue: Optional[Tuple[str, str]] = None       # parse failure or an unrecognised shape


@dataclass
class _Frame:
    own: _Own
    next_op: int = 0


class SemanticsReader:
    def __init__(self, graph: ModelGraph) -> None:
        self.graph = graph
        self._cache: Dict[str, MeasureSemantics] = {}
        self._own: Dict[str, _Own] = {}
        self._const_only: Optional[Dict[str, bool]] = None

    # --- public --------------------------------------------------------------------------

    def read(self, name: str) -> MeasureSemantics:
        """The measure's semantics, its references merged. Iterative: references are
        resolved with an explicit stack in depth-first order (the order a recursive
        read follows them), so results do not depend on how long a chain is."""
        if name in self._cache:
            return self._cache[name]
        frames: List[_Frame] = [_Frame(self._own_reading(name))]
        while frames:
            frame = frames[-1]
            ops = frame.own.acc.ops
            pushed = False
            while frame.next_op < len(ops):
                kind, value = ops[frame.next_op]
                if kind == "ref" and value not in self._cache and not _on(frames, value):
                    frames.append(_Frame(self._own_reading(value)))     # read it first, then resume here
                    pushed = True
                    break
                frame.next_op += 1
            if pushed:
                continue
            self._cache[frame.own.name] = self._finish(frame.own, frames)
            frames.pop()
        return self._cache[name]

    # --- one measure on its own ------------------------------------------------------------

    def _own_reading(self, name: str) -> _Own:
        if name in self._own:
            return self._own[name]
        metric = self.graph.measures[name]
        own = _Own(name=name)
        tree = dv.parse(getattr(metric, "expression", "") or "")
        if tree is None:
            own.issue = (UNRECOGNISED, "the DAX could not be parsed")
        else:
            home = self.graph.table(getattr(metric, "dataset", ""))
            try:
                root = tree
                while isinstance(root, dv.VarNode):
                    root = root.body
                own.constant = _numeric_literal(root)
                if own.constant is None:
                    self._scalar(tree, own.acc, home, set())
            except _Issue as exc:
                own.issue = (exc.code, exc.detail)
                own.constant = None
        self._own[name] = own
        return own

    def _resolved(self, ref: str, frames: List[_Frame]) -> MeasureSemantics:
        """A referenced measure's semantics while ``frames`` are being read: cached, or --
        when it is still being read further down the stack -- a reference loop."""
        if ref in self._cache:
            return self._cache[ref]
        names = [f.own.name for f in frames]
        loop = " -> ".join(names[names.index(ref):] + [ref])
        return MeasureSemantics(name=ref, issue=(CYCLE, loop))

    def _finish(self, own: _Own, frames: List[_Frame]) -> MeasureSemantics:
        """Merge the references (all read by now) into the measure's own reading."""
        acc = own.acc
        if own.issue is not None:
            return MeasureSemantics(name=own.name, measure_refs=tuple(acc.refs), issue=own.issue)
        aggregates: List[Aggregate] = []
        conditions: Set[str] = set(acc.conditions)
        calculate, removal, time_ = acc.calculate, acc.removal, acc.time
        for kind, value in acc.ops:
            if kind == "agg":
                aggregates.append(value)
                continue
            sub = self._resolved(value, frames)
            if sub.issue is not None:
                continue  # Stage 1 leaves the parent out with the dependency as root cause
            for a in sub.aggregates:
                aggregates.append(Aggregate(a.function, a.grain, a.value_tables, a.condition_tables,
                                            a.row_count, a.via_measure or value))
            conditions |= set(sub.condition_tables)
            calculate |= sub.uses_calculate
            removal |= sub.filter_removal
            time_ |= sub.time_intelligence
        sem = MeasureSemantics(
            name=own.name,
            aggregates=aggregates,
            condition_tables=frozenset(conditions),
            measure_refs=tuple(dict.fromkeys(acc.refs)),
            uses_calculate=calculate,
            filter_removal=removal,
            time_intelligence=time_,
            constant=own.constant,
        )
        deps_ok = all(self._resolved(r, frames).issue is None for r in sem.measure_refs if r in self.graph.measures)
        if own.constant is None and not sem.aggregates and deps_ok and not self._constant_only(own.name):
            sem.issue = (UNRECOGNISED, "the measure has no aggregate")
        return sem

    # --- built only from constants ---------------------------------------------------------

    def _constant_only(self, name: str) -> bool:
        """No aggregate of its own, built only from constant measures (directly or through
        measures that are themselves built only from constants). Decided once per measure
        over the whole model, from the reference graph's strongly connected components:
        a measure in a reference loop, or built on one, is never "constant only"; a
        measure reached through several branches (A = [B] + [C], C = [B] + 1) is simply
        decided once and reused."""
        if self._const_only is None:
            self._const_only = self._decide_constant_only()
        return self._const_only.get(name, False)

    def _decide_constant_only(self) -> Dict[str, bool]:
        names = list(self.graph.measures)
        owns = {n: self._own_reading(n) for n in names}

        def refs_of(n: str) -> List[str]:
            own = owns[n]
            refs = own.acc.refs if own.issue is not None else list(dict.fromkeys(own.acc.refs))
            return [r for r in refs if r in self.graph.measures]

        refs = {n: refs_of(n) for n in names}
        literal = {n: owns[n].constant is not None and owns[n].issue is None for n in names}
        result: Dict[str, bool] = {}
        for component in strongly_connected(names, refs):       # dependencies first
            if is_loop(component, refs):
                for n in component:
                    result[n] = False
                continue
            n = component[0]
            result[n] = bool(refs[n]) and all(literal[r] or result.get(r, False) for r in refs[n])
        return result

    def _merge(self, ref: str, acc: _Acc) -> None:
        """Record a measure reference in walk order (merged later, see _finish)."""
        acc.refs.append(ref)
        acc.ops.append(("ref", ref))

    # name resolution ---------------------------------------------------------------------

    def _column(self, table: Optional[str], column: str, home: Optional[str]) -> Tuple[str, str]:
        """(table, column) for a column reference; raises when unresolvable."""
        if table:
            t = self.graph.table(dv.strip_quotes(table))
            if t and self.graph.column(t, column) is not None:
                return t, column
            raise _Issue(UNRECOGNISED, f"unknown column {table}[{column}]")
        if home and self.graph.column(home, column) is not None:
            return home, column
        owners = self.graph.tables_with_column(column)
        if len(owners) == 1:
            return owners[0], column
        raise _Issue(UNRECOGNISED, f"column [{column}] is ambiguous or unknown")

    def _ref_kind(self, node, home: Optional[str]) -> Tuple[str, str, str]:
        """('measure', name, '') or ('column', table, column) for a [x] / T[x] node."""
        if isinstance(node, dv.MeasureRefNode):
            m = self.graph.measure(node.name)
            if m:
                return "measure", m, ""
            t, c = self._column(None, node.name, home)
            return "column", t, c
        if isinstance(node, dv.ColumnRefNode):
            t = self.graph.table(dv.strip_quotes(node.table)) if node.table else None
            if t and self.graph.column(t, node.column) is not None:
                return "column", t, node.column
            m = self.graph.measure(node.column)
            if m:
                return "measure", m, ""
            t, c = self._column(node.table, node.column, home)
            return "column", t, c
        raise _Issue(UNRECOGNISED, f"expected a column, got {type(node).__name__}")

    def _table_ref(self, node) -> str:
        if isinstance(node, dv.FunctionCallNode) and node.func.upper() == "KEEPFILTERS" and len(node.args) == 1:
            node = node.args[0]
        if isinstance(node, dv.IdentifierNode):
            t = self.graph.table(dv.strip_quotes(node.name))
            if t:
                return t
        raise _Issue(UNRECOGNISED, f"expected a table, got {_short(node)}")

    # contexts ----------------------------------------------------------------------------

    def _scalar(self, node, acc: _Acc, home: Optional[str], vars_: Set[str]) -> None:
        if isinstance(node, dv.LiteralNode):
            return
        if isinstance(node, (dv.MeasureRefNode, dv.ColumnRefNode)):
            kind, a, _ = self._ref_kind(node, home)
            if kind == "measure":
                self._merge(a, acc)
                return
            raise _Issue(UNRECOGNISED, f"a bare column ({a}) outside an aggregate")
        if isinstance(node, dv.IdentifierNode):
            if node.name in vars_:
                return
            raise _Issue(UNRECOGNISED, f"a table ({node.name}) used as a value")
        if isinstance(node, (dv.BinaryOpNode, dv.UnaryOpNode)):
            for ch in dv.children(node):
                self._scalar(ch, acc, home, vars_)
            return
        if isinstance(node, dv.VarNode):
            names = set(vars_)
            for var, expr in node.variables:
                self._scalar(expr, acc, home, names)
                names.add(var)
            self._scalar(node.body, acc, home, names)
            return
        if not isinstance(node, dv.FunctionCallNode):
            raise _Issue(UNRECOGNISED, f"{type(node).__name__}")
        fn = node.func.upper()
        if fn in ("MIN", "MAX") and len(node.args) == 2:  # scalar MIN(a, b) / MAX(a, b)
            for a in node.args:
                self._scalar(a, acc, home, vars_)
        elif fn in COLUMN_AGGREGATES:
            acc.add(self._column_aggregate(fn, node, home))
        elif fn == "COUNTROWS":
            acc.add(self._countrows(node, home, acc))
        elif fn in ITERATORS:
            acc.add(self._iterator(fn, node, home, acc))
        elif fn == "CALCULATE":
            if not node.args:
                raise _Issue(UNRECOGNISED, "CALCULATE without an expression")
            acc.calculate = True
            self._scalar(node.args[0], acc, home, vars_)
            for f in node.args[1:]:
                self._filter_arg(f, acc, home)
        elif fn in TIME_TOTALS:
            if len(node.args) < 2:
                raise _Issue(UNRECOGNISED, f"{fn} with too few arguments")
            acc.time = True
            self._scalar(node.args[0], acc, home, vars_)
            kind, t, _ = self._ref_kind(node.args[1], home)
            if kind != "column":
                raise _Issue(UNRECOGNISED, f"{fn} over a measure as its date column")
            acc.conditions.add(t)
            for f in node.args[2:]:
                if not isinstance(f, dv.LiteralNode):
                    self._filter_arg(f, acc, home)
        elif fn in SCALAR_FUNCTIONS:
            for a in node.args:
                self._scalar(a, acc, home, vars_)
        else:
            raise _Issue(UNRECOGNISED, f"function {fn}")

    def _column_aggregate(self, fn: str, node, home: Optional[str]) -> Aggregate:
        if len(node.args) != 1:
            raise _Issue(UNRECOGNISED, f"{fn} with {len(node.args)} arguments")
        kind, t, c = self._ref_kind(node.args[0], home)
        if kind != "column":
            raise _Issue(UNRECOGNISED, f"{fn} over a measure")
        return Aggregate(fn, t, frozenset({t}), frozenset())

    def _countrows(self, node, home: Optional[str], acc: _Acc) -> Aggregate:
        if len(node.args) != 1:
            raise _Issue(UNRECOGNISED, "COUNTROWS needs one table")
        arg = node.args[0]
        if isinstance(arg, dv.FunctionCallNode) and arg.func.upper() == "KEEPFILTERS" and len(arg.args) == 1:
            arg = arg.args[0]
        if isinstance(arg, dv.IdentifierNode):
            t = self._table_ref(arg)
            return Aggregate("COUNTROWS", t, frozenset({t}), frozenset(), row_count=True)
        if isinstance(arg, dv.FunctionCallNode) and arg.func.upper() == "FILTER" and len(arg.args) == 2:
            t = self._table_ref(arg.args[0])
            conds: Set[str] = set()
            self._row(arg.args[1], t, conds, conds, home, condition=True)
            return Aggregate("COUNTROWS", t, frozenset({t}), frozenset(conds - {t}))
        if isinstance(arg, dv.FunctionCallNode) and arg.func.upper() in ("VALUES", "DISTINCT") and len(arg.args) == 1:
            kind, t, _ = self._ref_kind(arg.args[0], home)
            if kind == "column":
                return Aggregate("DISTINCTCOUNT", t, frozenset({t}), frozenset())
        if isinstance(arg, dv.FunctionCallNode) and arg.func.upper() in FILTER_REMOVAL:
            acc.removal = True
            t = self._table_ref(arg.args[0]) if arg.args and isinstance(arg.args[0], dv.IdentifierNode) else None
            if t:
                return Aggregate("COUNTROWS", t, frozenset({t}), frozenset(), row_count=True)
        raise _Issue(UNRECOGNISED, f"COUNTROWS over {_short(arg)}")

    def _iterator(self, fn: str, node, home: Optional[str], acc: _Acc) -> Aggregate:
        if len(node.args) != 2:
            raise _Issue(UNRECOGNISED, f"{fn} needs a table and an expression")
        table_arg, expr = node.args
        conds: Set[str] = set()
        if isinstance(table_arg, dv.FunctionCallNode) and table_arg.func.upper() == "FILTER" and len(table_arg.args) == 2:
            t = self._table_ref(table_arg.args[0])
            self._row(table_arg.args[1], t, conds, conds, home, condition=True)
        else:
            t = self._table_ref(table_arg)
        values: Set[str] = {t}
        self._row(expr, t, values, conds, home, condition=False)
        return Aggregate(fn, t, frozenset(values), frozenset(conds - values))

    def _row(self, node, table: str, values: Set[str], conds: Set[str], home: Optional[str], condition: bool) -> None:
        """Row-level expression over `table` (inside an iterator or FILTER)."""
        target = conds if condition else values
        if isinstance(node, dv.LiteralNode):
            return
        if isinstance(node, (dv.MeasureRefNode, dv.ColumnRefNode)):
            kind, t, _ = self._ref_kind(node, table)
            if kind == "measure":
                raise _Issue(UNRECOGNISED, "a measure inside a row expression (context transition)")
            if t != table:
                raise _Issue(UNRECOGNISED, f"{t} column used in a {table} row expression without RELATED")
            target.add(t)
            return
        if isinstance(node, (dv.BinaryOpNode, dv.UnaryOpNode)):
            for ch in dv.children(node):
                self._row(ch, table, values, conds, home, condition)
            return
        if isinstance(node, dv.FunctionCallNode):
            fn = node.func.upper()
            if fn == "RELATED" and len(node.args) == 1:
                kind, t, _ = self._ref_kind(node.args[0], None)
                if kind != "column":
                    raise _Issue(UNRECOGNISED, "RELATED over a measure")
                target.add(t)
                return
            if fn in ("IF", "SWITCH") and node.args:
                self._row(node.args[0], table, values, conds, home, True)
                for a in node.args[1:]:
                    self._row(a, table, values, conds, home, condition)
                return
            if fn in SCALAR_FUNCTIONS or fn in ROW_FUNCTIONS:
                for a in node.args:
                    self._row(a, table, values, conds, home, condition)
                return
            raise _Issue(UNRECOGNISED, f"function {fn} in a row expression")
        raise _Issue(UNRECOGNISED, f"{type(node).__name__} in a row expression")

    def _filter_arg(self, node, acc: _Acc, home: Optional[str]) -> None:
        """A CALCULATE filter argument: records condition tables and flags."""
        if isinstance(node, dv.FunctionCallNode):
            fn = node.func.upper()
            if fn == "KEEPFILTERS" and len(node.args) == 1:
                self._filter_arg(node.args[0], acc, home)
                return
            if fn in FILTER_REMOVAL:
                acc.removal = True
                for a in node.args:
                    if isinstance(a, dv.IdentifierNode):
                        acc.conditions.add(self._table_ref(a))
                    else:
                        acc.conditions.add(self._ref_kind(a, home)[1])
                return
            if fn in TIME_FILTERS:
                acc.time = True
                for a in node.args:
                    if isinstance(a, (dv.ColumnRefNode, dv.MeasureRefNode)):
                        kind, t, _ = self._ref_kind(a, home)
                        if kind == "column":
                            acc.conditions.add(t)
                return
            if fn == "FILTER" and len(node.args) == 2:
                first = node.args[0]
                if isinstance(first, dv.FunctionCallNode) and first.func.upper() == "ALL" and len(first.args) == 1 \
                        and isinstance(first.args[0], (dv.ColumnRefNode, dv.MeasureRefNode)):
                    # FILTER(ALL(T[c]), <predicate on T[c]>) is the long form of a column filter.
                    kind, t, c = self._ref_kind(first.args[0], home)
                    if kind != "column" or not self._predicate_only_on(node.args[1], t, c, home):
                        raise _Issue(UNRECOGNISED, "FILTER(ALL(column), ...) over other columns")
                    acc.conditions.add(t)
                    return
                t = self._table_ref(first)
                conds: Set[str] = set()
                self._row(node.args[1], t, conds, conds, home, condition=True)
                acc.conditions |= conds | {t}
                return
            if fn == "USERELATIONSHIP":
                raise _Issue(UNRECOGNISED, "USERELATIONSHIP (inactive relationship) is not supported")
        if isinstance(node, dv.BinaryOpNode):
            self._filter_predicate(node, acc, home)
            return
        raise _Issue(UNRECOGNISED, f"CALCULATE filter {_short(node)}")

    def _filter_predicate(self, node, acc: _Acc, home: Optional[str]) -> None:
        if isinstance(node, dv.LiteralNode):
            return
        if isinstance(node, (dv.ColumnRefNode, dv.MeasureRefNode)):
            kind, t, _ = self._ref_kind(node, home)
            if kind == "measure":
                raise _Issue(UNRECOGNISED, "a measure inside a filter condition")
            acc.conditions.add(t)
            return
        if isinstance(node, (dv.BinaryOpNode, dv.UnaryOpNode)):
            for ch in dv.children(node):
                self._filter_predicate(ch, acc, home)
            return
        if isinstance(node, dv.FunctionCallNode) and node.func.upper() in ("NOT", "AND", "OR", "TRUE", "FALSE", "BLANK"):
            for a in node.args:
                self._filter_predicate(a, acc, home)
            return
        raise _Issue(UNRECOGNISED, f"filter condition {_short(node)}")

    def _predicate_only_on(self, node, table: str, column: str, home: Optional[str]) -> bool:
        for n in dv.walk(node):
            if isinstance(n, (dv.ColumnRefNode, dv.MeasureRefNode)):
                kind, t, c = self._ref_kind(n, table)
                if kind != "column" or t != table or c.lower() != column.lower():
                    return False
            elif isinstance(n, dv.FunctionCallNode) and n.func.upper() not in ("NOT", "AND", "OR", "BLANK"):
                return False
        return True


def _on(frames: List[_Frame], name: str) -> bool:
    """Is ``name`` being read further down the stack (a reference loop)?"""
    return any(f.own.name == name for f in frames)


def cross_check(sem: MeasureSemantics, sql: Optional[str], graph: ModelGraph) -> Optional[Tuple[str, str]]:
    """(MISMATCH, detail) when the tree and the converted SQL disagree, else None."""
    if sem.issue is not None or not sql:
        return None
    tree_aliases = {graph.alias(t) for t in sem.tables if t in graph.tables}
    extra = sqltext.aliases(sql) - tree_aliases
    if extra:
        return MISMATCH, f"the SQL reads {sorted(extra)}, which the DAX does not"
    stars = sqltext.count_star(sql)
    if stars and not count_grains(sem):
        return MISMATCH, f"the SQL has {stars} COUNT(*), but the DAX counts no rows"
    return None


ROW_COUNTERS = {"COUNTROWS", "COUNTX", "COUNTAX"}


def count_grains(sem: MeasureSemantics) -> FrozenSet[str]:
    """Tables whose rows the measure counts: the converter may write any of these
    as COUNT(*) (COUNTROWS(T), COUNTAX(T, TRUE())), so COUNT(*) belongs to them."""
    return frozenset(a.grain for a in sem.aggregates if a.row_count or a.function in ROW_COUNTERS)


def _numeric_literal(node) -> Optional[str]:
    if isinstance(node, dv.LiteralNode) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.raw or str(node.value)
    if isinstance(node, dv.UnaryOpNode) and node.op == "-" and isinstance(node.operand, dv.LiteralNode):
        inner = _numeric_literal(node.operand)
        return f"-{inner}" if inner is not None else None
    return None


def _short(node) -> str:
    if isinstance(node, dv.FunctionCallNode):
        return f"{node.func}(...)"
    if isinstance(node, dv.IdentifierNode):
        return node.name
    if isinstance(node, dv.ColumnRefNode):
        return f"{node.table}[{node.column}]"
    if isinstance(node, dv.MeasureRefNode):
        return f"[{node.name}]"
    return type(node).__name__
