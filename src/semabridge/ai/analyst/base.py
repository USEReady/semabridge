"""What every Ask AI backend speaks: requests, answers and capabilities.

A backend (Genie today; others later) turns a question about one Power BI model
into an answer. Callers only ever see these platform-neutral value objects:
raw platform responses stay inside the backend's adapter.

Answers form a closed family -- ``Pending``, ``Completed``, ``NeedsChoice``,
``Refused`` -- so callers never ask which backend produced them. What a
platform cannot do is declared up front in ``Capabilities``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Tuple, Union

from semabridge.ai.errors import CapabilityNotSupported


@dataclass(frozen=True)
class Capabilities:
    """What a backend supports. The UI shows actions from these flags and the
    server refuses the actions they rule out."""

    async_answers: bool = False      # answers may come back Pending and need polling
    follow_ups: bool = False         # a conversation can be continued
    run_sql: bool = False            # SemaBridge may (re)run the answer's SQL
    certify: bool = False            # "Save verified query" is allowed
    local_draft: bool = False        # an offline draft from the local engine is allowed

    def as_dict(self) -> dict:
        return {"async_answers": self.async_answers, "follow_ups": self.follow_ups, "run_sql": self.run_sql,
                "certify": self.certify, "local_draft": self.local_draft}


@dataclass(frozen=True)
class AskTarget:
    """The Power BI model (pbix) routing chose for a question."""

    project_id: str
    model_key: str                   # "" for a single-model project
    display_name: str


@dataclass(frozen=True)
class AnalystRequest:
    question: str
    target: AskTarget
    user_id: Optional[str]


@dataclass(frozen=True)
class ConversationHandle:
    """A backend's own ids for one conversation turn. Opaque to callers: it only
    leaves the server inside a signed token (see ``semabridge.ai.scope``)."""

    backend: str
    ids: Mapping[str, str] = field(default_factory=dict)

    def get(self, key: str) -> str:
        return str(self.ids.get(key) or "")


@dataclass(frozen=True)
class ResultTable:
    columns: Tuple[str, ...]
    rows: Tuple[Tuple[Any, ...], ...]     # JSON-safe values only
    truncated: bool = False
    row_count: Optional[int] = None       # total rows the platform reported, when known


@dataclass(frozen=True)
class Pending:
    handle: ConversationHandle
    status: str                           # the platform's state, e.g. "EXECUTING_QUERY"


@dataclass(frozen=True)
class Completed:
    handle: Optional[ConversationHandle]
    text: Optional[str] = None
    sql: Optional[str] = None
    sql_description: Optional[str] = None
    result: Optional[ResultTable] = None
    note: Optional[str] = None            # e.g. "the query result has expired"


@dataclass(frozen=True)
class NeedsChoice:
    """Routing found no single model: the user picks one."""

    message: str
    options: Tuple[AskTarget, ...]


@dataclass(frozen=True)
class Refused:
    reason_code: str
    message: str
    handle: Optional[ConversationHandle] = None


AnalystAnswer = Union[Pending, Completed, NeedsChoice, Refused]


class AnalystBackend(ABC):
    """One platform's question-answering service (Strategy).

    ``follow_up`` and ``poll`` refuse by default; a backend that supports them
    overrides them AND says so in ``capabilities``. The service checks the
    capabilities first, so these raises are only a safety net."""

    name: str = ""

    @property
    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    @abstractmethod
    def ask(self, req: AnalystRequest) -> AnalystAnswer: ...

    def binding(self, target: AskTarget) -> Mapping[str, str]:
        """Facts a conversation is bound to, e.g. workspace, space and execution
        identity. A conversation token is accepted only while these still match,
        so changed settings or credentials end old conversations."""
        return {}

    def follow_up(self, req: AnalystRequest, handle: ConversationHandle) -> AnalystAnswer:
        raise CapabilityNotSupported("follow_up")

    def poll(self, handle: ConversationHandle) -> AnalystAnswer:
        raise CapabilityNotSupported("poll")
