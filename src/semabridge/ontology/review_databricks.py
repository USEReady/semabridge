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
