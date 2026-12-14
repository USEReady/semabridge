"""Ask AI on registered platforms (e.g. Databricks Genie): access, routing,
backend call and conversation scope. Knows no platform: everything
platform-specific comes from the registry.

Snowflake is not registered on this branch, so it never reaches this service:
its existing Ask AI path in ``ai_router`` is unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union

from semabridge.ai.access import AskAiAccess
from semabridge.ai.analyst.base import (
    AnalystAnswer,
    AnalystBackend,
    AnalystRequest,
    AskTarget,
    Capabilities,
    Completed,
    NeedsChoice,
    Pending,
    Refused,
)
from semabridge.ai.errors import CapabilityNotSupported, FeatureNotSupported, ScopeMismatch
from semabridge.ai.platforms.base import AiPlatform
from semabridge.ai.platforms.registry import PlatformRegistry
from semabridge.ai.routing.matcher import choose_target, model_mismatch
from semabridge.ai.scope import ConversationScope


@dataclass(frozen=True)
class AskResponse:
    answer: AnalystAnswer
    capabilities: Capabilities
    platform: str
    target: Optional[AskTarget] = None
    token: Optional[str] = None


class AskAiService:
    def __init__(self, registry: PlatformRegistry, access: AskAiAccess, scope: ConversationScope,
                 matcher=choose_target) -> None:
        self._registry = registry
        self._access = access
        self._scope = scope
        self._matcher = matcher

    # --- public ----------------------------------------------------------------------------------

    def is_registered(self, target_type: Optional[str]) -> bool:
        return self._registry.get(target_type) is not None

    def capabilities_for(self, target_type: Optional[str], project_id: str) -> Optional[Capabilities]:
        """The registered platform's capabilities, or None (unregistered: today's behaviour)."""
        platform = self._registry.get(target_type)
        return platform.capabilities if platform else None

    def models(self, target_type: Optional[str], project_id: str) -> List[Dict[str, str]]:
        """The project's models Ask AI can answer from ({model_key, display_name}), in order.
        A multi-pbix project shows them as a choice; every question then names its model."""
        platform = self._registry.get(target_type)
        if platform is None:
            return []
        return [{"model_key": c.target.model_key, "display_name": c.target.display_name or c.target.model_key}
                for c in platform.term_source(project_id).candidates(project_id)]

    def ask(self, *, user_id: Optional[str], project_id: str, target_type: str, question: str,
            model_key: Optional[str] = None, confirm_model: bool = False) -> AskResponse:
        platform = self._platform(target_type)
        self._access.require(target=platform.name, project_id=project_id, user_id=user_id)
        candidates = platform.term_source(project_id).candidates(project_id)
        if model_key is not None:
            chosen = next((c.target for c in candidates if c.target.model_key == model_key), None)
            if chosen is None:
                return AskResponse(answer=Refused("unknown_model", "That model has no verified deployment in this "
                                                  "project."), capabilities=platform.capabilities,
                                   platform=platform.name)
            target: Union[AskTarget, NeedsChoice] = chosen
            if not confirm_model:
                # multi-pbix: the question names another model's measure -> ask before sending it
                mismatch = model_mismatch(question, candidates, model_key)
                if mismatch is not None:
                    return AskResponse(answer=mismatch, capabilities=platform.capabilities, platform=platform.name)
        else:
            target = self._matcher(question, candidates)
        if isinstance(target, NeedsChoice):
            return AskResponse(answer=target, capabilities=platform.capabilities, platform=platform.name)
        backend = platform.analyst(project_id)
        answer = backend.ask(AnalystRequest(question=question, target=target, user_id=user_id))
        return self._wrap(answer, backend, platform, target, user_id)

    def poll(self, *, user_id: Optional[str], project_id: str, target_type: str, token: str) -> AskResponse:
        platform, backend, target, handle = self._resume(user_id, project_id, target_type, token, "async_answers",
                                                         "poll")
        return self._wrap(backend.poll(handle), backend, platform, target, user_id)

    def follow_up(self, *, user_id: Optional[str], project_id: str, target_type: str, token: str,
                  question: str) -> AskResponse:
        platform, backend, target, handle = self._resume(user_id, project_id, target_type, token, "follow_ups",
                                                         "follow_up")
        answer = backend.follow_up(AnalystRequest(question=question, target=target, user_id=user_id), handle)
        return self._wrap(answer, backend, platform, target, user_id)

    # --- internals -------------------------------------------------------------------------------

    def _platform(self, target_type: Optional[str]) -> AiPlatform:
        platform = self._registry.get(target_type)
        if platform is None:
            raise FeatureNotSupported(f"Ask AI through this service is not available for {target_type or 'this'} "
                                      "projects")
        return platform

    def _resume(self, user_id, project_id, target_type, token, capability, action):
        platform = self._platform(target_type)
        # Access is re-checked on every poll and follow-up, before the token is read.
        self._access.require(target=platform.name, project_id=project_id, user_id=user_id)
        if not getattr(platform.capabilities, capability):
            raise CapabilityNotSupported(action)
        backend = platform.analyst(project_id)
        claims = self._scope.verify(token, user_id=user_id, project_id=project_id)
        if claims.handle.backend != backend.name:
            raise ScopeMismatch("This conversation is not available to you. Ask the question again.")
        # the name travels in the signed token (looked up once, when the question was
        # asked); older tokens without it fall back to a lookup
        target = AskTarget(project_id=project_id, model_key=claims.model_key,
                           display_name=claims.model_name or self._model_name(platform, project_id, claims.model_key))
        if dict(backend.binding(target)) != dict(claims.binding):
            raise ScopeMismatch("The project's Ask AI settings or connection changed since this conversation "
                                "started. Ask the question again.")
        return platform, backend, target, claims.handle

    @staticmethod
    def _model_name(platform: AiPlatform, project_id: str, model_key: str) -> str:
        """The model's display name for a follow-up / poll (its key when it can't be read)."""
        try:
            for c in platform.term_source(project_id).candidates(project_id):
                if c.target.model_key == model_key:
                    return c.target.display_name or model_key or ""
        except Exception:
            pass
        return model_key or ""

    def _wrap(self, answer: AnalystAnswer, backend: AnalystBackend, platform: AiPlatform, target: AskTarget,
              user_id: Optional[str]) -> AskResponse:
        handle = getattr(answer, "handle", None)
        token = None
        if handle is not None:
            token = self._scope.issue(user_id=user_id, project_id=target.project_id, model_key=target.model_key,
                                      handle=handle, binding=backend.binding(target),
                                      model_name=target.display_name or "")
        return AskResponse(answer=answer, capabilities=backend.capabilities, platform=platform.name, target=target,
                           token=token)


def response_to_dict(resp: AskResponse) -> Dict[str, Any]:
    """JSON for the API. Never includes conversation ids: only the signed token."""
    a = resp.answer
    out: Dict[str, Any] = {"platform": resp.platform, "capabilities": resp.capabilities.as_dict(),
                           "token": resp.token}
    if resp.target is not None:
        out["model"] = {"model_key": resp.target.model_key, "display_name": resp.target.display_name}
    if isinstance(a, Pending):
        out.update(status="pending", platform_status=a.status)
    elif isinstance(a, Completed):
        out.update(status="completed", text=a.text, sql=a.sql, sql_description=a.sql_description, note=a.note)
        if a.result is not None:
            out["result"] = {"columns": list(a.result.columns), "rows": [list(r) for r in a.result.rows],
                             "truncated": a.result.truncated, "row_count": a.result.row_count}
    elif isinstance(a, NeedsChoice):
        out.update(status="needs_choice", message=a.message,
                   options=[{"model_key": o.model_key, "display_name": o.display_name} for o in a.options])
    elif isinstance(a, Refused):
        out.update(status="refused", reason_code=a.reason_code, message=a.message)
    return out
