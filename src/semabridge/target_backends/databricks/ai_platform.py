"""Databricks as an Ask AI platform: Genie answers, deployed views route.

* ``GenieAnalystBackend`` -- adapter from Genie conversations to Ask AI answers;
* ``PlanTermSource``      -- routing terms from the DEPLOYED, verified metric
  views of each Power BI model (no ontology needed);
* ``DatabricksAiPlatform`` -- the factory that builds both for a project.

Collaborators (connection, settings, deploy store) are passed in by the
composition root (``semabridge.api.ai_wiring``); nothing here reads globals or
API-layer code.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Any, Callable, List, Mapping, Optional

from semabridge.ai.analyst.base import (
    AnalystAnswer,
    AnalystBackend,
    AnalystRequest,
    AskTarget,
    Capabilities,
    ConversationHandle,
)
from semabridge.ai.errors import TargetNotReady, UpstreamUnavailable
from semabridge.ai.platforms.base import AiPlatform
from semabridge.ai.routing.base import RoutingCandidate, RoutingTermSource
from semabridge.ai.routing.matcher import norm_terms
from semabridge.target_backends.databricks.auth import DatabricksConnectionInfo
from semabridge.target_backends.databricks.genie import mapper
from semabridge.target_backends.databricks.genie.client import GenieApiError, GenieClient
from semabridge.target_backends.databricks.genie.conversation import GenieConversation
from semabridge.target_backends.databricks.genie.locator import GenieSpaceLocator

logger = logging.getLogger(__name__)

GENIE_CAPABILITIES = Capabilities(async_answers=True, follow_ups=True, run_sql=False, certify=False,
                                  local_draft=False)


def execution_identity(info: DatabricksConnectionInfo) -> str:
    """Who Genie runs as, without any secret: the auth type plus the client id,
    or a short fingerprint of the token. Changes when the credential changes."""
    if info.client_id:
        return f"{info.auth_type}:{info.client_id}"
    secret = info.token or ""
    return f"{info.auth_type}:{hashlib.sha256(secret.encode('utf-8')).hexdigest()[:16] if secret else 'none'}"


class GenieAnalystBackend(AnalystBackend):
    name = mapper.BACKEND

    def __init__(self, conversation: GenieConversation, locator: GenieSpaceLocator, *, workspace_host: str,
                 identity: str) -> None:
        self.conversation = conversation
        self.locator = locator
        self.workspace_host = workspace_host
        self.identity = identity

    @property
    def capabilities(self) -> Capabilities:
        return GENIE_CAPABILITIES

    def binding(self, target: AskTarget) -> Mapping[str, str]:
        return {"workspace": self.workspace_host, "identity": self.identity, "model_key": target.model_key,
                "space_id": self.locator.locate(target.project_id, target.model_key) or ""}

    def ask(self, req: AnalystRequest) -> AnalystAnswer:
        space_id = self._space(req.target)
        return self._call(lambda: self.conversation.start(space_id, req.question))

    def follow_up(self, req: AnalystRequest, handle: ConversationHandle) -> AnalystAnswer:
        self._same_space(req.target, handle)
        return self._call(lambda: self.conversation.follow_up(handle, req.question))

    def poll(self, handle: ConversationHandle) -> AnalystAnswer:
        return self._call(lambda: self.conversation.poll(handle))

    # --- internals -------------------------------------------------------------------------------

    def _space(self, target: AskTarget) -> str:
        space_id = self.locator.locate(target.project_id, target.model_key)
        if not space_id:
            raise TargetNotReady(f"No Genie space for the model '{target.display_name or target.model_key or 'Model'}"
                                 "' yet. Create it on the Databricks deploy screen, or enter a manual Genie space id "
                                 "in the project settings.")
        return space_id

    def _same_space(self, target: AskTarget, handle: ConversationHandle) -> None:
        if handle.get("space_id") != (self.locator.locate(target.project_id, target.model_key) or ""):
            raise TargetNotReady("This model's Genie space changed. Ask the question again.")

    @staticmethod
    def _call(fn: Callable[[], AnalystAnswer]) -> AnalystAnswer:
        try:
            return fn()
        except GenieApiError as exc:
            logger.warning("Genie call failed: %s", exc)
            raise UpstreamUnavailable(f"Genie could not answer: {exc}") from None


class PlanTermSource(RoutingTermSource):
    """One candidate per Power BI model with verified metric views. Strong terms:
    measure names, display names, synonyms; weak: the same for fields."""

    def __init__(self, models_for: Callable[[str], List[Any]],
                 label_for: Optional[Callable[[str, str], str]] = None) -> None:
        self._models_for = models_for
        #: the model's real name (pbix name) for display; its internal key otherwise
        self._label_for = label_for

    def _label(self, project_id: str, model: Any) -> str:
        if self._label_for is not None:
            try:
                return self._label_for(str(project_id), model.model_key) or model.display_name
            except Exception:
                pass
        return model.display_name

    def candidates(self, project_id: str) -> List[RoutingCandidate]:
        out: List[RoutingCandidate] = []
        for model in self._models_for(project_id):
            if not model.views:
                continue
            strong, weak = [], []
            for v in model.views:
                for m in v.measures:
                    strong += [m.name, m.display_name, *m.synonyms]
                for f in v.fields:
                    weak += [f.name, f.display_name, *f.synonyms]
            out.append(RoutingCandidate(
                target=AskTarget(project_id=str(project_id), model_key=model.model_key,
                                 display_name=self._label(project_id, model)),
                strong_terms=norm_terms(strong), weak_terms=norm_terms(weak)))
        return out


@dataclass
class DatabricksAiPlatform(AiPlatform):
    """Built once at startup by the composition root with these callables."""

    connection_for: Callable[[str], DatabricksConnectionInfo]
    space_overrides_for: Callable[[str], Mapping[str, str]]
    models_for: Callable[[str], List[Any]]
    store: Any
    client_factory: Optional[Callable[[DatabricksConnectionInfo], GenieClient]] = None
    # BI-Truth extras (optional; given by the composition root)
    fingerprint_for: Optional[Callable[[str, str], Optional[str]]] = None
    model_label_for: Optional[Callable[[str, str], str]] = None
    name: str = "databricks"

    @property
    def capabilities(self) -> Capabilities:
        return GENIE_CAPABILITIES

    def analyst(self, project_id: str) -> AnalystBackend:
        info = self.connection_for(project_id)
        client = (self.client_factory or GenieClient)(info)
        return GenieAnalystBackend(GenieConversation(client),
                                   GenieSpaceLocator(self.store, self.space_overrides_for(project_id)),
                                   workspace_host=info.host, identity=execution_identity(info))

    def term_source(self, project_id: str) -> RoutingTermSource:
        return PlanTermSource(self.models_for, self.model_label_for)

    def truth_kit(self, project_id: str):
        """BI-Truth for this project: a read-only SQL client and a Genie
        conversation on the project's connection, and deployed-view cases."""
        from semabridge.ai.bi_truth.base import TruthKit
        from semabridge.target_backends.databricks.bi_truth.cases import DeployedViewsCaseSource
        from semabridge.target_backends.databricks.bi_truth.runner import DatabricksTruthRunner
        from semabridge.target_backends.databricks.client import DatabricksSqlClient

        info = self.connection_for(project_id)
        client = (self.client_factory or GenieClient)(info)
        locator = GenieSpaceLocator(self.store, self.space_overrides_for(project_id))
        runner = DatabricksTruthRunner(DatabricksSqlClient(info, deadline_seconds=180),   # default READ guard
                                       GenieConversation(client))
        source = DeployedViewsCaseSource(self.store, space_locator=locator.locate,
                                         fingerprint_for=self.fingerprint_for, model_label_for=self.model_label_for)
        from semabridge.ai.bi_truth.values import ValueNormalizer

        return TruthKit(runner=runner, source=source, normalizer=ValueNormalizer())
