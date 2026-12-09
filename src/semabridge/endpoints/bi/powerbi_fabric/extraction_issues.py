"""Visible record of Power BI constructs that could not be extracted faithfully into SIR."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List, Literal, Tuple

from semabridge.sir import SIRExtractionIssue, SIRModel

logger = logging.getLogger(__name__)

IssueObjectType = Literal[
    "model",
    "measure",
    "calculated_column",
    "relationship",
    "table",
    "calculation_item",
    "security_role",
    "perspective",
]
IssueDisposition = Literal["excluded_by_design", "unresolved"]


@dataclass(frozen=True)
class ExtractionIssue:
    object_type: IssueObjectType
    object_id: str
    source_name: str
    disposition: IssueDisposition
    reason_code: str
    reason_detail: str
    raw_formula: str = ""


@dataclass
class IssueLog:
    """Collects extraction issues; each one is also logged as a warning so it is never silent."""

    entries: List[ExtractionIssue] = field(default_factory=list)

    def add(
        self,
        object_type: IssueObjectType,
        object_id: str,
        source_name: str,
        reason_code: str,
        reason_detail: str,
        *,
        disposition: IssueDisposition = "unresolved",
        raw_formula: str = "",
    ) -> None:
        issue = ExtractionIssue(object_type, object_id, source_name, disposition, reason_code, reason_detail, raw_formula)
        self.entries.append(issue)
        logger.warning("Power BI extraction %s %s '%s': %s (%s)", disposition, object_type, source_name, reason_code, reason_detail)

    def freeze(self) -> Tuple[ExtractionIssue, ...]:
        return tuple(self.entries)


@dataclass(frozen=True)
class PowerBIExtraction:
    """SIR model plus every construct that was excluded or left unresolved during extraction."""

    model: SIRModel
    issues: Tuple[ExtractionIssue, ...]


def with_extraction_issues(model: SIRModel, issues: Tuple[ExtractionIssue, ...]) -> SIRModel:
    """Attach extraction issues to the model so the DropLedger lists them as visible losses."""
    if not issues:
        return model
    sir_issues = tuple(
        SIRExtractionIssue(
            object_type="metric" if i.object_type == "measure" else i.object_type,
            object_id=i.object_id,
            source_name=i.source_name,
            disposition=i.disposition,
            reason_code=i.reason_code,
            reason_detail=i.reason_detail,
            raw_formula=i.raw_formula,
        )
        for i in issues
    )
    return model.model_copy(update={"extraction_issues": (*model.extraction_issues, *sir_issues)})
