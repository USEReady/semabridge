"""Base contract and result structures for Cross-Platform Parity Engines."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class EngineResult:
    """Result of metric compilation and execution on a single engine."""

    platform: str  # snowflake | databricks | fabric | mock
    query_text: str  # The compiled query shown to the user
    status: str  # SUCCESS | NO_VALUE | EXECUTION_FAILED | NOT_CONFIGURED | SKIPPED
    value: Optional[Decimal] = None  # Normalized Decimal (4 places) or None
    raw_value: Optional[Any] = None
    execution_ms: float = 0.0
    error: Optional[str] = None
    columns: List[str] = field(default_factory=list)
    rows: List[Any] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "platform": self.platform,
            "query_text": self.query_text,
            "status": self.status,
            "value": str(self.value) if self.value is not None else None,
            "raw_value": self.raw_value,
            "execution_ms": round(self.execution_ms, 2),
            "error": self.error,
            "columns": self.columns,
            "row_count": len(self.rows),
        }


@dataclass
class ParityResult:
    """Overall cross-platform parity verdict and per-engine results."""

    metric_name: str
    mode: str  # "live" | "mock"
    tolerance_pct: float  # The threshold actually applied
    verdict: str  # PASS | FAIL | NOT_COMPARABLE
    compared_count: int  # Number of engines that produced a valid numeric value
    results: List[EngineResult] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "metric_name": self.metric_name,
            "mode": self.mode,
            "tolerance_pct": self.tolerance_pct,
            "verdict": self.verdict,
            "compared_count": self.compared_count,
            "results": [r.to_dict() for r in self.results],
        }


def classify_executed_value(
    platform: str,
    query_text: str,
    rows: List[Any],
    raw_value: Any,
    norm_value: Optional[Decimal],
    execution_ms: float,
    columns: List[str],
) -> EngineResult:
    """Classify an executed query result into SUCCESS or NO_VALUE with a specific reason."""
    if norm_value is not None:
        return EngineResult(
            platform=platform,
            query_text=query_text,
            status="SUCCESS",
            value=norm_value,
            raw_value=raw_value,
            execution_ms=execution_ms,
            error=None,
            columns=columns,
            rows=rows,
        )
    if not rows:
        reason = f"{platform}: query executed but returned 0 rows."
    elif raw_value is None:
        reason = f"{platform}: query executed but returned NULL."
    else:
        reason = f"{platform}: query executed but returned non-numeric value ({raw_value!r})."
    return EngineResult(
        platform=platform,
        query_text=query_text,
        status="NO_VALUE",
        value=None,
        raw_value=raw_value,
        execution_ms=execution_ms,
        error=reason,
        columns=columns,
        rows=rows,
    )


class ParityEngineAdapter(ABC):
    """Abstract contract for engine-specific parity compilation and execution."""

    platform: str

    @abstractmethod
    def compile(
        self,
        view: str,
        metric: str,
        filters: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Compile the engine-specific query text for the metric and view."""
        ...

    @abstractmethod
    def run(
        self,
        project_id: str,
        view: str,
        metric: str,
        filters: Optional[Dict[str, Any]] = None,
        timeout: int = 60,
        owner_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        custom_query: Optional[str] = None,
    ) -> EngineResult:
        """Execute the metric query against the platform and return standardized EngineResult."""
        ...

    @abstractmethod
    def is_configured(
        self,
        project_id: str,
        owner_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """Check if project has necessary credentials/pointers for this platform.
        
        Returns (True, '') if configured, or (False, reason) if not.
        """
        ...
