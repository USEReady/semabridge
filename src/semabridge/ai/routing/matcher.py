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


def _claims(text: str, candidates: List[RoutingCandidate]) -> List[Tuple[str, Dict[int, int]]]:
    """The terms the question names, LONGEST FIRST, each word used by one term only:
    [(term, {candidate index: rank})]. "sales amount" is claimed before "sales", so a
    shorter term of another model is never found inside a longer one."""
    owners: Dict[str, Dict[int, int]] = {}
    for i, cand in enumerate(candidates):
        for rank, terms in ((2, cand.strong_terms), (1, cand.weak_terms)):
            for term in terms:
                owners.setdefault(term, {})
                owners[term][i] = max(owners[term].get(i, 0), rank)
    out: List[Tuple[str, Dict[int, int]]] = []
    masked = text
    for term in sorted(owners, key=lambda t: (-len(t.split()), t)):
        needle = f" {term} "
        while needle in masked:
            out.append((term, owners[term]))
            masked = masked.replace(needle, " | ", 1)        # "|" is never part of a normalised word
    return out


def model_mismatch(question: str, candidates: List[RoutingCandidate], model_key: str) -> Optional[NeedsChoice]:
    """The user chose ``model_key`` (multi-pbix projects): a NeedsChoice when the question
    clearly names a MEASURE of another model -- only of others ("this looks like a question for
    X"), or of the chosen model and others ("the models are separate"). None otherwise, also
    when unsure: then the question goes to the chosen model as asked."""
    if len(candidates) < 2:
        return None
    chosen = next((c for c in candidates if c.target.model_key == model_key), None)
    if chosen is None:
        return None
    text = norm_text(question)
    ci = candidates.index(chosen)
    claimed = _claims(text, candidates)
    # a name the chosen model also has (as a measure or a field) is no reason to ask
    mine = next((t for t, owners in claimed if owners.get(ci) == 2), None)
    found: Dict[int, str] = {}
    for term, owners in claimed:
        if ci in owners:
            continue
        for j, rank in sorted(owners.items()):
            if rank == 2 and j not in found:
                found[j] = term
    if not found:
        return None
    others = [(candidates[j], term) for j, term in sorted(found.items())]
    names = "; ".join(f"'{term}' in {c.target.display_name}" for c, term in others)
    if mine is not None:
        return NeedsChoice(
            message=(f"This question names measures of separate models ('{mine}' in "
                     f"{chosen.target.display_name}; {names}). The models are independent and can't be combined: "
                     "ask each one on its own. Which model should answer?"),
            options=(chosen.target, *(c.target for c, _ in others)))
    return NeedsChoice(
        message=(f"This looks like a question for another model ({names}), not for "
                 f"{chosen.target.display_name}. Which model should answer?"),
        options=(*(c.target for c, _ in others), chosen.target))
