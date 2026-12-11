"""Deployed metric views of one Power BI model -> a Genie space definition.
Pure and deterministic: same input, same JSON. UNCONFIRMED until the probe.

``serialized_space`` follows the documented version-2 format: ids are 32
lowercase hex characters (derived from stable keys, so they do not change
between syncs), arrays are pre-sorted, at most one text instruction, at most 50
data sources. Metric views are listed as data sources by their full name;
Genie reads their display names, synonyms and comments from the views
themselves, so they are not repeated here.

What goes in: verified views (see ``deployed_views``). Views whose data comes
partly or wholly from SemaBridge's empty placeholder tables (readiness other
than "real") are left out unless ``include_incomplete`` is set; then the
instruction says so. Measures the planner marked approximate are named in the
instruction.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from semabridge.target_backends.databricks.deployed_views import DeployedModel, DeployedView

SPACE_VERSION = 2
MAX_DATA_SOURCES = 50
MAX_SAMPLE_QUESTIONS = 5
TITLE_PREFIX = "SemaBridge"


def stable_id(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(("semabridge-genie",) + parts).encode("utf-8")).hexdigest()[:32]


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def checksum(obj: Any) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SpaceSpec:
    title: str
    description: str
    serialized_space: Dict[str, Any]
    included: Tuple[str, ...]                       # view fqns
    left_out: Tuple[Dict[str, str], ...]           # {"fqn", "reason"}
    approximate: Tuple[str, ...]                   # "view.measure"
    labels_unknown: Tuple[str, ...] = ()           # views whose approximate measures cannot be labelled
    label: str = ""                                # the model's name part of the title (kept once created)
    dictionary: Optional[Dict[str, Any]] = None    # the ontology report (sent / held) when the switch is on

    @property
    def checksum(self) -> str:
        """What SemaBridge sends: title, description and definition."""
        return checksum({"title": self.title, "description": self.description, "space": self.serialized_space})

    def as_dict(self) -> Dict[str, Any]:
        return {"title": self.title, "description": self.description, "serialized_space": self.serialized_space,
                "included": list(self.included), "left_out": [dict(x) for x in self.left_out],
                "approximate": list(self.approximate), "labels_unknown": list(self.labels_unknown),
                "dictionary": self.dictionary, "checksum": self.checksum}


@dataclass
class BuildOptions:
    model_label: str
    include_incomplete: bool = False
    extra_instruction: Optional[str] = None
    max_data_sources: int = MAX_DATA_SOURCES
    notes: List[str] = field(default_factory=list)
    # "<catalog>.<schema>" the model's views live in: part of the title, so models that
    # share a name but are deployed to different places get different spaces' titles
    location: str = ""
    # Ontology (behind the project's switch): certified example queries [{"question", "sql"}]
    # and the report shown in the preview. Empty: the space is exactly as before.
    example_sqls: List[Dict[str, str]] = field(default_factory=list)
    dictionary_report: Optional[Dict[str, Any]] = None
    business_questions: bool = False     # sample questions from business measures and fields (switch on)


def _view_line(v: DeployedView) -> str:
    measures = ", ".join(m.display_name for m in v.measures[:12])
    more = f" (+{len(v.measures) - 12} more)" if len(v.measures) > 12 else ""
    line = f"- {v.fqn}: {v.comment.strip() or 'metric view'}"
    if measures:
        line += f" Measures: {measures}{more}."
    return line


_GENERATED = re.compile(r"^(sum|avg|average|min|max|count|distinct_count)_of_", re.IGNORECASE)
_TECHNICAL = re.compile(r"(^|[\s_])(id|key|seq|sk|guid|uuid)$", re.IGNORECASE)


def _business(items, technical) -> list:
    """Items people ask about first: not generated aggregates / technical keys."""
    good = [i for i in items if not technical(i)]
    return good or list(items)


def _sample_questions(views: List[DeployedView], business: bool = False) -> List[str]:
    out: List[str] = []
    for v in views:
        if not v.measures:
            continue
        measures, fields_ = list(v.measures), list(v.fields)
        if business:
            approx = set(v.approximate or ())
            measures = _business(measures, lambda i: bool(_GENERATED.match(i.name)) or i.name in approx)
            fields_ = _business(fields_, lambda i: bool(_TECHNICAL.search(i.name)))
        m = measures[0].display_name
        f = fields_[0].display_name if fields_ else None
        out.append(f"What is {m} by {f}?" if f else f"What is {m}?")
        if len(out) >= MAX_SAMPLE_QUESTIONS:
            break
    return out


def build_space(model: DeployedModel, opts: BuildOptions) -> SpaceSpec:
    left_out: List[Dict[str, str]] = [dict(x) for x in model.left_out]
    chosen: List[DeployedView] = []
    for v in sorted(model.views, key=lambda x: x.fqn):
        if v.readiness != "real" and not opts.include_incomplete:
            left_out.append({"fqn": v.fqn, "code": "incomplete",
                             "reason": "it reads SemaBridge placeholder (empty) tables; include "
                                       "incomplete views to add it"})
            continue
        if len(chosen) >= opts.max_data_sources:
            left_out.append({"fqn": v.fqn, "code": "space_limit",
                             "reason": f"a Genie space holds at most {opts.max_data_sources} views"})
            continue
        chosen.append(v)

    approximate: List[str] = []
    unknown: List[str] = []
    for v in chosen:
        if v.approximate is None:
            unknown.append(v.fqn)
        else:
            approximate.extend(f"{v.view}.{m}" for m in v.approximate)

    lines = [f"These metric views come from the Power BI model '{opts.model_label}', converted by SemaBridge. "
             "Each view covers one fact table or grain: choose the view whose measures answer the question. "
             "Use the measures as defined; do not re-implement them from the source tables."]
    lines += [_view_line(v) for v in chosen]
    incomplete = [v.fqn for v in chosen if v.readiness != "real"]
    if incomplete:
        lines.append("INCOMPLETE views (they read empty placeholder tables; their results are not real data): "
                     + ", ".join(incomplete) + ". Say so in every answer that uses them.")
    if approximate:
        lines.append("Approximate measures (close to, but not exactly, the Power BI definition): "
                     + ", ".join(sorted(approximate)) + ". Mention this when you use them.")
    custom = sorted(f"{v.view}.{m}" for v in chosen for m in (v.custom or ()))
    if custom:
        lines.append("Measures written by hand (not translated by SemaBridge; not verified against Power BI): "
                     + ", ".join(custom) + ". Mention this when you use them.")
    if opts.extra_instruction and opts.extra_instruction.strip():
        lines.append(opts.extra_instruction.strip())
    instruction = "\n".join(lines)

    space: Dict[str, Any] = {"version": SPACE_VERSION}
    questions = _sample_questions(chosen, business=opts.business_questions)
    if questions:
        space["config"] = {"sample_questions": sorted(
            ({"id": stable_id("question", q), "question": [q]} for q in questions), key=lambda x: x["id"])}
    space["data_sources"] = {"tables": [{"identifier": v.fqn} for v in sorted(chosen, key=lambda x: x.fqn)]}
    space["instructions"] = {"text_instructions": [
        {"id": stable_id("instruction", model.project_id, model.model_key), "content": [instruction]}]}
    if opts.example_sqls:
        # UNCONFIRMED field shape until the Genie probe (behind the project's switch).
        space["instructions"]["example_question_sqls"] = sorted(
            ({"id": stable_id("example", e["question"]), "question": [e["question"]], "sql": [e["sql"]]}
             for e in opts.example_sqls), key=lambda x: x["id"])

    label = opts.model_label.strip() or "Model"
    location = (opts.location or "").strip()
    return SpaceSpec(
        title=(f"{TITLE_PREFIX}: {label} ({location})" if location else f"{TITLE_PREFIX}: {label}")[:255],
        description=(f"Metric views of the Power BI model '{label}' (project {model.project_id}), kept in sync by "
                     "SemaBridge. Edits made here are detected and not overwritten.")[:1000],
        serialized_space=space, included=tuple(v.fqn for v in chosen), left_out=tuple(left_out),
        approximate=tuple(sorted(approximate)), labels_unknown=tuple(unknown), label=label,
        dictionary=opts.dictionary_report)
