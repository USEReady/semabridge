"""Tableau calculation language -> SIR (aggregate metrics, LODs and row-level calculations).

Tableau propagates NULL through arithmetic and comparisons like SQL and pushes text comparisons down to
the connected warehouse, so the shared compiler runs with ``dax_semantics=False`` (plain SQL comparison).
"""

from __future__ import annotations

import re
from typing import List, Mapping, Optional, Tuple

from semabridge.endpoints.bi.tableau.syntax import FieldResolver, field_references, has_aggregation, tableau_to_dax
from semabridge.formula import FormulaToSirCompiler
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ContextModifier,
    GrainLockedAgg,
    MeasureAgg,
    MetricExpr,
    ScalarExpr,
    SIRJoin,
    SIRTable,
    UnresolvedExpr,
)

_LOD_RE = re.compile(r"\{\s*(FIXED|INCLUDE|EXCLUDE)\s*([^:]*):\s*(.+)\s*\}", re.IGNORECASE | re.DOTALL)
_OUTER_AGG_RE = re.compile(r"(SUM|AVG|MIN|MAX|COUNT|COUNTD)\s*\(\s*(\{.*\})\s*\)", re.IGNORECASE | re.DOTALL)
_FIELD_REF = re.compile(r"(?<![\]'\w])\[([^\]]+)\]")
TABLEAU_AGGS = {
    "sum": AggOp.SUM,
    "avg": AggOp.AVG,
    "min": AggOp.MIN,
    "max": AggOp.MAX,
    "count": AggOp.COUNT,
    "countd": AggOp.COUNT_DISTINCT_NO_BLANK,  # COUNTD ignores NULLs
}

# casefolded local field name -> (owning table source name, remote column name)
FieldOwners = Mapping[str, Tuple[str, str]]
# casefolded local name -> Tableau formula of a row-level calculation (inlined where referenced)
RowFormulas = Mapping[str, str]
_MAX_INLINE_DEPTH = 32


def field_resolver(owners: FieldOwners, row_formulas: RowFormulas, _depth: int = 0) -> FieldResolver:
    """``[Field]`` -> ``'Table'[column]``; row-level calcs are inlined; other names stay measure refs."""

    def resolve(name: str) -> str:
        key = name.casefold()
        if key in row_formulas:
            if _depth >= _MAX_INLINE_DEPTH:
                raise ValueError("Row-level calculation references are circular or too deeply nested.")
            return f"({tableau_to_dax(row_formulas[key], field_resolver(owners, row_formulas, _depth + 1))})"
        owner = owners.get(key)
        if owner is None:
            return f"[{name}]"
        table, column = owner
        return f"'{table.replace(chr(39), chr(39) * 2)}'[{column}]"

    return resolve


def _unresolved(raw: str, code: str, detail: str) -> UnresolvedExpr:
    return UnresolvedExpr(source_dialect="tableau", raw_formula=raw, reason_code=code, reason_detail=detail)


def _as_tableau(res: MetricExpr, raw: str) -> MetricExpr:
    if isinstance(res, UnresolvedExpr):
        return res.model_copy(update={"source_dialect": "tableau", "raw_formula": raw})
    return res


def _dim_refs(dims_raw: str, owners: FieldOwners, tables: Mapping[str, SIRTable]) -> Optional[List[ColumnRef]]:
    refs: List[ColumnRef] = []
    for match in re.finditer(r"\[([^\]]+)\]", dims_raw):
        name = match.group(1).strip()
        owner = owners.get(name.casefold())
        candidates = [(t, t.get_column(owner[1] if owner else name)) for t in tables.values()]
        if owner:
            candidates = [(t, c) for t, c in candidates if t.source_name == owner[0]]
        found = next(((t, c) for t, c in candidates if c is not None), None)
        if found is None:
            return None
        refs.append(ColumnRef(table_id=found[0].table_id, column_id=found[1].column_id))
    return refs


def _row_level_measure(
    dax: str, raw: str, home: str, compiler: FormulaToSirCompiler, declared_aggregation: Optional[str]
) -> MetricExpr:
    """A row-level calc used as a measure is aggregated (declared aggregation, Tableau default SUM) per row."""
    agg = TABLEAU_AGGS.get(str(declared_aggregation or "sum").lower())
    if agg is None:
        return _unresolved(raw, "row_calc_aggregation_unsupported",
                           f"Default aggregation '{declared_aggregation}' has no SIR equivalent.")
    try:
        return MeasureAgg(op=agg, table_id=home, expr=compiler.compile_scalar(dax, home))
    except ValueError as exc:
        return _unresolved(raw, "row_calc_untranslatable", str(exc))


