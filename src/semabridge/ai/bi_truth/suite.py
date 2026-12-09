"""BI-Truth orchestration for a platform with a TruthKit (today: Databricks).

Cases and runs are kept in the existing BI-Truth store (the same file the
Snowflake path uses), with extra fields; Snowflake entries are never changed
and Snowflake code ignores the extra fields.

Per approved case:
  1. Power BI answers the expected DAX (the truth);
  2. semantic parity: the expected SQL runs read-only on the target, compared;
  3. AI parity: the AI is asked in a fresh conversation, its answer compared
     (only when the user may use Ask AI for the project, the model has an AI
     space and the measure's view is in it).
Before scoring, the data on both sides is compared (row counts per table) and
security roles are considered; either can make results inconclusive rather
than failures.
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from semabridge.ai.bi_truth.base import (
    INCONCLUSIVE,
    NO_SPACE,
    NOT_IN_SPACE,
    NOT_PERMITTED,
    ReferenceEngine,
    TableResult,
    TruthContext,
    TruthKit,
)
from semabridge.ai.bi_truth.checks import ai_table
from semabridge.ai.bi_truth.scoring import compare, summarise

PLATFORM_FIELD = "platform"
class _SuiteLock:
    """The suite file's ONE lock (bi_truth_service.suite_lock: shared with the Snowflake
    path and other processes), usable as ``with STORE_LOCK:``. Reentrant."""

    def __init__(self) -> None:
        self._held = threading.local()

    def __enter__(self) -> "_SuiteLock":
        from semabridge.ai import bi_truth_service as svc

        lock = svc.suite_lock()
        lock.acquire()
        stack = getattr(self._held, "stack", None)
        if stack is None:
            stack = self._held.stack = []
        stack.append(lock)
        return self

    def __exit__(self, *exc) -> None:
        self._held.stack.pop().release()


# One writer at a time for every read-change-write of the shared store (background runs
# write while the page approves or edits; the Snowflake path takes the same lock).
STORE_LOCK = _SuiteLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _store():
    from semabridge.ai import bi_truth_service as svc

    return svc._load_suite, svc._save_suite


def question_key(case: Dict[str, Any]) -> str:
    """A question's stable identity: its MEANING in Power BI terms (model, measure,
    kind, breakdown column, fixed period), never the target names, so it survives
    re-deploys that rename views or measures. Baselines and history use it."""
    dim = case.get("dimension") or {}
    period = case.get("period") or {}
    kind = "slice" if case.get("kind") == "filter_slice" else str(case.get("kind") or "")
    parts = [str(case.get("model_key") or ""), str(case.get("measure_label") or case.get("measure") or ""), kind,
             str(dim.get("dataset") or ""), str(dim.get("column") or dim.get("label") or ""),
             str(period.get("dataset") or ""), str(period.get("column") or ""),
             str(period.get("start") or ""), str(period.get("end") or "")]
    raw = "\x1f".join(p.strip().casefold() for p in parts)
    return "q-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def key_of(case: Dict[str, Any]) -> str:
    return str(case.get("question_key") or question_key(case))


def spec_of(case: Dict[str, Any]) -> Dict[str, Any]:
    """A question's meaning in Power BI terms (what build_case takes)."""
    if case.get("spec"):
        return dict(case["spec"])
    dim, period = case.get("dimension") or {}, case.get("period") or {}
    return {"measure_label": case.get("measure_label"), "kind": case.get("kind"), "view_fqn": case.get("view_fqn"),
            "dimension": {"dataset": dim.get("dataset"), "column": dim.get("column")} if dim else None,
            "period": ({k: period.get(k) for k in ("dataset", "column", "start", "end")} if period else None),
            "source": case.get("source")}


_TARGET_FIELDS = ("view", "view_fqn", "measure", "expected_sql", "expected_dax", "approx_reason", "dimension")
_GENERATED_FIELDS = ("column_aggregation", "dax_value", "notes")   # set by the case builder for generated measures


