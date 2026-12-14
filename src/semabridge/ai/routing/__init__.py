"""Model routing for Ask AI: term sources (per platform) and the shared matcher."""

from semabridge.ai.routing.base import RoutingCandidate, RoutingTermSource
from semabridge.ai.routing.matcher import choose_target, norm_terms, norm_text

__all__ = ["RoutingCandidate", "RoutingTermSource", "choose_target", "norm_terms", "norm_text"]
