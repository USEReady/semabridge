"""Layer A — Model, Presentation, Join, Calendar, Security & Visual Lineage Graph."""

from __future__ import annotations

from types import MappingProxyType
from typing import Dict, List, Literal as PyLiteral, Mapping, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from semabridge.sir.metrics import ExcludedByDesign, MetricExpr, UnresolvedExpr, collect_lineage
from semabridge.sir.scalar import RowCalc, ScalarExpr
from semabridge.sir.types import (
    CrossFilterDirection,
    JoinCardinality,
    SIRDataType,
    SynonymOrigin,
    TableKind,
)


class _GraphBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SIRKpiGoal(_GraphBase):
    target_metric_id: Optional[str] = None
    target_value: Optional[float] = None
    status_low: Optional[float] = None
    status_high: Optional[float] = None


class SIRPresentation(_GraphBase):
    """Business presentation layer carried across BI <-> Data syncs."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    label: str = ""
    description: str = ""
    display_folder: str = ""
    format_string: str = ""
    is_hidden: bool = False
    business_owner: str = ""
    synonyms: Tuple[str, ...] = Field(default_factory=tuple)
    synonym_origins: Mapping[str, SynonymOrigin] = Field(default_factory=lambda: MappingProxyType({}))
    kpi_goal: Optional[SIRKpiGoal] = None

    @field_validator("synonym_origins", mode="after")
    @classmethod
    def _freeze_synonym_origins(cls, value: Mapping[str, SynonymOrigin]) -> Mapping[str, SynonymOrigin]:
        return value if isinstance(value, MappingProxyType) else MappingProxyType(dict(value))

    @field_serializer("synonym_origins")
    def _serialize_synonym_origins(self, value: Mapping[str, SynonymOrigin]) -> Dict[str, str]:
        return {k: v.value for k, v in value.items()}

    def merged_synonyms(self, extra_aliases: Tuple[str, ...] = ()) -> Tuple[str, ...]:
        seen: set[str] = {self.label.strip().casefold()} if self.label.strip() else set()
        ordered: list[str] = []
        for candidate in (*self.synonyms, *extra_aliases):
            clean = candidate.strip()
            if clean and clean.casefold() not in seen:
                seen.add(clean.casefold())
                ordered.append(clean)
        return tuple(ordered)


class SIRColumn(_GraphBase):
    column_id: str = Field(..., min_length=1)
    source_name: str = Field(..., min_length=1)  # the physical column read from the source table
    target_name: Optional[str] = None  # user-chosen field name in the deployed view; never the physical column
    data_type: SIRDataType = SIRDataType.STRING
    is_key: bool = False
    is_nullable: bool = True
    presentation: SIRPresentation = Field(default_factory=SIRPresentation)


class SIRHierarchyLevel(_GraphBase):
    level_id: str = Field(..., min_length=1)
    column_id: str = Field(..., min_length=1)
    label: str = ""


class SIRHierarchy(_GraphBase):
    hierarchy_id: str = Field(..., min_length=1)
    table_id: str = Field(..., min_length=1)
    label: str = ""
    levels: Tuple[SIRHierarchyLevel, ...] = Field(..., min_length=1)


class SIRTable(_GraphBase):
    table_id: str = Field(..., min_length=1)
    source_name: str = Field(..., min_length=1)
    kind: TableKind = TableKind.PHYSICAL
    physical_database: Optional[str] = None
    physical_schema: Optional[str] = None
    physical_table: Optional[str] = None
    # Platform the physical location was read from (e.g. "snowflake", "databricks", "sqlserver"); a target
    # uses physical_database/schema only when it matches its own platform. None = unknown provenance.
    physical_platform: Optional[str] = None
    sql_definition: Optional[str] = None
    columns: Tuple[SIRColumn, ...] = Field(default_factory=tuple)
    calculated_columns: Tuple[RowCalc, ...] = Field(default_factory=tuple)
    is_fact: bool = False
    presentation: SIRPresentation = Field(default_factory=SIRPresentation)

    def get_column(self, col_id: str) -> Optional[SIRColumn]:
        """Case-insensitive lookup by column_id, then source_name, then presentation label.

        The precedence keeps a lookup unambiguous when one column's display label equals another column's
        id or physical name (BI columns renamed to their physical source keep the BI name as label).
        """
        key = col_id.casefold()
        for name_of in (
            lambda c: c.column_id,
            lambda c: c.source_name,
            lambda c: c.presentation.label,
        ):
            match = next((col for col in self.columns if name_of(col).casefold() == key), None)
            if match is not None:
                return match
        return None


class SIRJoinKey(_GraphBase):
    from_column_id: str = Field(..., min_length=1)
    to_column_id: str = Field(..., min_length=1)


class SIRJoin(_GraphBase):
    join_id: str = Field(..., min_length=1)
    from_table_id: str = Field(..., min_length=1)
    to_table_id: str = Field(..., min_length=1)
    keys: Tuple[SIRJoinKey, ...] = Field(..., min_length=1)
    cardinality: JoinCardinality = JoinCardinality.MANY_TO_ONE
    cross_filter: CrossFilterDirection = CrossFilterDirection.SINGLE
    is_active: bool = True


class SIRCalendar(_GraphBase):
    calendar_id: str = Field(..., min_length=1)
    table_id: str = Field(..., min_length=1)
    date_column_id: str = Field(..., min_length=1)
    fiscal_year_end_month: int = Field(default=12, ge=1, le=12)


class SIRSecurityPolicy(_GraphBase):
    """Row-Level Security rule portable across Power BI RLS, Tableau & Warehouses."""

    role_name: str = Field(..., min_length=1)
    table_id: str = Field(..., min_length=1)
    predicate: ScalarExpr
    description: str = ""


class SIRVisualField(_GraphBase):
    table_id: Optional[str] = None
    field_id: str = Field(..., min_length=1)
    field_kind: str = "column"  # "column" | "metric"
    visual_alias: str = ""


class SIRVisualBinding(_GraphBase):
    """Downstream BI report/worksheet visual binding for Blast Radius & Synonyms."""

    report_name: str
    page_name: str
    visual_id: str
    visual_title: str = ""
    visual_type: str = "visual"
    fields: Tuple[SIRVisualField, ...] = Field(default_factory=tuple)


LossObjectType = PyLiteral[
    "metric",
    "calculated_column",
    "table",
    "join",
    "relationship",
    "perspective",
    "calculation_item",
    "security_policy",
    "security_role",
    "model",
]
LossDisposition = PyLiteral["excluded_by_design", "unresolved"]


class SIRExtractionIssue(_GraphBase):
    """A source construct the BI extractor could not carry into SIR (surfaced in the DropLedger)."""

    object_type: LossObjectType
    object_id: str
    source_name: str
    disposition: LossDisposition
    reason_code: str
    reason_detail: str
    raw_formula: str = ""


class SIRMetric(_GraphBase):
    metric_id: str = Field(..., min_length=1)
    source_name: str = Field(..., min_length=1)
    home_table_id: str = Field(..., min_length=1)
    expr: MetricExpr
    source_formula: str = ""
    certified: bool = False
    presentation: SIRPresentation = Field(default_factory=SIRPresentation)

    @property
    def is_deployable(self) -> bool:
        return not isinstance(self.expr, (ExcludedByDesign, UnresolvedExpr))


class SIRModel(_GraphBase):
    """Root canonical model connecting any BI endpoint and any Data endpoint."""

    model_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    source_kind: str = "unknown"
    tables: Tuple[SIRTable, ...] = Field(default_factory=tuple)
    joins: Tuple[SIRJoin, ...] = Field(default_factory=tuple)
    metrics: Tuple[SIRMetric, ...] = Field(default_factory=tuple)
    hierarchies: Tuple[SIRHierarchy, ...] = Field(default_factory=tuple)
    calendars: Tuple[SIRCalendar, ...] = Field(default_factory=tuple)
    security_policies: Tuple[SIRSecurityPolicy, ...] = Field(default_factory=tuple)
    visual_bindings: Tuple[SIRVisualBinding, ...] = Field(default_factory=tuple)
    extraction_issues: Tuple[SIRExtractionIssue, ...] = Field(default_factory=tuple)

    def table_map(self) -> Dict[str, SIRTable]:
        return {t.table_id: t for t in self.tables}

    def metric_map(self) -> Dict[str, SIRMetric]:
        return {m.metric_id: m for m in self.metrics}

    def join_map(self) -> Dict[str, SIRJoin]:
        return {j.join_id: j for j in self.joins}

    def topological_metrics(self) -> tuple[List[SIRMetric], List[Tuple[str, ...]]]:
        """Return metrics in dependency order plus any detected dependency cycles."""
        by_id = self.metric_map()
        deps: Dict[str, List[str]] = {}
        for m in self.metrics:
            ref_metrics, _, _, _ = collect_lineage(m.expr)
            deps[m.metric_id] = sorted(r for r in ref_metrics if r in by_id)

        visited: Dict[str, int] = {}  # 0=visiting, 1=done
        ordered: List[SIRMetric] = []
        cycles: List[Tuple[str, ...]] = []
        path: List[str] = []

        def _dfs(mid: str) -> None:
            state = visited.get(mid)
            if state == 1:
                return
            if state == 0:
                idx = path.index(mid)
                cycles.append((*path[idx:], mid))
                return
            visited[mid] = 0
            path.append(mid)
            for dep in deps.get(mid, ()):
                _dfs(dep)
            path.pop()
            visited[mid] = 1
            ordered.append(by_id[mid])

        for m in self.metrics:
            if m.metric_id not in visited:
                _dfs(m.metric_id)
        return ordered, cycles

    def with_propagated_deployability(self) -> "SIRModel":
        """Mark metrics that transitively depend on undeployable or cyclic metrics as UnresolvedExpr."""
        ordered, cycles = self.topological_metrics()
        cycle_ids = {mid for cyc in cycles for mid in cyc}
        undeployable: Dict[str, str] = {}
        rebuilt: Dict[str, SIRMetric] = {}

        for m in ordered:
            if m.metric_id in cycle_ids:
                reason = f"Participates in circular metric dependency."
                undeployable[m.metric_id] = reason
                rebuilt[m.metric_id] = m.model_copy(
                    update={
                        "expr": UnresolvedExpr(
                            source_dialect=self.source_kind,
                            raw_formula=m.source_formula,
                            reason_code="circular_metric_dependency",
                            reason_detail=reason,
                        )
                    }
                )
                continue
            if not m.is_deployable:
                undeployable[m.metric_id] = m.source_name
                rebuilt[m.metric_id] = m
                continue
            ref_metrics, _, _, _ = collect_lineage(m.expr)
            bad_deps = sorted(r for r in ref_metrics if r in undeployable or r not in self.metric_map())
            if bad_deps:
                undeployable[m.metric_id] = m.source_name
                rebuilt[m.metric_id] = m.model_copy(
                    update={
                        "expr": UnresolvedExpr(
                            source_dialect=self.source_kind,
                            raw_formula=m.source_formula,
                            reason_code="depends_on_undeployable_metric",
                            reason_detail=f"Depends on non-deployable upstream metric(s): {', '.join(bad_deps)}",
                            referenced_metrics=tuple(bad_deps),
                        )
                    }
                )
            else:
                rebuilt[m.metric_id] = m

        return self.model_copy(update={"metrics": tuple(rebuilt[m.metric_id] for m in self.metrics)})
