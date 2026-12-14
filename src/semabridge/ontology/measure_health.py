"""Per-measure health for a Databricks project: three INDEPENDENT answers, never merged
into one score -- read-only, from existing records:

1. **Conversion** -- how SemaBridge translated the measure (placed exactly, placed
   approximately, or left out with its reason): the target facts' planned state.
2. **Deployment** -- planned, deployed and verified, per metric-view occurrence: the
   target facts' verified state.
3. **Numbers** -- the newest BI-Truth result per question (context) of the measure,
   split by method: the metric view's own SQL vs Power BI ("direct SQL") and Genie
   vs Power BI ("Genie"). A result is STALE when the measure's deployed definition
   changed since it ran (or that can no longer be confirmed): "re-test".

Nothing here writes anything or runs a query.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import yaml

logger = logging.getLogger(__name__)

PLATFORM = "databricks"

# Conversion states
EXACT, APPROXIMATE, LEFT_OUT, NOT_PLANNED = "exact", "approximate", "left_out", "not_planned"
# Deployment states
VERIFIED, PARTLY_VERIFIED, NOT_VERIFIED, NOT_DEPLOYED = "verified", "partly_verified", "not_verified", "not_deployed"
# Numbers states
NOT_CHECKED = "not_checked"


def _conversion(item: Any) -> Dict[str, Any]:
    if item.left_out and not item.occurrences:
        return {"state": LEFT_OUT, "left_out": dict(item.left_out)}
    planned = [o for o in item.occurrences if o.planned is not None]
    if not planned:
        return {"state": NOT_PLANNED}
    return {"state": APPROXIMATE if any(o.planned.approximate for o in planned) else EXACT}


def _deployment(item: Any) -> Dict[str, Any]:
    occ = [{"view": o.view, "name": o.name, "planned": o.planned is not None,
            "status": (o.verified.status if o.verified else None),
            "revision": (o.verified.revision if o.verified else None),
            "note": (o.verified.note if o.verified else None)} for o in item.occurrences]
    deployed = [o for o in occ if o["status"]]
    verified = [o for o in deployed if o["status"] == "verified"]
    if not deployed:
        state = NOT_DEPLOYED
    elif len(verified) == len(occ):
        state = VERIFIED
    elif verified:
        state = PARTLY_VERIFIED
    else:
        state = NOT_VERIFIED
    return {"state": state, "occurrences": occ}


def _context_label(result: Dict[str, Any]) -> str:
    kind = str(result.get("kind") or "")
    dim = result.get("dimension") or {}
    period = result.get("period") or {}
    by = dim.get("label") or dim.get("column")
    if not by:                                   # run results carry the question, not the column
        q = str(result.get("question") or "")
        by = q.rsplit(" by ", 1)[1].split("?")[0].split(" in ")[0].strip() if " by " in q else ""
    label = "total" if kind == "total" else f"by {by or 'a column'}"
    if period:
        label += f" ({period.get('start') or '…'} to {period.get('end') or '…'})"
    return label


def _norm(name: Any) -> str:
    from semabridge.target_backends.databricks.guard import normalize_name

    return normalize_name(str(name or ""))


class _DefinitionReader:
    """Measure expressions of a deployed revision, read from its kept bundle (cached)."""

    def __init__(self, folders: Dict[int, str]) -> None:
        self.folders = folders
        self._cache: Dict[Tuple[int, str], Optional[Dict[str, str]]] = {}

    def expression(self, revision: Optional[int], view: str, measure: str) -> Optional[str]:
        if revision is None:
            return None
        key = (int(revision), view)
        if key not in self._cache:
            self._cache[key] = self._read(int(revision), view)
        exprs = self._cache[key]
        return None if exprs is None else exprs.get(measure)

    def _read(self, revision: int, view: str) -> Optional[Dict[str, str]]:
        folder = self.folders.get(revision)
        if not folder:
            return None
        try:
            doc = yaml.safe_load((Path(folder) / "views" / str(revision) / f"{view}.yaml").read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(doc, dict):
            return None
        return {str(m.get("name")): str(m.get("expr") or "") for m in doc.get("measures") or [] if isinstance(m, dict)}


def _stale_reason(result: Dict[str, Any], ran_revision: Optional[int], current: Optional[Any],
                  reader: _DefinitionReader) -> Optional[str]:
    """Why a result no longer speaks for the deployed measure (None when it still does)."""
    if current is None or current.verified is None or current.verified.status != "verified":
        return "the measure is not deployed and verified now"
    if ran_revision is not None and current.verified.revision == ran_revision:
        return None
    view = str(result.get("view") or "").rsplit(".", 1)[-1]
    measure = str(result.get("measure") or "")
    then = reader.expression(ran_revision, view, measure)
    if then is None:
        return "the definition it ran against can no longer be confirmed"
    if then != (current.verified.expression or ""):
        return "the measure's deployed definition changed since this ran"
    return None


def _numbers(item: Any, results: List[Tuple[Dict[str, Any], Dict[str, Any]]],
             reader: _DefinitionReader) -> Dict[str, Any]:
    """Newest result per question of this measure: direct SQL and Genie kept apart."""
    seen: Dict[str, Dict[str, Any]] = {}
    for run, r in results:                                   # newest run first
        key = str(r.get("question_key") or r.get("case_id") or "")
        if not key or key in seen:
            continue
        ran_revision = (run.get("context") or {}).get("plan_revision")
        view_fqn = _norm(r.get("view_fqn") or r.get("view") or "")
        current = next((o for o in item.occurrences
                        if (_norm(o.view) == view_fqn or _norm(o.view).endswith("." + view_fqn))
                        and o.name == r.get("measure")), None)
        stale = _stale_reason(r, ran_revision, current, reader)
        seen[key] = {
            "context": _context_label(r), "kind": r.get("kind"), "question": r.get("question"),
            "direct_sql": {"outcome": (r.get("semantic") or {}).get("outcome"),
                           "reason": (r.get("semantic") or {}).get("reason") or ""},
            "genie": {"outcome": (r.get("ai") or {}).get("outcome"), "reason": (r.get("ai") or {}).get("reason") or ""},
            "reference": r.get("reference_label") or "",
            "run_id": run.get("id"), "ran_at": run.get("ran_at"), "plan_revision": ran_revision,
            "stale": stale,
        }
    checks = list(seen.values())
    if not checks:
        return {"state": NOT_CHECKED, "checks": []}
    fresh = [c for c in checks if not c["stale"]]
    direct = [c["direct_sql"]["outcome"] for c in fresh]
    if not fresh:
        state = "stale"
    elif "fail" in direct or "error" in direct:
        state = "differs"
    elif direct and all(o == "pass" for o in direct):
        state = "matches"
    else:
        state = "inconclusive"
    return {"state": state, "checks": checks, "contexts_tested": len(checks), "stale": len(checks) - len(fresh)}


def _runs_newest_first(project_id: str, model_keys: List[str],
                       runs_for: Callable[[str, str, str], List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    runs: List[Dict[str, Any]] = []
    for mk in model_keys:
        try:
            runs += runs_for(project_id, mk, PLATFORM)
        except Exception as exc:
            logger.warning("BI-Truth runs of %s/%s unreadable: %s", project_id, mk, type(exc).__name__)
    return sorted(runs, key=lambda r: str(r.get("ran_at") or ""), reverse=True)


def measure_health(project_id: str, model_key: str = "", *, adapter: Any = None,
                   runs_for: Optional[Callable[[str, str, str], List[Dict[str, Any]]]] = None,
                   bundle_dirs_for: Optional[Callable[[str, str], Dict[int, str]]] = None) -> Dict[str, Any]:
    """{measures: [{name, conversion, deployment, numbers}], notes} for one model or all."""
    from semabridge.ontology.targets.databricks import DatabricksOntologyAdapter

    adapter = adapter or DatabricksOntologyAdapter()
    if runs_for is None:
        from semabridge.ai.bi_truth.suite import model_runs as runs_for          # noqa: N806
    if bundle_dirs_for is None:
        from semabridge.target_backends.databricks.deploy import store

        bundle_dirs_for = store.bundle_dirs
    model_keys = adapter._model_keys(project_id, model_key)
    facts = adapter.facts(project_id, model_key)
    folders: Dict[int, str] = {}
    for mk in model_keys:
        try:
            folders.update({int(k): v for k, v in bundle_dirs_for(project_id, mk).items()})
        except Exception as exc:
            logger.warning("Deploy folders of %s/%s unreadable: %s", project_id, mk, type(exc).__name__)
    reader = _DefinitionReader(folders)
    by_measure: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = {}
    for run in _runs_newest_first(project_id, model_keys, runs_for):
        for r in run.get("results") or []:
            label = str(r.get("measure_label") or "").casefold()
            if label:
                by_measure.setdefault(label, []).append((run, r))
    measures = []
    for item in sorted((i for i in facts.items.values() if i.kind == "measure"), key=lambda i: i.name.casefold()):
        measures.append({
            "name": item.name,
            "conversion": _conversion(item),
            "deployment": _deployment(item),
            "numbers": _numbers(item, by_measure.get(item.name.casefold(), []), reader),
        })
    return {"project_id": project_id, "model_key": model_key, "available": facts.available,
            "measures": measures, "notes": list(facts.notes)}


def run_measure_sql(item: Any, measure_occurrence: Optional[str] = None) -> Optional[str]:
    """The read-only total query of a DEPLOYED, VERIFIED occurrence of the measure
    (None when there is none): identifiers quoted by the BI-Truth case builder."""
    from semabridge.target_backends.databricks.bi_truth.cases import _ident, sql_name

    occ = [o for o in item.occurrences if o.verified is not None and o.verified.status == "verified"
           and (measure_occurrence is None or o.occurrence_id == measure_occurrence)]
    if not occ:
        return None
    o = occ[0]
    return f"SELECT MEASURE({_ident(o.name)}) AS `value` FROM {sql_name(o.view)}"
