"""Relationship semantics a flat warehouse metric cannot reproduce, decided before any target compiles.

A target metric aggregates one table's rows joined *to-one* to dimension tables (Snowflake semantic views:
the owning logical table; Databricks metric views: the ``source`` fact). Power BI semantics differ as soon
as a metric needs any other path:

* a filter on a table on the *many* side of a single-direction relationship never reaches the aggregated
  table in DAX (it is ignored), while a SQL join applies it and repeats the aggregated rows;
* bidirectional cross-filtering and many-to-many relationships filter as a semi-join (rows with at least
  one match), while a SQL join repeats rows per match;
* a table whose source query (Power Query) filters or rewrites rows/values is read unchanged by the target,
  so every metric aggregating, filtering or joining through it would differ (extraction marks such tables
  with ``POWER_QUERY_TRANSFORM``; no SIR construct carries the source transform, so they are demoted).

Metrics needing such a path are demoted with a visible reason (fail closed), and each many-to-many /
bidirectional relationship is recorded as an extraction issue so the DropLedger shows it even when no
metric depends on it.
"""

from __future__ import annotations

from typing import Dict, Iterator, List, Mapping, Optional, Set, Tuple

from pydantic import BaseModel

from semabridge.sir import (
    ContextModifier,
    CrossFilterDirection,
    GrainLockedAgg,
    JoinCardinality,
    MeasureAgg,
    MetricRef,
    SemiAdditive,
    SIRExtractionIssue,
    SIRMetric,
    SIRModel,
    StatAgg,
    TimeShift,
    WindowMetric,
    iter_scalar_columns,
)

Adjacency = Dict[str, Set[str]]
# (aggregated table, tables whose columns or filters apply to that aggregate)
AggregateContext = Tuple[str, frozenset[str]]

# Extraction issue code a BI extractor records on a table whose source query changes rows or values.
POWER_QUERY_TRANSFORM = "power_query_transform_not_migrated"

_TO_ONE_FORWARD = frozenset({JoinCardinality.MANY_TO_ONE, JoinCardinality.ONE_TO_ONE})
_TO_ONE_REVERSE = frozenset({JoinCardinality.ONE_TO_MANY, JoinCardinality.ONE_TO_ONE})


def to_one_adjacency(model: SIRModel) -> Adjacency:
    """Active relationships oriented from the many side to the one side (the only fan-out-free direction)."""
    adj: Adjacency = {}
    for j in model.joins:
        if not j.is_active:
            continue
        if j.cardinality in _TO_ONE_FORWARD:
            adj.setdefault(j.from_table_id, set()).add(j.to_table_id)
        if j.cardinality in _TO_ONE_REVERSE:
            adj.setdefault(j.to_table_id, set()).add(j.from_table_id)
    return adj


def _with_edges(base: Adjacency, edges: List[Tuple[str, str]]) -> Adjacency:
    out = {k: set(v) for k, v in base.items()}
    for a, b in edges:
        out.setdefault(a, set()).add(b)
    return out


