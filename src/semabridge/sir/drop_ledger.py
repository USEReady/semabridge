"""Explicit Loss & Exclusion Ledger (DropLedger) — Zero Silent Data Loss."""

from __future__ import annotations

from typing import List, Literal as PyLiteral, Tuple

from pydantic import BaseModel, ConfigDict, Field

from semabridge.sir.graph import SIRModel
from semabridge.sir.metrics import ExcludedByDesign, UnresolvedExpr


class DropEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    object_type: PyLiteral["metric", "calculated_column", "table", "join", "security_policy"]
    object_id: str
    source_name: str
    disposition: PyLiteral["excluded_by_design", "unresolved"]
    reason_code: str
    reason_detail: str
    raw_formula: str = ""


class DropLedger(BaseModel):
    """Structured audit report of every source construct not deployed as SQL."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: Tuple[DropEntry, ...] = Field(default_factory=tuple)

    @property
    def unresolved_entries(self) -> Tuple[DropEntry, ...]:
        return tuple(e for e in self.entries if e.disposition == "unresolved")

    @property
    def excluded_entries(self) -> Tuple[DropEntry, ...]:
        return tuple(e for e in self.entries if e.disposition == "excluded_by_design")

    @classmethod
    def from_model(cls, model: SIRModel, extra: List[DropEntry] | None = None) -> "DropLedger":
        collected: List[DropEntry] = list(extra or [])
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
        return cls(entries=tuple(collected))

