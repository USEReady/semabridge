"""Explicit Loss & Exclusion Ledger (DropLedger) — Zero Silent Data Loss."""

from __future__ import annotations

import json
from typing import Any, Dict, Iterator, List, Mapping, Optional, Set, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field

from semabridge.sir.graph import LossDisposition, LossObjectType, SIRMetric, SIRModel
from semabridge.sir.metrics import (
    ContextModifier,
    ExcludedByDesign,
    MeasureAgg,
    MetricRef,
    SemiAdditive,
    StatAgg,
    UnresolvedExpr,
)
from semabridge.sir.scalar import iter_scalar_columns
from semabridge.sir.semantics import is_override_filter
from semabridge.sir.types import SemiAdditiveMode

CALCULATE_FILTER_VS_SLICER = "calculate_filter_vs_slicer"
SEMI_ADDITIVE_NULL_BALANCE = "semi_additive_null_balance"
PHYSICAL_LOCATION_OTHER_PLATFORM = "physical_location_other_platform"
_NON_BLANK_MODES = frozenset({SemiAdditiveMode.LAST_NON_BLANK, SemiAdditiveMode.FIRST_NON_BLANK})


class DropEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    object_type: LossObjectType
    object_id: str
    source_name: str
    disposition: LossDisposition
    reason_code: str
    reason_detail: str
    raw_formula: str = ""