def _reach(start: str, adj: Mapping[str, Set[str]]) -> Set[str]:
    seen, stack = {start}, [start]
    while stack:
        for nxt in adj.get(stack.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


def _children(node: BaseModel) -> Iterator[BaseModel]:
    for name in type(node).model_fields:
        value = getattr(node, name)
        if isinstance(value, BaseModel):
            yield value
        elif isinstance(value, tuple):
            yield from (v for v in value if isinstance(v, BaseModel))


def _context_tables(node: BaseModel) -> Set[str]:
    """Tables whose columns filter or slice every aggregate below ``node``."""
    if isinstance(node, ContextModifier):
        tables = {t for f in node.add_filters for t, _ in iter_scalar_columns(f)}
        return tables | {c.table_id for c in node.keep_columns}
    if isinstance(node, GrainLockedAgg):
        return {c.table_id for c in node.grain_dimensions}
    if isinstance(node, TimeShift):
        return {node.date_column.table_id}
    if isinstance(node, WindowMetric):
        return {c.table_id for c in (*node.partition_by, *node.order_by)}
    if isinstance(node, SemiAdditive):
        return {node.time_column.table_id}
    return set()


def aggregate_contexts(model: SIRModel, metric: SIRMetric) -> List[AggregateContext]:
    """Every base aggregate a metric evaluates (following MetricRefs) with the tables applied to it."""
    by_id = model.metric_map()
    out: List[AggregateContext] = []

    def walk(node: BaseModel, ctx: frozenset[str], seen: frozenset[str]) -> None:
        if isinstance(node, (MeasureAgg, StatAgg)):
            cols = iter_scalar_columns(node.expr) if node.expr is not None else set()
            out.append((node.table_id, ctx | {t for t, _ in cols}))
            return
        if isinstance(node, MetricRef):
            target = by_id.get(node.metric_id)
            if target is not None and node.metric_id not in seen:
                walk(target.expr, ctx, seen | {node.metric_id})
            return
        inner_ctx = ctx | _context_tables(node)
        for child in _children(node):
            walk(child, inner_ctx, seen)

    walk(metric.expr, frozenset(), frozenset({metric.metric_id}))
    return out


class _Paths:
    """Reachability from an aggregated table under progressively looser relationship semantics."""

    def __init__(self, model: SIRModel) -> None:
        active = [j for j in model.joins if j.is_active]
        self.to_one = to_one_adjacency(model)
        both = [(j.to_table_id, j.from_table_id) for j in active if j.cross_filter == CrossFilterDirection.BOTH]
        many = [
            pair
            for j in active
            if j.cardinality == JoinCardinality.MANY_TO_MANY
            for pair in ((j.from_table_id, j.to_table_id), (j.to_table_id, j.from_table_id))
        ]
        self.bidirectional = _with_edges(self.to_one, both)
        self.many_to_many = _with_edges(self.to_one, both + many)
        self.any_path = _with_edges(self.many_to_many, [(j.to_table_id, j.from_table_id) for j in active])

    def issue(self, agg_table: str, other: str) -> Optional[Tuple[str, str]]:
        if other in _reach(agg_table, self.to_one) or other not in _reach(agg_table, self.any_path):
            return None  # faithful, or unrelated (the target's own join-path rule reports it)
        if other in _reach(agg_table, self.bidirectional):
            return (
                "bidirectional_cross_filter",
                f"'{other}' filters '{agg_table}' only through a bidirectional relationship. Power BI applies it as "
                f"a semi-join (rows of '{agg_table}' with any match); a target join would repeat rows per match.",
            )
        if other in _reach(agg_table, self.many_to_many):
            return (
                "many_to_many_relationship",
                f"'{other}' reaches '{agg_table}' only through a many-to-many relationship, which no target "
                "metric can traverse without repeating rows; the relationship is not deployed.",
            )
        return (
            "filter_does_not_propagate",
            f"'{other}' is on the many side of the relationship path from '{agg_table}': in Power BI its filter "
            f"does not reach '{agg_table}' (single-direction relationship), but a target join would apply it and "
            f"repeat '{agg_table}' rows.",
        )


def _path_tables(start: str, targets: Set[str], adj: Mapping[str, Set[str]]) -> Set[str]:
    """``start`` plus every table on the to-one join paths from ``start`` to ``targets``."""
    parent: Dict[str, Optional[str]] = {start: None}
    queue = [start]
    while queue:
        node = queue.pop(0)
        for nxt in sorted(adj.get(node, ())):
            if nxt not in parent:
                parent[nxt] = node
                queue.append(nxt)
    out = {start} | targets
    for tbl in targets:
        step = parent.get(tbl)
        while step is not None:
            out.add(step)
            step = parent.get(step)
    return out


def _transform_issue_with_tables(
    model: SIRModel, metric: SIRMetric, adj: Adjacency, transformed: Mapping[str, str]
) -> Optional[Tuple[str, str, Tuple[str, ...]]]:
    all_hits: Set[str] = set()
    first_detail: Optional[str] = None
    for agg, ctx in aggregate_contexts(model, metric):
        hit = sorted(_path_tables(agg, set(ctx), adj) & set(transformed))
        if hit:
            if first_detail is None:
                first_detail = f"Reads table '{hit[0]}' through its source query: {transformed[hit[0]]}"
            all_hits.update(hit)
    if first_detail is not None:
        return POWER_QUERY_TRANSFORM, first_detail, tuple(sorted(all_hits))
    return None


def _transform_issue(model: SIRModel, metric: SIRMetric, adj: Adjacency, transformed: Mapping[str, str]) -> Optional[Tuple[str, str]]:
    found = _transform_issue_with_tables(model, metric, adj, transformed)
    return (found[0], found[1]) if found is not None else None


def relationship_demotions_with_tables(
    model: SIRModel,
) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, Tuple[str, ...]]]:
    """Return ``({metric_id: (reason_code, detail)}, {metric_id: blocking_tables})``."""
    paths = _Paths(model)
    transformed = {
        i.object_id: i.reason_detail
        for i in model.extraction_issues
        if i.object_type == "table" and i.reason_code == POWER_QUERY_TRANSFORM
    }
    issues: Dict[str, Tuple[str, str]] = {}
    blocker_tables: Dict[str, Tuple[str, ...]] = {}
    for m in model.metrics:
        if not m.is_deployable:
            continue
        found = next(
            (
                issue
                for agg, ctx in aggregate_contexts(model, m)
                for other in sorted(ctx - {agg})
                if (issue := paths.issue(agg, other)) is not None
            ),
            None,
        )
        if found is not None:
            issues[m.metric_id] = found
            continue
        t_found = _transform_issue_with_tables(model, m, paths.to_one, transformed)
        if t_found is not None:
            issues[m.metric_id] = (t_found[0], t_found[1])
            blocker_tables[m.metric_id] = t_found[2]
    return issues, blocker_tables


