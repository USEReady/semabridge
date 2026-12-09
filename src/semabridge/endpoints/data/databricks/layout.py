"""Single source of truth for the Databricks metric-view layout (fact, aliases, joins, field names).

Both the compiler and the plugin's dimension/metric reference resolution use this module so that
queries are always issued against the exact field names that were deployed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from semabridge.endpoints.data.core import RenameRecord, to_snake_identifier, transitive_metric_tables
from semabridge.endpoints.data.databricks.stubs import build_databricks_table_aliases, select_databricks_fact_table
from semabridge.sir import SIRModel, SIRTable, TableKind

ColumnKey = Tuple[str, str]
JoinPairs = Tuple[Tuple[str, str], ...]


class NameClaimer:
    """Hands out case-insensitively unique metric-view field names (dimensions and measures share one namespace)."""

    def __init__(self) -> None:
        self._used: set[str] = set()

    def claim(self, base: str, suffix_hint: str = "") -> str:
        cand = base
        if cand.lower() in self._used and suffix_hint:
            cand = f"{base}_{suffix_hint}"
        n = 2
        while cand.lower() in self._used:
            cand = f"{base}_{n}"
            n += 1
        self._used.add(cand.lower())
        return cand


@dataclass
class MetricViewLayout:
    fact_table: SIRTable
    physical_tables: Tuple[SIRTable, ...]
    table_aliases: Dict[str, str]
    column_names: Dict[ColumnKey, str]
    join_pairs: Dict[str, JoinPairs]
    dimensions: List[Dict[str, str]]
    dimension_names: Dict[ColumnKey, str]
    names: NameClaimer
    renames: List[RenameRecord] = field(default_factory=list)

    @property
    def joined_table_ids(self) -> frozenset[str]:
        return frozenset({self.fact_table.table_id, *self.join_pairs})

    def field_prefix(self, table_id: str) -> str:
        return "source" if table_id == self.fact_table.table_id else self.table_aliases[table_id]


def physical_tables_of(model: SIRModel) -> Tuple[SIRTable, ...]:
    return tuple(t for t in model.tables if t.kind != TableKind.FIELD_PARAMETER)


def build_metric_view_layout(model: SIRModel) -> Optional[MetricViewLayout]:
    """Compute the fact table, join set and claimed dimension names; None when no physical table exists."""
    physical = physical_tables_of(model)
    fact = select_databricks_fact_table(model, physical)
    if fact is None:
        return None
    aliases = build_databricks_table_aliases(physical, fact)
    col_names: Dict[ColumnKey, str] = {
        (t.table_id, c.column_id): to_snake_identifier(c.source_name) for t in physical for c in t.columns
    }
    for t in physical:
        for rc in t.calculated_columns:
            col_names[(t.table_id, rc.column_id)] = to_snake_identifier(rc.column_id)

    layout = MetricViewLayout(
        fact_table=fact,
        physical_tables=physical,
        table_aliases=aliases,
        column_names=col_names,
        join_pairs=_direct_fact_joins(model, physical, fact, aliases),
        dimensions=[],
        dimension_names={},
        names=NameClaimer(),
    )
    _claim_dimensions(layout)
    return layout


def _direct_fact_joins(
    model: SIRModel, physical: Sequence[SIRTable], fact: SIRTable, aliases: Dict[str, str]
) -> Dict[str, JoinPairs]:
    """Metric views join dimension tables directly to the fact; key pairs are (fact_col, dim_col)."""
    table_ids = {t.table_id for t in physical}
    calc_col_ids = {(t.table_id, rc.column_id) for t in physical for rc in t.calculated_columns}
    joined: Dict[str, JoinPairs] = {}
    joined_aliases: set[str] = set()
    for j in model.joins:
        if not j.is_active:
            continue
        if j.from_table_id == fact.table_id and j.to_table_id in table_ids:
            dim_tid, pairs = j.to_table_id, tuple((k.from_column_id, k.to_column_id) for k in j.keys)
        elif j.to_table_id == fact.table_id and j.from_table_id in table_ids:
            dim_tid, pairs = j.from_table_id, tuple((k.to_column_id, k.from_column_id) for k in j.keys)
        else:
            continue
        if any((fact.table_id, fc) in calc_col_ids or (dim_tid, dc) in calc_col_ids for fc, dc in pairs):
            continue
        if aliases[dim_tid] in joined_aliases:
            continue
        joined_aliases.add(aliases[dim_tid])
        joined[dim_tid] = pairs
    return joined


def _claim_dimensions(layout: MetricViewLayout) -> None:
    bare_counts: Dict[str, int] = {}
    for tbl in layout.physical_tables:
        if tbl.table_id not in layout.joined_table_ids:
            continue
        for col in tbl.columns:
            if col.presentation.is_hidden:
                continue
            cname = layout.column_names[(tbl.table_id, col.column_id)]
            bare_counts[cname] = bare_counts.get(cname, 0) + 1

    for tbl in layout.physical_tables:
        if tbl.table_id not in layout.joined_table_ids:
            continue
        prefix = layout.field_prefix(tbl.table_id)
        for col in tbl.columns:
            if col.presentation.is_hidden:
                continue
            cname = layout.column_names[(tbl.table_id, col.column_id)]
            collides = bare_counts.get(cname, 0) > 1
            raw_dim = cname if (not collides or cname.startswith(f"{prefix}_")) else f"{prefix}_{cname}"
            dim_name = layout.names.claim(raw_dim)
            if dim_name != raw_dim:
                layout.renames.append(
                    RenameRecord(
                        f"{tbl.table_id}.{col.column_id}",
                        f"{tbl.source_name}.{col.source_name}",
                        dim_name,
                        raw_dim,
                        "metric_view_name_collision",
                    )
                )
            entry: Dict[str, str] = {"name": dim_name, "expr": f"{prefix}.{cname}"}
            desc = col.presentation.description or col.presentation.label
            if desc or col.presentation.synonyms:
                syn_note = f" Synonyms: {', '.join(col.presentation.synonyms)}" if col.presentation.synonyms else ""
                entry["comment"] = f"{desc}{syn_note}".strip()
            layout.dimensions.append(entry)
            layout.dimension_names[(tbl.table_id, col.column_id)] = dim_name


def databricks_unjoinable_metrics(model: SIRModel) -> Dict[str, Tuple[str, str]]:
    """Deployable metrics referencing tables the metric view cannot reach (not the fact or a direct join)."""
    layout = build_metric_view_layout(model)
    if layout is None:
        return {}
    issues: Dict[str, Tuple[str, str]] = {}
    for m in model.metrics:
        if not m.is_deployable:
            continue
        missing = sorted(transitive_metric_tables(model, m.metric_id) - layout.joined_table_ids)
        if missing:
            issues[m.metric_id] = (
                "unreachable_join_path",
                f"Tables {missing} are not joined to metric-view source '{layout.fact_table.table_id}' "
                "by an active direct relationship.",
            )
    return issues
