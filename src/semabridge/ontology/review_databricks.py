"""Wizard step 4 (Ontology Review) for DATABRICKS projects -- its own rules, never used
for Snowflake (the Snowflake path is ``ontology_review_service.analyze``, unchanged):

* **one dictionary per model** -- each model's measures are compared only with that
  model's own dictionary in this project (``domains_for(project, model)``), never with
  other projects' or other models' dictionaries; a new project has none yet, so only
  its own measures are compared;
* **DAX with DAX** -- an existing entry is compared on its Power BI formula
  (``dax_expression``), never on target SQL; with no DAX to compare it is not
  reported as a conflict;
* **readable aggregation text** -- ``SUM(Table[Column])``, never the enum's repr.

The result has exactly the shape the step already shows (summary, duplicates,
conflicts, governed, glossary gaps, unassigned), merged across the models.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional


def source_metrics(model: Any, source: Optional[str] = None) -> List[Any]:
    """The model's measures as review records (aggregation text from the enum's value)."""
    from semabridge.ontology.quality import SourceMetric

    out = []
    src = source or getattr(model, "label", None) or getattr(model, "unique_name", None)
    for m in getattr(model, "metrics", None) or []:
        expr = getattr(m, "expression", None)
        if not expr and getattr(m, "source_column", None):
            agg = getattr(m, "aggregation", None)
            word = str(getattr(agg, "value", agg) or "sum").upper()
            expr = f"{word}({getattr(m, 'dataset', '')}[{m.source_column}])"
        out.append(SourceMetric(name=m.unique_name, expression=expr, label=getattr(m, "label", None) or None,
                                description=getattr(m, "description", None) or None,
                                dataset=getattr(m, "dataset", None), source=src))
    return out


def own_model_domains(project_id: Optional[str], model_id: str) -> List[Any]:
    """THE rule for "this model's dictionary": domains of this project that belong to
    this model (generated from it, or attached to it) -- never another model's, never
    the project's shared ones, never another project's. Used by step 4 and by Genie."""
    from semabridge.ontology.models import model_key, project_key
    from semabridge.ontology.store import ontology_store

    mid = model_key(model_id)
    if not mid or not project_id or project_id in ("preview", ""):
        return []
    attached = set((ontology_store.get_project_attachments(str(project_id)).get("models") or {}).get(mid, []))
    pkey = project_key(project_id)
    return [d for d in ontology_store.domains_for(project_id, mid)
            if (d.id and d.id in attached)
            or (d.source_model_id and model_key(d.source_model_id) == mid
                and project_key(d.source_project_id) == pkey)]


# --- wizard drafts -------------------------------------------------------------------------
# Step 4 of the New Project wizard saves dictionaries BEFORE the project exists. For a
# Databricks project the save is recorded here (who saved it, when), BESIDE the
# dictionary -- the dictionary file itself is unchanged -- so the new project can later
# claim only drafts its own user created.

_DRAFTS_FILE = "_wizard_drafts.json"


def _drafts_path() -> Any:
    from semabridge.ontology.store import ontology_store

    return ontology_store.storage_dir / _DRAFTS_FILE


def _read_drafts() -> Dict[str, Any]:
    import json

    path = _drafts_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_drafts(data: Dict[str, Any]) -> None:
    import json
    import os

    path = _drafts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)          # atomic swap: never a half-written file


def record_wizard_drafts(domain_ids: List[str], user_id: Optional[str]) -> None:
    """Remember who saved these step-4 drafts (Databricks wizard only)."""
    from datetime import datetime, timezone

    ids = [str(i) for i in domain_ids or [] if i]
    if not ids:
        return
    with _DRAFTS_LOCK:
        data = _read_drafts()
        now = datetime.now(timezone.utc).isoformat()
        for did in ids:
            data[did] = {"user": user_id or None, "created_at": now}
        _write_drafts(data)


def wizard_draft(domain_id: str) -> Optional[Dict[str, Any]]:
    return _read_drafts().get(str(domain_id))


def _forget_wizard_draft(domain_id: str) -> None:
    with _DRAFTS_LOCK:
        data = _read_drafts()
        if data.pop(str(domain_id), None) is not None:
            _write_drafts(data)


def unlinked_wizard_drafts(user_id: Optional[str], *, auth_enabled: bool) -> List[Dict[str, Any]]:
    """This user's step-4 drafts that no project has claimed yet (for the Ontology tab)."""
    from semabridge.ontology.store import ontology_store

    out = []
    for did, rec in sorted(_read_drafts().items(), key=lambda kv: str((kv[1] or {}).get("created_at") or "")):
        if auth_enabled and (rec or {}).get("user") != user_id:
            continue
        dom = ontology_store.get_domain(did)
        if dom is None or getattr(dom, "source_project_id", None):
            continue
        out.append({"id": dom.id, "domain": dom.domain, "model_id": getattr(dom, "source_model_id", None),
                    "created_at": (rec or {}).get("created_at")})
    return out


import threading as _threading  # noqa: E402

_DRAFTS_LOCK = _threading.Lock()