def relationship_demotions(model: SIRModel) -> Dict[str, Tuple[str, str]]:
    """``{metric_id: (reason_code, detail)}`` for deployable metrics whose relationship path no target reproduces.

    Also demotes metrics reading a table whose source query changes rows/values (``POWER_QUERY_TRANSFORM``).
    A table the user materialized carries ``power_query_materialized`` instead (see
    ``semabridge.engine.power_query_materialization``) and is read from that object, so it is not demoted.
    Mixed aggregation grains are the targets' own owner rule (``semabridge.sir.semantics.MIXED_GRAIN``).
    """
    return relationship_demotions_with_tables(model)[0]


def relationship_issues(model: SIRModel) -> Tuple[SIRExtractionIssue, ...]:
    """Many-to-many and bidirectional relationships no target deploys as such (not yet recorded)."""
    recorded = {(i.object_id, i.reason_code) for i in model.extraction_issues}
    names = {t.table_id: t.source_name for t in model.tables}
    out: List[SIRExtractionIssue] = []
    for j in model.joins:
        label = f"{names.get(j.from_table_id, j.from_table_id)} -> {names.get(j.to_table_id, j.to_table_id)}"
        if j.cardinality == JoinCardinality.MANY_TO_MANY:
            code, disposition, detail = (
                "many_to_many_relationship_not_deployed",
                "excluded_by_design",
                "Many-to-many relationships are not deployed (a target relationship needs a unique key on one "
                "side); metrics that traverse it are demoted.",
            )
        elif j.cross_filter == CrossFilterDirection.BOTH:
            code, disposition, detail = (
                "bidirectional_cross_filter_not_supported",
                "unresolved",
                "Deployed as a single-direction (many-to-one) relationship: slicing measures of "
                f"'{names.get(j.to_table_id, j.to_table_id)}' by columns of "
                f"'{names.get(j.from_table_id, j.from_table_id)}' returns different results than in Power BI; "
                "metrics that rely on the reverse filter are demoted.",
            )
        else:
            continue
        if (j.join_id, code) not in recorded:
            out.append(
                SIRExtractionIssue(
                    object_type="relationship",
                    object_id=j.join_id,
                    source_name=label,
                    disposition=disposition,  # type: ignore[arg-type]
                    reason_code=code,
                    reason_detail=detail,
                )
            )
    return tuple(out)