def _sync_one(stored: Dict[str, Any], current: Optional[Dict[str, Any]], revision: Optional[int]) -> bool:
    """Bring one stored question in line with the current deploy. True when it changed."""
    before = json.dumps(stored, sort_keys=True, default=str)
    stored.setdefault("question_key", question_key(stored))
    if current is None:
        if not stored.get("stale"):
            stored["stale"] = "its measure or breakdown is not in the deployed views any more"
            if stored.get("status") == "approved":
                stored["status"], stored["review_reason"] = "draft", stored["stale"]
        return json.dumps(stored, sort_keys=True, default=str) != before
    stored.pop("stale", None)
    moved = {f: stored.get(f) for f in ("view_fqn", "measure", "plan_revision")}
    if any(stored.get(f) != current.get(f) for f in ("view_fqn", "measure", "expected_sql")):
        stored["repointed_from"] = moved                 # same meaning, new place: keep approval
    if bool(stored.get("approximate")) != bool(current.get("approximate")):
        stored["approximate"] = bool(current.get("approximate"))
        if stored.get("status") == "approved":
            stored["status"] = "draft"
            stored["review_reason"] = ("the measure is now approximate" if stored["approximate"]
                                       else "the measure is no longer approximate")
    for f in _TARGET_FIELDS:
        if f in current:
            stored[f] = current[f]
    for f in _GENERATED_FIELDS:                          # a generated SUM_OF_... measure: label it (or unlabel it)
        if f in current:
            stored[f] = current[f]
        else:
            stored.pop(f, None)
    stored["plan_revision"] = revision
    return json.dumps(stored, sort_keys=True, default=str) != before


def sync(kit: TruthKit, project_id: str, model_key: str, platform: str,
         ctx: Optional[TruthContext] = None) -> Dict[str, Any]:
    """Keep the model's questions in line with what is deployed now: each question
    (matched by its stable key) points at the current view and measure; a question
    whose meaning is gone, or whose approximation changed, needs review."""
    ctx = ctx or kit.source.context(project_id, model_key)
    current = {question_key(c): c for c in kit.source.build_cases(ctx, limit=100000)}
    counts = {"repointed": 0, "stale": 0}
    with STORE_LOCK:
        load, save = _store()
        state = load()
        changed = False
        for c in state["cases"]:
            if (c.get(PLATFORM_FIELD) != platform or str(c.get("project_id") or "") != str(project_id)
                    or (c.get("model_key") or "") != (model_key or "") or c.get("status") == "retired"):
                continue
            target = current.get(key_of(c))
            if target is None and hasattr(kit.source, "build_case"):
                # added by hand, or a breakdown the generator no longer picks first: rebuild it from its meaning
                target = kit.source.build_case(ctx, spec_of(c))
            had = c.get("repointed_from")
            if _sync_one(c, target, ctx.plan_revision):
                changed = True
                counts["stale"] += 1 if c.get("stale") else 0
                counts["repointed"] += 1 if c.get("repointed_from") and c.get("repointed_from") != had else 0
        if changed:
            save(state)
    return counts


def model_cases(project_id: str, model_key: str, platform: str) -> List[Dict[str, Any]]:
    load, _ = _store()
    return [c for c in load()["cases"] if c.get(PLATFORM_FIELD) == platform
            and str(c.get("project_id") or "") == str(project_id) and (c.get("model_key") or "") == (model_key or "")]


def model_runs(project_id: str, model_key: str, platform: str) -> List[Dict[str, Any]]:
    load, _ = _store()
    return [r for r in load()["runs"] if r.get(PLATFORM_FIELD) == platform
            and str(r.get("project_id") or "") == str(project_id) and (r.get("model_key") or "") == (model_key or "")]


def _update_case(project_id: str, model_key: str, platform: str, case_id: str,
                 change: Callable[[Dict[str, Any]], None]) -> Optional[Dict[str, Any]]:
    """Change one of this model's cases in the store; None when it is not found."""
    with STORE_LOCK:
        load, save = _store()
        state = load()
        for c in state["cases"]:
            if (c.get("id") == case_id and c.get(PLATFORM_FIELD) == platform
                    and str(c.get("project_id") or "") == str(project_id)
                    and (c.get("model_key") or "") == (model_key or "")):
                change(c)
                save(state)
                return c
    return None


def _number(value: Any) -> Optional[float]:
    """A typed Power BI value: a number, or blank (None). Spaces, underscores and
    thousands commas are ignored ("1,234.5" -> 1234.5)."""
    if value is None or (isinstance(value, str) and value.strip().lower() in ("", "blank", "(blank)", "null")):
        return None
    if isinstance(value, bool):
        raise ValueError("a value must be a number or blank")
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("_", "").replace(" ", "")
    try:
        return float(text)
    except ValueError:
        raise ValueError(f"'{value}' is not a number")