def claim_reviewed_domains(project_id: str, domain_ids: List[str], project_model_ids: List[str], *,
                           user_id: Optional[str] = None, auth_enabled: bool = False,
                           assignments: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """Link step-4 drafts (saved before the project existed) to the new project and to
    their own model -- Databricks only. One ``{"id", "model_id", "status", "message"}``
    per requested id. Statuses:

    * ``attached_to_model`` -- stamped with the project and model, attached to that model;
    * ``already_linked`` -- already this project's (a retry): attached to its model again;
    * ``needs_model`` -- no model can be told (several models, none named, or a model that
      is not in the project): NOT attached and NOT shared; pick its model and claim again;
    * ``not_yours`` -- another user saved it (with sign-in on);
    * ``not_a_wizard_draft`` -- no record of a wizard save: never claimed by id alone;
    * ``other_project`` / ``unknown_domain``.

    Order per dictionary: stamp the file, then attach, then forget the draft -- a failure
    part-way leaves it claimable again (a retry finds it already stamped, attaches it).
    """
    from semabridge.ontology.models import model_key, project_key
    from semabridge.ontology.store import ontology_store

    pkey = project_key(project_id)
    models = [m for m in (model_key(x) for x in project_model_ids or []) if m]
    chosen = {str(k): model_key(v) for k, v in (assignments or {}).items() if v}
    if not pkey or pkey == "preview":
        return [{"id": str(i), "model_id": None, "status": "no_project",
                 "message": "the project must be saved first"} for i in domain_ids or []]

    def _result(did, mid, status, message=""):
        return {"id": did, "model_id": mid or None, "status": status, "message": message}

    out: List[Dict[str, Any]] = []
    for did in dict.fromkeys(str(i) for i in domain_ids or [] if i):
        dom = ontology_store.get_domain(did)
        if dom is None or not dom.id:
            out.append(_result(did, None, "unknown_domain", "no such dictionary"))
            continue
        owner = project_key(getattr(dom, "source_project_id", None))
        if owner and owner != pkey:
            out.append(_result(dom.id, None, "other_project", "it belongs to another project"))
            continue
        if not owner:
            rec = wizard_draft(dom.id)
            if rec is None:
                out.append(_result(dom.id, None, "not_a_wizard_draft",
                                   "it was not saved by the New Project wizard"))
                continue
            if auth_enabled and rec.get("user") != user_id:
                out.append(_result(dom.id, None, "not_yours", "another user saved it"))
                continue
        own = model_key(getattr(dom, "source_model_id", None))
        mid = chosen.get(dom.id) or own or (models[0] if len(models) == 1 else "")
        if own and chosen.get(dom.id) and chosen[dom.id] != own:
            mid = ""                                   # never re-file a dictionary under another model
        if not mid or (models and mid not in models):
            out.append(_result(dom.id, None, "needs_model",
                               "choose which of this project's models it belongs to"))
            continue
        update: Dict[str, Any] = {}
        if not owner:
            update["source_project_id"] = project_id
        if not own:
            update["source_model_id"] = mid
        if update:
            ontology_store.add_or_update_domain(dom.model_copy(update=update), save_to_disk=True,
                                                original=dom.domain)
        ontology_store.attach_model_domain(project_id, mid, dom.id)
        _forget_wizard_draft(dom.id)
        out.append(_result(dom.id, mid, "already_linked" if owner else "attached_to_model"))
    return out


def model_id(model: Any) -> str:
    """The model's id, exactly as the wizard saves its dictionary."""
    from semabridge.api.services.ontology_review_service import review_model_id

    return review_model_id(model)


def _own_dictionary(project_id: Optional[str], model: Any) -> Any:
    """This model's own dictionary in this project (none for a project not created yet)."""
    domains = own_model_domains(project_id, model_id(model))
    return SimpleNamespace(domains={(d.id or d.domain): d for d in domains})


def _merge(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"duplicates": [], "conflicts": [], "governed": [], "glossary_gaps": [], "unassigned": []}
    models = []
    for r in results:
        model = r.get("model") or {}
        if model:
            # Per model: its own counts and its "new metrics" names (the step's selector).
            models.append({**model, "summary": r.get("summary"), "unassigned": list(r.get("unassigned") or [])})
        for k in out:
            # Findings are tagged with their model (the step's model selector filters on
            # it); "unassigned" stays a list of names, as the step expects.
            out[k] += [{**i, "model_id": model.get("id")} if isinstance(i, dict) else i for i in r.get(k) or []]
    for i, c in enumerate(out["conflicts"], 1):
        c["id"] = f"conf_{i}"
    for i, d in enumerate(out["duplicates"], 1):
        if "id" in d:
            d["id"] = f"dup_{i}"
    s = [r.get("summary") or {} for r in results]
    business = sum(x.get("business_metrics", 0) for x in s)
    described = sum(x.get("glossary_described", 0) for x in s)
    out["summary"] = {
        "measures_found": sum(x.get("measures_found", 0) for x in s),
        "business_metrics": business,
        "duplicate_groups": len(out["duplicates"]),
        "duplicate_measures": sum(len(d.get("members") or []) - 1 for d in out["duplicates"]),
        "conflicts": len(out["conflicts"]),
        "governed": len(out["governed"]),
        "glossary_described": described,
        "glossary_coverage_pct": round(100.0 * described / business, 1) if business else 100.0,
        "unassigned": len(out["unassigned"]),
        "sources": sorted({src for x in s for src in x.get("sources") or []}),
        "scope": "per_model",
    }
    out["models"] = models
    return out


def analyze(models: List[Any], project_id: Optional[str]) -> Dict[str, Any]:
    """Each model against its own dictionary only, comparing DAX with DAX."""
    from semabridge.ontology.quality import analyze_source_metrics
    from semabridge.ontology.store import ontology_store

    ontology_store.reload_from_disk()
    results = []
    for m in models:
        r = analyze_source_metrics(source_metrics(m), _own_dictionary(project_id, m), compare_on="dax")
        r["model"] = {"id": model_id(m), "name": str(getattr(m, "label", None) or getattr(m, "unique_name", "") or "")}
        results.append(r)
    return _merge(results)
