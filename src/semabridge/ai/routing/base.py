"""Where routing terms come from (Strategy).

Each Power BI model of a project is one routing candidate with two sets of
terms: strong (measure / metric names, display names, synonyms) and weak
(field / concept terms). A platform supplies its own term source; the matcher
(``matcher.choose_target``) is shared."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import FrozenSet, List

from semabridge.ai.analyst.base import AskTarget


@dataclass(frozen=True)
class RoutingCandidate:
    target: AskTarget
    strong_terms: FrozenSet[str] = field(default_factory=frozenset)
    weak_terms: FrozenSet[str] = field(default_factory=frozenset)


class RoutingTermSource(ABC):
    @abstractmethod
    def candidates(self, project_id: str) -> List[RoutingCandidate]:
        """One candidate per model that can answer questions, in a stable order."""