def clean_manual_rows(rows: Any, sliced: bool) -> List[Dict[str, Any]]:
    """Validate entered values: one row {value} for a total; {dim, value} per group
    for a breakdown, each group once. Raises ValueError with a readable reason."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("enter at least one value")
    out: List[Dict[str, Any]] = []
    if not sliced:
        if len(rows) != 1:
            raise ValueError("a total has exactly one value")
        value = _number((rows[0] or {}).get("value"))
        if value is None:
            raise ValueError("enter the total's value")
        return [{"value": value}]
    seen = set()
    for r in rows:
        dim = str((r or {}).get("dim") if (r or {}).get("dim") is not None else "").strip()
        if not dim:
            raise ValueError("every row of a breakdown needs its group")
        if dim.casefold() in seen:
            raise ValueError(f"group '{dim}' is entered twice")
        seen.add(dim.casefold())
        out.append({"dim": dim, "value": _number((r or {}).get("value"))})
    return out


def set_manual_reference(project_id: str, model_key: str, platform: str, case_id: str, rows: Any, *,
                         note: str = "", user: str = "") -> Optional[Dict[str, Any]]:
    """Store the Power BI answer a user typed in for a case (user-attested)."""
    found = next((c for c in model_cases(project_id, model_key, platform) if c.get("id") == case_id), None)
    if found is None:
        return None
    cleaned = clean_manual_rows(rows, found.get("kind") != "total")

    def change(c: Dict[str, Any]) -> None:
        c["manual_reference"] = {"rows": cleaned, "note": str(note or "")[:200], "entered_by": str(user or ""),
                                 "entered_at": _now(), "question_key": c.get("question_key")}

    return _update_case(project_id, model_key, platform, case_id, change)


def clear_manual_reference(project_id: str, model_key: str, platform: str, case_id: str) -> Optional[Dict[str, Any]]:
    return _update_case(project_id, model_key, platform, case_id, lambda c: c.pop("manual_reference", None))


def generate(kit: TruthKit, project_id: str, model_key: str, platform: str, *, limit: int = 60) -> Dict[str, Any]:
    """Draft cases from the model's deployed views; existing cases (same view,
    measure, kind and breakdown) are kept, never duplicated."""
    ctx = kit.source.context(project_id, model_key)
    synced = sync(kit, project_id, model_key, platform, ctx)
    built = kit.source.build_cases(ctx, limit=limit)
    added = []
    with STORE_LOCK:
        load, save = _store()
        state = load()
        have = {key_of(c) for c in state["cases"] if c.get(PLATFORM_FIELD) == platform
                and str(c.get("project_id") or "") == str(project_id)
                and (c.get("model_key") or "") == (model_key or "")}
        for case in built:
            key = question_key(case)
            if key in have:
                continue
            case = dict(case, id=f"truth-{uuid.uuid4().hex[:8]}", question_key=key, project_id=str(project_id),
                        status="draft", created_at=_now(), **{PLATFORM_FIELD: platform})
            added.append(case)
            have.add(key)
        if added:
            state["cases"] = added + state["cases"]
            save(state)
    return {"added_count": len(added), "cases": added, "synced": synced, "context": context_dict(ctx)}


def context_dict(ctx: TruthContext) -> Dict[str, Any]:
    return {"project_id": ctx.project_id, "model_key": ctx.model_key, "model_label": ctx.model_label,
            "plan_revision": ctx.plan_revision, "security": ctx.security, "ai_space_id": ctx.ai_space_id,
            "ai_config_hash": ctx.ai_config_hash, "ai_views": list(ctx.ai_views) if ctx.ai_views is not None else None,
            "source_fingerprint": ctx.source_fingerprint, "measures_total": ctx.measures_total,
            "approximate_total": ctx.approximate_total, "problems": list(ctx.problems),
            "tables": [{"dataset": t.dataset, "location": t.location, "kind": t.kind} for t in ctx.tables]}


def _count(result: TableResult) -> Optional[float]:
    if result.error or not result.rows:
        return None
    try:
        return float(next(iter(result.rows[0].values())))
    except (TypeError, ValueError):
        return None


def data_equivalence(kit: TruthKit, engine: ReferenceEngine, ctx: TruthContext,
                     dax_count: Callable[[str], str], sql_count: Callable[[str], str]) -> Dict[str, Any]:
    """Row counts per table on both sides. status: same | differs | unknown."""
    rows, differs, unknown = [], False, False
    for t in ctx.tables:
        p = _count(engine.run(dax_count(t.dataset)))
        q = _count(kit.runner.run_sql(sql_count(t.location)))
        same = p is not None and q is not None and p == q
        differs |= p is not None and q is not None and p != q
        unknown |= p is None or q is None
        rows.append({"dataset": t.dataset, "location": t.location, "power_bi": p, "target": q,
                     "same": same if (p is not None and q is not None) else None})
    status = "differs" if differs else ("unknown" if unknown or not rows else "same")
    return {"status": status, "tables": rows}


def run(kit: TruthKit, engine: ReferenceEngine, project_id: str, model_key: str, platform: str, *,
        ai_permission: Tuple[bool, str], dax_count: Callable[[str], str], sql_count: Callable[[str], str],
        case_ids: Optional[List[str]] = None,
        baseline_for: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None,
        progress: Optional[Callable[[int, int, str], None]] = None, run_id: Optional[str] = None) -> Dict[str, Any]:
    """Run the model's approved questions (or the chosen ones). ``baseline_for``
    gives a case's active baseline (for "changed since baseline"); ``progress`` is
    told (done, total, question) as the run goes."""
    ctx = kit.source.context(project_id, model_key)
    sync(kit, project_id, model_key, platform, ctx)        # questions point at what is deployed now
    cases = [c for c in model_cases(project_id, model_key, platform) if c.get("status") == "approved"
             and (case_ids is None or c.get("id") in set(case_ids))]
    engine_ok, engine_detail = engine.status()
    record: Dict[str, Any] = {
        "id": run_id or f"trun-{uuid.uuid4().hex[:8]}", PLATFORM_FIELD: platform, "project_id": str(project_id),
        "model_key": model_key or "", "status": "finished", "context": context_dict(ctx),
        "reference": {"engine": engine.name, "kind": engine.kind, "power_bi": engine.power_bi,
                      "usable": engine_ok, "detail": engine_detail},
        "ai_permission": {"allowed": ai_permission[0], "reason": ai_permission[1]}, "ran_at": _now(), "results": [],
    }
    tell = progress or (lambda done, total, question: None)
    if not engine_ok:
        record["data_equivalence"] = {"status": "unknown", "tables": []}
        record["results"] = [_skipped(c, f"{engine.name} is not usable: {engine_detail}") for c in cases]
    else:
        if engine.runs_queries:
            tell(0, len(cases), "checking the data (row counts)")
            record["data_equivalence"] = data_equivalence(kit, engine, ctx, dax_count, sql_count)
        else:   # entered values / baselines cannot count rows in Power BI
            record["data_equivalence"] = {"status": "not_checked", "tables": [],
                                          "reason": f"not checked: the expected answers are {engine.name.lower()}"}
        blocker = None
        if record["data_equivalence"]["status"] == "differs":
            blocker = "the data differs between Power BI and the target (row counts)"
        elif ctx.security == "present" and engine.power_bi:
            blocker = "the model has security roles; Power BI answers as the model's author, the target as the user"
        for i, c in enumerate(cases):
            tell(i, len(cases), str(c.get("question") or ""))
            record["results"].append(_run_case(kit, engine, ctx, c, ai_permission, blocker, baseline_for))
        tell(len(cases), len(cases), "")
    record["summary"] = summarise(record["results"], measures_total=ctx.measures_total,
                                  approximate_total=ctx.approximate_total)
    sem = record["summary"]["semantic"]
    record["total"] = len(cases)                                   # fields the existing runs list understands
    record["passed"] = sem.get("pass", 0)
    record["accuracy_pct"] = round(100.0 * sem.get("pass", 0) / len(cases), 2) if cases else 0.0
    save_run(record)
    return record


def save_run(record: Dict[str, Any]) -> None:
    """Put a run record first in the store (replacing one with the same id); the last 50
    of EACH project and model are kept (one project never pushes out another's history)."""
    from semabridge.ai.bi_truth.storage import trim_runs

    with STORE_LOCK:
        load, save = _store()
        state = load()
        state["runs"] = trim_runs([record] + [r for r in (state.get("runs") or []) if r.get("id") != record["id"]],
                                  50)
        save(state)


def update_run(run_id: str, changes: Dict[str, Any]) -> None:
    """Change fields of a stored run in place (its position is kept)."""
    with STORE_LOCK:
        load, save = _store()
        state = load()
        for r in state.get("runs") or []:
            if r.get("id") == run_id:
                r.update(changes)
                save(state)
                return


def _skipped(case: Dict[str, Any], reason: str) -> Dict[str, Any]:
    base = _case_head(case)
    base["semantic"] = {"outcome": INCONCLUSIVE, "reason": reason, "rows": []}
    base["ai"] = {"outcome": INCONCLUSIVE, "reason": reason, "rows": []}
    return base


def _case_head(case: Dict[str, Any]) -> Dict[str, Any]:
    return {"case_id": case.get("id"), "question_key": key_of(case), "question": case.get("question"),
            "view": case.get("view"), "measure": case.get("measure"), "measure_label": case.get("measure_label"),
            "kind": case.get("kind"), "period": case.get("period"),
            "approximate": bool(case.get("approximate")), "approx_reason": case.get("approx_reason") or "",
            "notes": list(case.get("notes") or []), "expected_sql": case.get("expected_sql"),
            "expected_dax": case.get("expected_dax"), "ai_sql_produced": False, "ai_sql": "", "ai_text": ""}


ROWS_KEPT = 2000      # rows of each side kept in a result (enough for a baseline; larger answers are not baselined)


def _kept_rows(result: Optional[TableResult], sliced: bool) -> Optional[Dict[str, Any]]:
    """A side's rows as {dim, value}, kept for baselines; None when the side is unusable."""
    if result is None or result.error or result.truncated:
        return None
    from semabridge.ai.bi_truth.checks import as_dim_value

    rows = as_dim_value(result, sliced)
    if len(rows) > ROWS_KEPT:
        return {"rows": [], "too_large": True}
    return {"rows": rows, "too_large": False}


def _baseline_table(b: Dict[str, Any]) -> TableResult:
    cols = ["dim", "value"] if b.get("sliced") else ["value"]
    return TableResult(columns=cols, rows=[{c: r.get(c) for c in cols} for r in b.get("rows") or []],
                       query=f"baseline v{b.get('version')}")


def _run_case(kit: TruthKit, engine: ReferenceEngine, ctx: TruthContext, case: Dict[str, Any],
              ai_permission: Tuple[bool, str], blocker: Optional[str],
              baseline_for: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None) -> Dict[str, Any]:
    out = _case_head(case)
    sliced = case.get("kind") != "total"
    reference = engine.for_case(case)
    missing = f"no expected answer for this question ({engine.name.lower()})" if reference is None else ""
    semantic_side = kit.runner.run_sql(str(case.get("expected_sql") or ""))
    norm = getattr(kit, "normalizer", None)
    kind = norm.kind_for(case, semantic_side) if norm is not None else None
    if norm is not None:
        # every side through the same rules, before comparing and before storing
        reference = norm(reference, sliced=sliced, kind=kind, label=engine.name)
        semantic_side = norm(semantic_side, sliced=sliced, kind=kind, label="the metric view")
    out["reference_label"] = "" if missing else engine.label_for(case)
    out["reference_rows"] = None if missing else _kept_rows(reference, sliced)
    out["target_rows"] = _kept_rows(semantic_side, sliced)

    if missing:
        out["semantic"] = {"outcome": INCONCLUSIVE, "reason": missing, "rows": []}
    else:
        out["semantic"] = compare(reference, semantic_side, sliced=sliced, candidate_label="the metric view")

    gate, ai_side = _ask_ai(kit, ctx, case, sliced, ai_permission, out)
    if norm is not None and ai_side is not None:
        ai_side = norm(ai_side, sliced=sliced, kind=kind, label="the AI")
    if gate is not None:
        out["ai"] = gate
        out["consistency"] = dict(gate)
    else:
        out["ai"] = ({"outcome": INCONCLUSIVE, "reason": missing, "rows": []} if missing
                     else compare(reference, ai_side, sliced=sliced, candidate_label="the AI"))
        # Genie consistency: Genie against the metric view's own answer (no Power BI involved)
        out["consistency"] = compare(semantic_side, ai_side, sliced=sliced, candidate_label="the AI",
                                     reference_label="the metric view")

    baseline = baseline_for(case) if baseline_for else None
    if baseline is None:
        out["regression"] = {"outcome": "no_baseline", "reason": "no approved baseline for this question", "rows": []}
    else:
        base_table = _baseline_table(baseline)
        if norm is not None:
            base_table = norm(base_table, sliced=sliced, kind=kind, label="the baseline")
        reg = compare(base_table, semantic_side, sliced=sliced, candidate_label="the metric view",
                      reference_label="the baseline")
        if reg["outcome"] == "fail":
            reg["reason"] = (f"changed since baseline v{baseline.get('version')} ({reg['reason']}); a data refresh "
                             "or an intended change can explain it: re-approve the baseline if so")
        reg.update(version=baseline.get("version"), source=baseline.get("source"),
                   source_label=baseline.get("source_label"), approved_at=baseline.get("approved_at"))
        out["regression"] = reg

    if blocker:
        for key in ("semantic", "ai"):
            if out[key].get("outcome") in ("pass", "fail"):
                out[key] = dict(out[key], outcome=INCONCLUSIVE, reason=blocker)
    return out


def _ask_ai(kit: TruthKit, ctx: TruthContext, case: Dict[str, Any], sliced: bool,
            ai_permission: Tuple[bool, str], out: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[TableResult]]:
    """(gate, None) when the AI is not asked or its answer cannot be compared; (None, table) otherwise."""
    if not ai_permission[0]:
        return {"outcome": NOT_PERMITTED, "reason": ai_permission[1], "rows": []}, None
    if not ctx.ai_space_id:
        return {"outcome": NO_SPACE, "reason": "this model has no AI space", "rows": []}, None
    if ctx.ai_views is not None and str(case.get("view_fqn") or "") not in set(ctx.ai_views):
        return {"outcome": NOT_IN_SPACE, "reason": "the measure's view is not in the AI space", "rows": []}, None
    answer = kit.runner.ask(str(case.get("question") or ""), ctx.ai_space_id)
    out["ai_sql_produced"] = bool(answer.sql)
    out["ai_sql"], out["ai_text"] = answer.sql, answer.text
    if answer.status != "answered":
        return {"outcome": "error", "reason": answer.error or f"the AI did not answer ({answer.status})",
                "rows": []}, None
    dim = case.get("dimension") or {}
    table, why = ai_table(answer.result, sliced=sliced,
                          measure_names=[case.get("measure"), case.get("measure_label")],
                          dim_names=[dim.get("field"), dim.get("column"), dim.get("label")])
    if table is None:
        return {"outcome": INCONCLUSIVE, "reason": why, "rows": []}, None
    table.query = answer.sql
    return None, table


class CertifyError(ValueError):
    """A result that cannot be certified (with the reason)."""


def certify(project_id: str, model_key: str, platform: str, run_id: str, case_id: str, *,
            user: str = "") -> Dict[str, Any]:
    """Certify ONE question from ONE run as a trusted example query (e.g. for Genie):
    only SQL that actually ran and matched a Power BI reference (live, or values a
    user entered from Power BI -- never a baseline or a target snapshot). The record
    keeps the comparison method and its provenance; it is checked again against the
    deployed definition whenever it is used (a changed measure holds it back)."""
    run_rec = next((r for r in model_runs(project_id, model_key, platform) if r.get("id") == run_id), None)
    if run_rec is None:
        raise CertifyError("run not found for this model")
    r = next((x for x in run_rec.get("results") or [] if x.get("case_id") == case_id), None)
    if r is None:
        raise CertifyError("this question was not in that run")
    ref = run_rec.get("reference") or {}
    if not ref.get("power_bi") or ref.get("kind") == "baseline":
        raise CertifyError("only a comparison against Power BI can certify (this run used "
                           f"{ref.get('engine') or 'another reference'})")
    sem = r.get("semantic") or {}
    if sem.get("outcome") != "pass":
        raise CertifyError(f"the metric view's answer did not match Power BI ({sem.get('outcome') or 'not run'})")
    sql = str(r.get("expected_sql") or "").strip()
    if not sql or not str(r.get("question") or "").strip():
        raise CertifyError("the result has no executed SQL or question")
    record = {
        "question": r.get("question"), "sql": sql, "view": r.get("view"), "measure": r.get("measure"),
        "measure_label": r.get("measure_label"), "kind": r.get("kind"), "period": r.get("period"),
        "method": "metric view SQL vs Power BI", "reference": r.get("reference_label") or ref.get("engine") or "",
        "reference_kind": ref.get("kind"), "rows_compared": len(sem.get("rows") or []),
        "approximate": bool(r.get("approximate")),
        "run_id": run_id, "ran_at": run_rec.get("ran_at"),
        "plan_revision": (run_rec.get("context") or {}).get("plan_revision"),
        "certified_by": user, "certified_at": _now(),
    }
    case = _update_case(project_id, model_key, platform, case_id, lambda c: c.__setitem__("certified", record))
    if case is None:
        raise CertifyError("question not found for this model")
    return record


def uncertify(project_id: str, model_key: str, platform: str, case_id: str) -> bool:
    return _update_case(project_id, model_key, platform, case_id, lambda c: c.pop("certified", None)) is not None


def approve_baselines(project_id: str, model_key: str, platform: str, run_id: str, case_ids: List[str], *,
                      user: str = "", allow_target_snapshot: bool = False) -> Dict[str, Any]:
    """Freeze chosen results of a run as each question's new baseline version.

    The baseline holds the run's EXPECTED rows (Power BI's, or the values a user
    entered), never the target's, so a wrong conversion is never approved as truth.
    Only with ``allow_target_snapshot`` and when there is no usable expected answer
    is the metric view's own answer frozen, labelled "target snapshot, not Power BI"
    (regression only)."""
    from semabridge.ai.bi_truth import baselines

    run_rec = next((r for r in model_runs(project_id, model_key, platform) if r.get("id") == run_id), None)
    if run_rec is None:
        raise ValueError("run not found for this model")
    ref = run_rec.get("reference") or {}
    wanted = set(case_ids)
    items, skipped = [], []
    for r in run_rec.get("results") or []:
        if r.get("case_id") not in wanted:
            continue
        expected, target = r.get("reference_rows"), r.get("target_rows")
        if ref.get("power_bi") and expected and not expected.get("too_large"):
            source = "manual" if ref.get("kind") == "manual" else "power_bi"
            rows, query = expected["rows"], ("entered from Power BI" if source == "manual" else r.get("expected_dax"))
        elif allow_target_snapshot and target and not target.get("too_large") \
                and (r.get("semantic") or {}).get("outcome") != "error":
            source, rows, query = "target_snapshot", target["rows"], r.get("expected_sql")
        else:
            why = ("its answer is too large to keep" if (expected or target or {}).get("too_large")
                   else "this run's expected answers came from a baseline" if ref.get("kind") == "baseline"
                   else "no complete Power BI answer in this run (a target snapshot must be asked for)")
            skipped.append({"case_id": r.get("case_id"), "question": r.get("question"), "reason": why})
            continue
        items.append({"question_key": r.get("question_key"), "case_id": r.get("case_id"), "rows": rows,
                      "sliced": r.get("kind") != "total", "source": source, "query": query,
                      "provenance": r.get("reference_label") or "", "plan_revision": (run_rec.get("context") or {})
                      .get("plan_revision"), "run_id": run_id, "ran_at": run_rec.get("ran_at")})
    created = baselines.approve(platform, project_id, model_key, items, user=user) if items else []
    return {"approved": created, "skipped": skipped}


# --- question management (Step 3) --------------------------------------------------------------------

STATUSES = ("draft", "approved", "rejected", "retired")


class CaseError(ValueError):
    """A question change that cannot be made (reason for the user); ``status`` is the HTTP code."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def add_case(kit: TruthKit, project_id: str, model_key: str, platform: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    """A question someone writes: its meaning in Power BI terms (measure, total or
    breakdown column, optional fixed period, optional wording), built against the
    deployed views like a draft. Added as a draft."""
    ctx = kit.source.context(project_id, model_key)
    spec = _clean_spec(spec)
    built = kit.source.build_case(ctx, spec) if hasattr(kit.source, "build_case") else None
    if built is None:
        raise CaseError("that measure, breakdown column or period column is not in this model's deployed views")
    key = question_key(built)
    with STORE_LOCK:
        load, save = _store()
        state = load()
        clash = next((c for c in state["cases"] if c.get(PLATFORM_FIELD) == platform
                      and str(c.get("project_id") or "") == str(project_id)
                      and (c.get("model_key") or "") == (model_key or "") and key_of(c) == key), None)
        if clash is not None:
            raise CaseError(f"this question already exists ({clash.get('question')}; {clash.get('status')})", 409)
        case = dict(built, id=f"truth-{uuid.uuid4().hex[:8]}", question_key=key, spec=spec, project_id=str(project_id),
                    status="draft", created_at=_now(), **{PLATFORM_FIELD: platform})
        state["cases"] = [case] + state["cases"]
        save(state)
    return case


def edit_case(kit: TruthKit, project_id: str, model_key: str, platform: str, case_id: str, *,
              question: Optional[str] = None, spec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Change a question's wording and/or meaning.

    * new wording only: Genie is asked something else, so approval is withdrawn;
      the Power BI answer, entered values and baseline still apply (same key);
    * new meaning: rebuilt against the deployed views under a new key; approval
      and entered values are withdrawn; the old baseline stays in history but no
      longer applies."""
    current = next((c for c in model_cases(project_id, model_key, platform) if c.get("id") == case_id), None)
    if current is None:
        raise CaseError("question not found for this model", 404)
    rebuilt, new_key = None, None
    if spec is not None:
        merged = dict(spec_of(current), **_clean_spec(spec))
        ctx = kit.source.context(project_id, model_key)
        rebuilt = kit.source.build_case(ctx, merged) if hasattr(kit.source, "build_case") else None
        if rebuilt is None:
            raise CaseError("that measure, breakdown column or period column is not in this model's deployed views")
        new_key = question_key(rebuilt)
        if new_key != key_of(current) and any(key_of(c) == new_key for c in model_cases(project_id, model_key, platform)):
            raise CaseError("another question already asks exactly this", 409)
        rebuilt["spec"] = merged

    def change(c: Dict[str, Any]) -> None:
        if rebuilt is not None and new_key != key_of(c):
            keep = {k: c[k] for k in ("id", "project_id", PLATFORM_FIELD, "created_at") if k in c}
            wording = question if question is not None else None
            c.clear()
            c.update(rebuilt, **keep, question_key=new_key, status="draft", edited_at=_now(),
                     review_reason="the question's meaning changed")
            if wording:
                c["question"] = wording
            return
        if rebuilt is not None:          # same meaning (e.g. only the view named), refresh the target parts
            for f in _TARGET_FIELDS + ("spec", "period", "notes"):
                if f in rebuilt:
                    c[f] = rebuilt[f]
        if question is not None and question.strip() and question.strip() != c.get("question"):
            c["question"] = question.strip()
            if c.get("status") == "approved":
                c["status"], c["review_reason"] = "draft", "the question's wording changed"
        c["edited_at"] = _now()

    return _update_case(project_id, model_key, platform, case_id, change)


def set_statuses(project_id: str, model_key: str, platform: str, case_ids: List[str], status: str) -> Dict[str, Any]:
    """Approve, reject, retire or reopen questions. A question whose measure is no
    longer deployed cannot be approved (retire it, or edit it)."""
    if status not in STATUSES:
        raise CaseError(f"unknown status '{status}' ({' | '.join(STATUSES)})")
    wanted, changed, refused = set(case_ids), [], []
    with STORE_LOCK:
        load, save = _store()
        state = load()
        for c in state["cases"]:
            if (c.get("id") not in wanted or c.get(PLATFORM_FIELD) != platform
                    or str(c.get("project_id") or "") != str(project_id) or (c.get("model_key") or "") != (model_key or "")):
                continue
            if status == "approved" and c.get("stale"):
                refused.append({"case_id": c["id"], "reason": c["stale"]})
                continue
            c["status"] = status
            c.pop("review_reason", None)
            changed.append(c["id"])
        if changed:
            save(state)
    return {"changed": changed, "refused": refused}


def _clean_spec(spec: Dict[str, Any]) -> Dict[str, Any]:
    """The parts of a question's meaning a user may set, validated."""
    from datetime import date

    if not isinstance(spec, dict):
        raise CaseError("the question's details are missing")
    out: Dict[str, Any] = {}
    for k in ("measure_label", "view_fqn", "question"):
        if spec.get(k) not in (None, ""):
            out[k] = str(spec[k]).strip()
    if "kind" in spec:
        if spec["kind"] not in ("total", "slice"):
            raise CaseError("a question is a total or a breakdown")
        out["kind"] = spec["kind"]
    if "dimension" in spec:
        d = spec.get("dimension") or None
        out["dimension"] = ({"dataset": str(d.get("dataset") or ""), "column": str(d.get("column") or "")}
                            if d else None)
    if "period" in spec:
        p = spec.get("period") or None
        if p:
            try:
                start, end = date.fromisoformat(str(p.get("start"))), date.fromisoformat(str(p.get("end")))
            except ValueError:
                raise CaseError("a fixed period needs a start and end date (YYYY-MM-DD)")
            if end < start:
                raise CaseError("the period ends before it starts")
            out["period"] = {"dataset": str(p.get("dataset") or ""), "column": str(p.get("column") or ""),
                             "start": start.isoformat(), "end": end.isoformat()}
        else:
            out["period"] = None
    if out.get("kind") == "slice" and not (out.get("dimension") or {}).get("column") and "dimension" in spec:
        raise CaseError("a breakdown needs its column")
    out["source"] = "manual_spec"
    return out
