"""One platform's matching set of Ask AI pieces (Abstract Factory).

A platform builds its backend and its routing term source for a project. They
always come as a set, so a Databricks backend is never paired with another
platform's term source. Concrete platforms live in their own target package
and are registered once, at startup, by the composition root
(``semabridge.api.ai_wiring``) -- ``semabridge.ai`` never imports them."""

from __future__ import annotations

from abc import ABC, abstractmethod

from semabridge.ai.analyst.base import AnalystBackend, Capabilities
from semabridge.ai.routing.base import RoutingTermSource


class AiPlatform(ABC):
    #: the stored project target type this platform serves, e.g. "databricks"
    name: str = ""

    @property
    @abstractmethod
    def capabilities(self) -> Capabilities:
        """The same as its backends' capabilities, known without a connection."""

    @abstractmethod
    def analyst(self, project_id: str) -> AnalystBackend: ...

    @abstractmethod
    def term_source(self, project_id: str) -> RoutingTermSource: ...

    def truth_kit(self, project_id: str):
        """The platform's BI-Truth runner and case source for a project
        (``semabridge.ai.bi_truth.base.TruthKit``), or None when the platform has
        none. Availability is decided by TargetFeatures.bi_truth, never by a
        project's Ask AI switch."""
        return None