def _table_scoped_total(inner: MetricExpr, outer_agg: Optional[AggOp], raw: str, tables: Mapping[str, SIRTable]) -> MetricExpr:
    """``{FIXED : agg}`` is one dataset-wide value repeated on every mark: clear every filter on the inner metric."""
    if outer_agg in {AggOp.COUNT, AggOp.COUNT_DISTINCT}:
        return _unresolved(raw, "lod_table_scoped_count",
                           "COUNT/COUNTD over a dimensionless FIXED LOD depends on Tableau's viz grain.")
    return ContextModifier(metric=inner, clear_tables=tuple(tables))


def compile_tableau_formula(
    formula: str,
    home_table_id: str,
    tables: Mapping[str, SIRTable],
    joins: Tuple[SIRJoin, ...],
    measures: Mapping[str, str],
    *,
    owners: Optional[FieldOwners] = None,
    row_formulas: Optional[RowFormulas] = None,
    declared_aggregation: Optional[str] = None,
) -> MetricExpr:
    """Compile a Tableau measure calculation (aggregate, row-level or FIXED/INCLUDE/EXCLUDE LOD) into SIR.

    A FIXED LOD is re-aggregated with its wrapping aggregate (``AVG({FIXED ...})``), else the
    field's declared default ``aggregation``, else Tableau's default SUM.
    """
    clean = (formula or "").strip()
    resolve = field_resolver(owners or {}, row_formulas or {})
    compiler = FormulaToSirCompiler(tables, joins, measures, dax_semantics=False)
    outer_agg: Optional[AggOp] = TABLEAU_AGGS.get(str(declared_aggregation or "").lower())
    wrapped = _OUTER_AGG_RE.fullmatch(clean)
    if wrapped and _LOD_RE.fullmatch(wrapped.group(2).strip()):
        outer_agg = TABLEAU_AGGS[wrapped.group(1).lower()]
        clean_lod = wrapped.group(2).strip()
    else:
        clean_lod = clean
    lod_match = _LOD_RE.fullmatch(clean_lod)
    try:
        dax = tableau_to_dax(lod_match.group(3) if lod_match else clean, resolve)
        row_level = lod_match is None and not has_aggregation(clean) and not any(
            measures.get(ref) for ref in field_references(clean) if ref.casefold() not in (row_formulas or {})
        )
    except ValueError as exc:
        return _unresolved(clean, "tableau_syntax_unsupported", str(exc))
    if lod_match is None:
        if row_level:
            return _row_level_measure(dax, clean, home_table_id, compiler, declared_aggregation)
        return _as_tableau(compiler.compile_measure(dax, home_table_id), clean)

    lod_kind = lod_match.group(1).upper()
    inner_expr = _as_tableau(compiler.compile_measure(dax, home_table_id), clean)
    dims = _dim_refs(lod_match.group(2), owners or {}, tables)
    if dims is None:
        return _unresolved(clean, "lod_dimension_unresolved", "A Level-of-Detail dimension does not resolve to an extracted column.")
    if isinstance(inner_expr, UnresolvedExpr):
        return inner_expr
    if not dims:
        return _table_scoped_total(inner_expr, outer_agg, clean, tables) if lod_kind == "FIXED" else inner_expr
    if lod_kind == "FIXED":
        return GrainLockedAgg(inner_metric=inner_expr, grain_dimensions=tuple(dims), outer_agg=outer_agg or AggOp.SUM)
    if lod_kind == "EXCLUDE":
        return ContextModifier(metric=inner_expr, clear_columns=tuple(dims))
    return ContextModifier(metric=inner_expr, keep_columns=tuple(dims))


def compile_tableau_row_calc(
    formula: str,
    home_table_id: str,
    tables: Mapping[str, SIRTable],
    joins: Tuple[SIRJoin, ...],
    owners: FieldOwners,
    row_formulas: Optional[RowFormulas] = None,
) -> ScalarExpr:
    """Compile a row-level (dimension) calculated field; raises ValueError when not translatable."""
    if _LOD_RE.search(formula or ""):
        raise ValueError("Level-of-Detail expressions used as dimensions have no row-level SIR equivalent.")
    compiler = FormulaToSirCompiler(tables, joins, {}, dax_semantics=False)
    return compiler.compile_scalar(tableau_to_dax(formula, field_resolver(owners, row_formulas or {})), home_table_id)


def home_table_for(formula: str, owners: FieldOwners, tables: Mapping[str, SIRTable], default_tid: str) -> str:
    """The table owning the first physical field a calculation references."""
    by_source = {t.source_name: t.table_id for t in tables.values()}
    for match in _FIELD_REF.finditer(formula or ""):
        owner = owners.get(match.group(1).casefold())
        if owner and owner[0] in by_source:
            return by_source[owner[0]]
    return default_tid
