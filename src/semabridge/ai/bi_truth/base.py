"""BI-Truth interfaces and value types (platform-neutral)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# Outcomes of one comparison
PASS, FAIL, ERROR, INCONCLUSIVE = "pass", "fail", "error", "inconclusive"
# Why an AI comparison did not run
NOT_PERMITTED, NO_SPACE, NOT_IN_SPACE, NOT_RUN = "not_permitted", "no_space", "not_in_space", "not_run"


@dataclass
class TableResult:
    """Rows from one side (Power BI, the approved SQL, or the AI)."""

    columns: List[str] = field(default_factory=list)
    rows: List[Dict[str, Any]] = field(default_factory=list)
    truncated: bool = False
    error: Optional[str] = None
    query: str = ""


@dataclass
class AiAnswer:
    """One AI answer: answered | no_sql | refused | error | timeout."""

    status: str
    sql: str = ""
    text: str = ""
    result: Optional[TableResult] = None
    error: Optional[str] = None


@dataclass
class TableRef:
    """A model table and where its data lives on the target (for data-equivalence checks)."""

    dataset: str                     # the Power BI table name
    location: str                    # the target table, fully qualified
    kind: str = "real"               # real | placeholder


@dataclass
class TruthContext:
    """What one run of one model is tied to."""

    project_id: str
    model_key: str
    model_label: str = ""
    plan_revision: Optional[int] = None
    tables: List[TableRef] = field(default_factory=list)
    security: str = "unknown"        # none | present | unknown
    ai_space_id: Optional[str] = None
    ai_config_hash: Optional[str] = None
    ai_views: Optional[Tuple[str, ...]] = None   # views the AI space includes (None: unknown)
    source_fingerprint: Optional[str] = None
    measures_total: int = 0
    approximate_total: int = 0
    problems: List[str] = field(default_factory=list)


class ReferenceEngine(ABC):
    """Where the expected answer comes from: Power BI (Desktop), values a user
    entered from Power BI, or an approved baseline."""

    name: str = ""
    kind: str = ""                   # desktop | manual | baseline
    runs_queries: bool = True        # can run any DAX (e.g. the row counts for data equivalence)
    power_bi: bool = True            # the answer is Power BI's (else: regression only)

    @abstractmethod
    def status(self) -> Tuple[bool, str]:
        """(usable, detail) without running a question."""

    @abstractmethod
    def run(self, query: str) -> TableResult: ...

    def for_case(self, case: Dict[str, Any]) -> Optional[TableResult]:
        """The expected rows for one case; None when this source has nothing for it."""
        return self.run(str(case.get("expected_dax") or ""))

    def label_for(self, case: Dict[str, Any]) -> str:
        """How this case's expected answer is described in results."""
        return self.name


class PlatformRunner(ABC):
    """The platform under test: run approved SQL, ask its AI."""

    platform: str = ""
    ai_label: str = "AI"

    @abstractmethod
    def run_sql(self, sql: str) -> TableResult:
        """Run one approved, read-only statement."""

    @abstractmethod
    def ask(self, question: str, space_id: str) -> AiAnswer:
        """Ask the AI in a NEW conversation (independent of other questions)."""


class TruthCaseSource(ABC):
    """Builds a model's context and draft questions."""

    @abstractmethod
    def context(self, project_id: str, model_key: str) -> TruthContext: ...

    @abstractmethod
    def build_cases(self, ctx: TruthContext, limit: int = 60) -> List[Dict[str, Any]]:
        """Draft cases (dicts): question, expected SQL (target names), expected
        DAX (Power BI names), the view and measure, approximate details."""


@dataclass
class TruthKit:
    """A platform's matching runner and case source for one project."""

    runner: PlatformRunner
    source: TruthCaseSource
    #: makes every side comparable and storable before comparison (None: as before);
    #: Databricks uses ai.bi_truth.values.ValueNormalizer
    normalizer: Optional[Any] = None
