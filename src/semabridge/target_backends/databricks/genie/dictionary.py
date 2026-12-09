"""The model's dictionary (ontology) for its Genie space -- pure and deterministic.

* **Instructions:** the glossary's business rules for the deployed measures and the
  model's terms (concepts), as ADVISORY text for Genie: never enforced semantic or
  security rules, and the text says so. Descriptions and synonyms are not repeated:
  Genie reads them from the metric views themselves.
* **Contradictions:** a rule that describes a filter ("exclude test accounts") on a
  measure whose deployed definition has no filter is HELD, listed with the reason,
  and not sent. (A conservative text check: it can hold a rule that is fine; it never
  sends one that looks contradicting.)
* **Certified example queries:** only BI-Truth questions the user certified, whose
  executed SQL matched Power BI, with provenance. One is sent only while the measure's
  deployed definition is the one it was certified against, and only for views in the
  space; otherwise it is held ("needs re-check").
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

MAX_DICTIONARY_CHARS = 6000          # the dictionary part of the one text instruction
_FILTER_WORDS = re.compile(r"\b(exclud\w*|only|except|without|where|filter\w*|ignore\w*|omit\w*)\b", re.IGNORECASE)
_FILTER_IN_SQL = re.compile(r"\bFILTER\s*\(|\bWHERE\b|\bCASE\s+WHEN\b|\bIF\s*\(|\bIIF\s*\(", re.IGNORECASE)


@dataclass
class GenieDictionary:
    instruction: str = ""
    rules_sent: List[Dict[str, str]] = field(default_factory=list)
    rules_held: List[Dict[str, str]] = field(default_factory=list)
    terms_sent: List[str] = field(default_factory=list)
    examples: List[Dict[str, Any]] = field(default_factory=list)
    examples_held: List[Dict[str, str]] = field(default_factory=list)
    truncated: bool = False

    def report(self) -> Dict[str, Any]:
        """What the preview shows (sent and held, with reasons)."""
        return {"rules_sent": self.rules_sent, "rules_held": self.rules_held, "terms_sent": self.terms_sent,
                "examples": [{k: e[k] for k in ("question", "view", "measure_label", "certified_at", "plan_revision")
                              if k in e} for e in self.examples],
                "examples_held": self.examples_held, "truncated": self.truncated}


def _key(name: Any) -> str:
    return str(name or "").strip().casefold()


def own_domains(project_id: str, source_entry: Optional[str]) -> List[Any]:
    """ONLY this model's own dictionary (never another model's, the project's shared
    dictionaries or another project's). ``source_entry`` is the model's pbix as the
    saved settings name it (the caller maps the deploy key); unknown -> none."""
    if not source_entry:
        return []
    from semabridge.ontology.models import model_key
    from semabridge.ontology.review_databricks import own_model_domains

    return own_model_domains(project_id, model_key(source_entry))


def contradicts(rule: str, deployed_expression: Optional[str]) -> bool:
    """True when the rule describes a filter and the deployed definition has none."""
    if not _FILTER_WORDS.search(rule or ""):
        return False
    return not _FILTER_IN_SQL.search(deployed_expression or "")


def build_dictionary(domains: List[Any], deployed_measures: Dict[str, Tuple[str, str, Optional[str]]],
                     certified: List[Dict[str, Any]], *, views_in_space: List[str],
                     expression_at: Callable[[Optional[int], str, str], Optional[str]]) -> GenieDictionary:
    """``deployed_measures``: Power BI measure name (casefolded) -> (view, measure name,
    verified expression now). ``certified``: BI-Truth cases' certification records.
    ``expression_at(revision, view, measure)``: the measure's expression at a deployed
    revision (None when it can't be read)."""
    out = GenieDictionary()
    lines: List[str] = []
    for dom in domains:
        for m in getattr(dom, "metrics", None) or []:
            deployed = deployed_measures.get(_key(m.label or m.name)) or deployed_measures.get(_key(m.name))
            if deployed is None:
                continue                                         # not in the deployed views: nothing to say
            for rule in getattr(m, "business_rules", None) or []:
                rule = str(rule).strip()
                if not rule:
                    continue
                if contradicts(rule, deployed[2]):
                    out.rules_held.append({"item": m.label or m.name, "rule": rule,
                                           "reason": "it describes a filter the deployed definition does not have"})
                else:
                    out.rules_sent.append({"item": m.label or m.name, "rule": rule})
                    lines.append(f"- {m.label or m.name}: {rule}")
        for c in getattr(dom, "concepts", None) or []:
            text = (c.description or "").strip()
            rules = [str(r).strip() for r in (c.business_rules or []) if str(r).strip()]
            if not text and not rules:
                continue
            term = c.label or c.name
            out.terms_sent.append(term)
            lines.append(f"- Term '{term}': " + " ".join([text] + rules).strip())
    if lines:
        body = "\n".join(sorted(dict.fromkeys(lines)))
        if len(body) > MAX_DICTIONARY_CHARS:
            body = body[:MAX_DICTIONARY_CHARS].rsplit("\n", 1)[0]
            out.truncated = True
        out.instruction = ("Business notes from the model's glossary (ADVISORY: they explain intent; the metric "
                           "view definitions are authoritative and these notes are not security rules):\n" + body)

    in_space = {_key(v) for v in views_in_space}
    for cert in certified:
        q = str(cert.get("question") or "").strip()
        sql = str(cert.get("sql") or "").strip()
        view = str(cert.get("view") or "")
        view_short = view.rsplit(".", 1)[-1]
        if not q or not sql:
            continue
        if not any(v == _key(view) or v.endswith("." + _key(view_short)) for v in in_space):
            out.examples_held.append({"question": q, "reason": "its metric view is not in this space"})
            continue
        now = deployed_measures.get(_key(cert.get("measure_label")))
        then = expression_at(cert.get("plan_revision"), view_short, str(cert.get("measure") or ""))
        if now is None or then is None or then != (now[2] or ""):
            out.examples_held.append({"question": q, "reason": "needs re-check: the measure changed (or can't be "
                                                                "confirmed) since it was certified"})
            continue
        out.examples.append({**cert, "question": q, "sql": sql})
    out.examples.sort(key=lambda e: e["question"].casefold())
    return out
