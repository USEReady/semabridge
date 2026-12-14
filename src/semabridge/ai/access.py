"""Who may use platform Ask AI (e.g. Genie) on a project: three separate checks.

1. Platform support -- has SemaBridge implemented Ask AI for this target?
   (``TargetFeatures.live_query``; implementation support, not enablement)
2. Project enablement -- has this project switched Ask AI on? (off by default)
3. User allowed -- is the caller on the project's Ask AI allowed-users list?
   An empty list means nobody, the project owner included: project ownership
   and Ask AI authorization are separate.

Project access itself (owner or admin) is checked first by the API, exactly as
for every other Ask AI endpoint. All three checks run on every ask, poll and
follow-up, so a change takes effect at the next request.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, FrozenSet, Optional

from semabridge.ai.errors import AccessDenied, AskAiNotEnabled, FeatureNotSupported


@dataclass(frozen=True)
class AskAiSettings:
    """A project's Ask AI settings (stored in its target settings)."""

    enabled: bool = False
    users: FrozenSet[str] = field(default_factory=frozenset)
    #: manual space ids per model key ("" = single-model project), for testing
    #: before a space is deployed; they win over deploy records.
    space_overrides: Dict[str, str] = field(default_factory=dict)


class AskAiAccess:
    def __init__(self, *, supports: Callable[[str], bool], settings_for: Callable[[str], AskAiSettings],
                 auth_enabled: Callable[[], bool]) -> None:
        self._supports = supports
        self._settings_for = settings_for
        self._auth_enabled = auth_enabled

    def require(self, *, target: str, project_id: str, user_id: Optional[str]) -> AskAiSettings:
        # 1. platform support
        if not self._supports(target):
            raise FeatureNotSupported(f"Ask AI is not available for {target} projects yet")
        # 2. project enablement
        settings = self._settings_for(project_id)
        if not settings.enabled:
            raise AskAiNotEnabled("Ask AI is not enabled for this project. An owner or admin can turn it on in the "
                                  "project settings.")
        # 3. user allowed (separate from ownership; empty list = nobody)
        if not settings.users:
            raise AccessDenied("Ask AI is not enabled for you yet: the project's Ask AI allowed-users list is empty.")
        if self._auth_enabled():
            if not user_id or str(user_id) not in settings.users:
                raise AccessDenied("Ask AI is not enabled for you yet: you are not on this project's Ask AI "
                                   "allowed-users list.")
        # Auth disabled (single-user development mode): there is no user identity;
        # a non-empty list is still required, as an explicit opt-in.
        return settings
