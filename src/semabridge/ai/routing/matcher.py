"""Choose the Power BI model that answers a question (pure: no I/O).

Same rules as Snowflake's ``route_scope_to_view`` (which is left unchanged):

* one candidate: it answers;
* otherwise the question is matched, as whole words, against each model's
  terms. A strong term (measure) beats a weak term (field); among the same
  rank the longer term (in words) wins;
* a tie across models, or no match at all, never guesses: the user picks.
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional, Tuple, Union

from semabridge.ai.analyst.base import AskTarget, NeedsChoice
from semabridge.ai.routing.base import RoutingCandidate


def norm_text(text: str) -> str:
    """Lowercase words (letters, digits, %), underscores as spaces, padded with
    spaces so whole-word matching is a substring test."""
    return " " + " ".join(re.findall(r"[a-z0-9%]+", str(text or "").replace("_", " ").casefold())) + " "


def norm_terms(values: Iterable[Optional[str]]) -> frozenset:
    out = set()
    for v in values:
        t = norm_text(v or "").strip()
        if t:
            out.add(t)
    return frozenset(out)


def _best_match(text: str, cand: RoutingCandidate) -> Optional[Tuple[int, int, str]]:
    best: Optional[Tuple[int, int, str]] = None
    for rank, terms in ((2, cand.strong_terms), (1, cand.weak_terms)):
        for term in terms:
            if f" {term} " in text:
                score = (rank, len(term.split()), term)
                if best is None or score[:2] > best[:2] or (score[:2] == best[:2] and term < best[2]):
                    best = score
    return best


def choose_target(question: str, candidates: List[RoutingCandidate]) -> Union[AskTarget, NeedsChoice]:
    if not candidates:
        return NeedsChoice(message="No deployed model of this project can answer questions yet.", options=())
    if len(candidates) == 1:
        return candidates[0].target
    text = norm_text(question)
    scored: Dict[int, Tuple[int, int, str]] = {}
    for i, cand in enumerate(candidates):
        hit = _best_match(text, cand)
        if hit is not None:
            scored[i] = hit
    if scored:
        top = max(v[:2] for v in scored.values())
        winners = [i for i, v in scored.items() if v[:2] == top]
        if len(winners) == 1:
            return candidates[winners[0]].target
        options = tuple(candidates[i].target for i in winners)
        found = ", ".join(sorted({scored[i][2] for i in winners}))
        return NeedsChoice(
            message=(f"'{found}' exists in {len(options)} models of this project: "
                     + "; ".join(o.display_name for o in options)
                     + ". Choose the model to ask, or name the measure more precisely."),
            options=options)
    return NeedsChoice(
        message=("This project has several models and the question did not name a measure or field of any of "
                 "them. Choose the model to ask: " + "; ".join(c.target.display_name for c in candidates) + "."),
        options=tuple(c.target for c in candidates))