class LedgerAdvisory(BaseModel):
    """Non-blocking semantic caveat on a deployed metric (the metric still deploys)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    object_id: str
    source_name: str
    column: str
    detail: str


def _iter_nodes(node: BaseModel) -> Iterator[BaseModel]:
    """Depth-first walk over every nested SIR node of an expression tree."""
    stack: List[BaseModel] = [node]
    while stack:
        cur = stack.pop()
        yield cur
        for name in type(cur).model_fields:
            value = getattr(cur, name)
            if isinstance(value, BaseModel):
                stack.append(value)
            elif isinstance(value, tuple):
                stack.extend(v for v in value if isinstance(v, BaseModel))


def _filtered_columns(metric: SIRMetric, by_id: Dict[str, SIRMetric]) -> Set[Tuple[str, str]]:
    """Columns of overriding CALCULATE filters anywhere in the metric (following MetricRefs).

    Intersecting filters (``KEEPFILTERS``, ``FILTER(Table, ..)``) are exact in SQL and are not reported.
    """
    found: Set[Tuple[str, str]] = set()
    seen: Set[str] = {metric.metric_id}
    pending = [metric.expr]
    while pending:
        for node in _iter_nodes(pending.pop()):
            if isinstance(node, ContextModifier):
                for flt in node.add_filters:
                    if is_override_filter(node, flt):
                        found.update(iter_scalar_columns(flt))
            elif isinstance(node, MetricRef) and node.metric_id in by_id and node.metric_id not in seen:
                seen.add(node.metric_id)
                pending.append(by_id[node.metric_id].expr)
    return found


def calculate_filter_advisories(model: SIRModel) -> Tuple[LedgerAdvisory, ...]:
    """Flag deployable metrics whose overriding CALCULATE filter column is also a queryable dimension.

    DAX's CALCULATE filter replaces the query's own grouping / slicer on that column, so every group shows
    the filtered total. SQL semantic layers apply the query's GROUP BY / WHERE on that column before
    aggregation, so other values of the column return empty. Neither target can express the override (it
    cannot know the query's grouping), hence a non-blocking advisory rather than a demotion.
    """
    dimensions: Dict[Tuple[str, str], str] = {}
    for tbl in model.tables:
        for col in tbl.columns:
            if not col.presentation.is_hidden:
                dimensions[(tbl.table_id, col.column_id)] = f"{tbl.source_name}[{col.source_name}]"
        for rc in tbl.calculated_columns:
            dimensions.setdefault((tbl.table_id, rc.column_id), f"{tbl.source_name}[{rc.column_id}]")
    by_id = model.metric_map()
    advisories: List[LedgerAdvisory] = []
    for metric in model.metrics:
        if not metric.is_deployable:
            continue
        for key in sorted(_filtered_columns(metric, by_id) & dimensions.keys()):
            label = dimensions[key]
            advisories.append(
                LedgerAdvisory(
                    code=CALCULATE_FILTER_VS_SLICER,
                    object_id=metric.metric_id,
                    source_name=metric.source_name,
                    column=f"{key[0]}.{key[1]}",
                    detail=(
                        f"Value differs from Power BI when the query groups/filters by {label}. Correct unless "
                        f"the report slices or groups on {label}: DAX's CALCULATE filter replaces that grouping, "
                        f"so every {label} value shows the filtered total, while the target applies it before "
                        f"aggregation and returns empty for every other {label} value."
                    ),
                )
            )
    return tuple(advisories)


def _aggregated_columns(expr: BaseModel, by_id: Dict[str, SIRMetric]) -> Set[Tuple[str, str]]:
    """Columns read by the base aggregates of ``expr`` (following MetricRefs)."""
    found: Set[Tuple[str, str]] = set()
    seen: Set[str] = set()
    pending = [expr]
    while pending:
        for node in _iter_nodes(pending.pop()):
            if isinstance(node, (MeasureAgg, StatAgg)) and node.expr is not None:
                found.update(iter_scalar_columns(node.expr))
            elif isinstance(node, MetricRef) and node.metric_id in by_id and node.metric_id not in seen:
                seen.add(node.metric_id)
                pending.append(by_id[node.metric_id].expr)
    return found


def semi_additive_advisories(model: SIRModel) -> Tuple[LedgerAdvisory, ...]:
    """Flag LASTNONBLANK-style balances whose aggregated column is nullable.

    DAX LASTNONBLANK skips a date whose measure is BLANK; Snowflake NON ADDITIVE BY and Databricks
    ``semiadditive`` pick the last date that has *rows*. They agree unless every row of a group's last
    date holds NULL in the balance column, which only the data can rule out.
    """
    tmap = model.table_map()
    by_id = model.metric_map()
    advisories: List[LedgerAdvisory] = []
    for metric in model.metrics:
        if not (isinstance(metric.expr, SemiAdditive) and metric.expr.mode in _NON_BLANK_MODES):
            continue
        for tid, cid in sorted(_aggregated_columns(metric.expr.metric, by_id)):
            tbl = tmap.get(tid)
            col = tbl.get_column(cid) if tbl else None
            if tbl is None or col is None or not col.is_nullable:
                continue
            label = f"{tbl.source_name}[{col.source_name}]"
            advisories.append(
                LedgerAdvisory(
                    code=SEMI_ADDITIVE_NULL_BALANCE,
                    object_id=metric.metric_id,
                    source_name=metric.source_name,
                    column=f"{tid}.{cid}",
                    detail=(
                        f"Correct unless every row on a group's last date has a NULL {label}: DAX LASTNONBLANK then "
                        "falls back to the previous date with a value, while the target returns NULL for that group."
                    ),
                )
            )
    return tuple(advisories)


def physical_location_advisories(model: SIRModel, target_platform: str) -> Tuple[LedgerAdvisory, ...]:
    """Flag tables whose recorded database/schema came from another platform (and is therefore not used)."""
    target = target_platform.strip().lower()
    advisories: List[LedgerAdvisory] = []
    for tbl in model.tables:
        if not (tbl.physical_database or tbl.physical_schema):
            continue
        origin = (tbl.physical_platform or "").strip().lower()
        if origin == target:
            continue
        location = ".".join(p for p in (tbl.physical_database, tbl.physical_schema) if p)
        advisories.append(
            LedgerAdvisory(
                code=PHYSICAL_LOCATION_OTHER_PLATFORM,
                object_id=tbl.table_id,
                source_name=tbl.source_name,
                column="",
                detail=(
                    f"Source location '{location}' was recorded for platform '{origin or 'unknown'}', not "
                    f"'{target}'; the table is resolved in the target's configured database/catalog and schema."
                ),
            )
        )
    return tuple(advisories)


class DropLedger(BaseModel):
    """Structured audit report of every source construct not deployed as SQL, plus advisories."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: Tuple[DropEntry, ...] = Field(default_factory=tuple)
    advisories: Tuple[LedgerAdvisory, ...] = Field(default_factory=tuple)

    @property
    def unresolved_entries(self) -> Tuple[DropEntry, ...]:
        return tuple(e for e in self.entries if e.disposition == "unresolved")

    @property
    def excluded_entries(self) -> Tuple[DropEntry, ...]:
        return tuple(e for e in self.entries if e.disposition == "excluded_by_design")

    @classmethod
    def from_model(
        cls, model: SIRModel, extra: List[DropEntry] | None = None, target_platform: Optional[str] = None
    ) -> "DropLedger":
        """``target_platform`` (the DATA target plugin id) adds physical-location provenance advisories."""
        collected: List[DropEntry] = list(extra or [])
        collected.extend(DropEntry(**issue.model_dump()) for issue in model.extraction_issues)
        for policy in model.security_policies:
            collected.append(
                DropEntry(
                    object_type="security_policy",
                    object_id=f"{policy.role_name}:{policy.table_id}",
                    source_name=policy.role_name,
                    disposition="unresolved",
                    reason_code="rls_not_migrated",
                    reason_detail=(
                        f"Row-level security role '{policy.role_name}' on table '{policy.table_id}' is not deployed "
                        f"to the target; re-implement it with warehouse row access policies. {policy.description}"
                    ).strip(),
                )
            )
        for table in model.tables:
            if table.kind.value == "field_parameter":
                collected.append(
                    DropEntry(
                        object_type="table",
                        object_id=table.table_id,
                        source_name=table.source_name,
                        disposition="excluded_by_design",
                        reason_code="field_parameter_slicer",
                        reason_detail="UI slicer field-parameter table is presentation-only.",
                        raw_formula=table.sql_definition or "",
                    )
                )
        for metric in model.metrics:
            if isinstance(metric.expr, ExcludedByDesign):
                collected.append(
                    DropEntry(
                        object_type="metric",
                        object_id=metric.metric_id,
                        source_name=metric.source_name,
                        disposition="excluded_by_design",
                        reason_code=metric.expr.category.value,
                        reason_detail=metric.expr.reason,
                        raw_formula=metric.expr.raw_formula or metric.source_formula,
                    )
                )
            elif isinstance(metric.expr, UnresolvedExpr):
                collected.append(
                    DropEntry(
                        object_type="metric",
                        object_id=metric.metric_id,
                        source_name=metric.source_name,
                        disposition="unresolved",
                        reason_code=metric.expr.reason_code,
                        reason_detail=metric.expr.reason_detail,
                        raw_formula=metric.expr.raw_formula or metric.source_formula,
                    )
                )
        advisories = (*calculate_filter_advisories(model), *semi_additive_advisories(model))
        if target_platform:
            advisories = (*advisories, *physical_location_advisories(model, target_platform))
        return cls(entries=tuple(collected), advisories=advisories)


def _iter_unresolved_metric_entries(drop_ledger: Union[str, Mapping[str, Any], "DropLedger", None]) -> Iterator[Mapping[str, Any]]:
    if not drop_ledger:
        return
    data: Any = drop_ledger
    if isinstance(drop_ledger, str):
        try:
            data = json.loads(drop_ledger)
        except Exception:
            return
    elif isinstance(drop_ledger, DropLedger):
        data = drop_ledger.model_dump(mode="json")
    if not isinstance(data, Mapping):
        return
    for entry in data.get("entries") or ():
        if isinstance(entry, Mapping) and entry.get("object_type") == "metric" and entry.get("disposition") == "unresolved":
            yield entry


def unresolved_metric_ids(drop_ledger: Union[str, Mapping[str, Any], "DropLedger", None]) -> Set[str]:
    """Return metric object_ids whose DropLedger disposition is 'unresolved'."""
    return {str(e["object_id"]) for e in _iter_unresolved_metric_entries(drop_ledger) if e.get("object_id")}


def unresolved_metric_names(drop_ledger: Union[str, Mapping[str, Any], "DropLedger", None]) -> Set[str]:
    """Return metric source_names whose DropLedger disposition is 'unresolved'."""
    return {str(e["source_name"]) for e in _iter_unresolved_metric_entries(drop_ledger) if e.get("source_name")}

