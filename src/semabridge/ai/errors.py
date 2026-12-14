"""Typed Ask AI errors. Backends and the service raise these; the API maps each
type to one HTTP response (``ai_router``). Messages are safe to show users:
they never carry tokens, ids from other users, or raw platform payloads."""

from __future__ import annotations


class AskAiError(Exception):
    code = "ask_ai_error"
    http_status = 400

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message or self.__class__.__name__)
        if code:
            self.code = code

    @property
    def message(self) -> str:
        return str(self.args[0]) if self.args else ""


class CapabilityNotSupported(AskAiError):
    """The platform does not offer this action (e.g. follow-ups, certify)."""

    code = "not_available_for_platform"
    http_status = 409

    def __init__(self, capability: str, message: str = "") -> None:
        super().__init__(message or f"{capability.replace('_', ' ')} is not available here")
        self.capability = capability


class FeatureNotSupported(AskAiError):
    """Check 1: SemaBridge has not implemented Ask AI for this target."""

    code = "feature_not_available_for_target"
    http_status = 409


class AskAiNotEnabled(AskAiError):
    """Check 2: Ask AI is off in this project's settings."""

    code = "ask_ai_not_enabled_for_project"
    http_status = 403


class AccessDenied(AskAiError):
    """Check 3: the user is not on the project's Ask AI allowed-users list."""

    code = "ask_ai_not_enabled_for_user"
    http_status = 403


class ScopeMismatch(AskAiError):
    """A conversation token that is invalid, expired, or not this caller's."""

    code = "conversation_not_yours"
    http_status = 403


class TargetNotReady(AskAiError):
    """E.g. no Genie space exists yet for the chosen model."""

    code = "target_not_ready"
    http_status = 409


class UpstreamUnavailable(AskAiError):
    """The platform could not be reached or answered with an error."""

    code = "platform_unavailable"
    http_status = 502
