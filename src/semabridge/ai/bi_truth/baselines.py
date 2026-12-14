"""Approved baselines: the frozen expected answer of a question, per model.

Kept in their own file next to the BI-Truth store (that store only keeps cases
and runs, and the Snowflake path rewrites it whole), keyed by the question's
stable key so a baseline survives re-deploys. Approving again creates a new
version; earlier versions are kept, never overwritten.

A baseline records where its rows came from:
  * ``power_bi`` - Power BI Desktop's answer;
  * ``manual``   - Power BI values a user entered;
  * ``target_snapshot`` - the metric view's own answer, approved without a
    Power BI value: regression only, never shown as Power BI parity.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

class _BaselineLock:
    """The baselines file's one lock (ai.bi_truth.storage): threads and processes. Reentrant."""

    def __init__(self) -> None:
        self._held = threading.local()

    def __enter__(self) -> "_BaselineLock":
        from semabridge.ai.bi_truth.storage import lock_for

        lock = lock_for(_path())
        lock.acquire()
        stack = getattr(self._held, "stack", None)
        if stack is None:
            stack = self._held.stack = []
        stack.append(lock)
        return self

    def __exit__(self, *exc) -> None:
        self._held.stack.pop().release()


LOCK = _BaselineLock()
SOURCE_LABEL = {"power_bi": "Power BI Desktop", "manual": "entered Power BI values",
                "target_snapshot": "target snapshot, not Power BI"}


def _path() -> Path:
    p = Path.home() / ".semabridge" / "bi_truth_baselines.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load() -> Dict[str, Any]:
    """A damaged file raises StoreDamaged (never read as "no baselines")."""
    from semabridge.ai.bi_truth.storage import read_json

    return {"baselines": list(read_json(_path(), lambda: {"baselines": []}).get("baselines") or [])}


def _save(data: Dict[str, Any]) -> None:
    from semabridge.ai.bi_truth.storage import write_json

    write_json(_path(), data)


def _mine(b: Dict[str, Any], platform: str, project_id: str, model_key: str) -> bool:
    return (b.get("platform") == platform and str(b.get("project_id") or "") == str(project_id)
            and (b.get("model_key") or "") == (model_key or ""))


def history(platform: str, project_id: str, model_key: str) -> List[Dict[str, Any]]:
    """Every baseline version of the model, newest first."""
    rows = [b for b in _load()["baselines"] if _mine(b, platform, project_id, model_key)]
    return sorted(rows, key=lambda b: (str(b.get("question_key")), -int(b.get("version") or 0)))


def active_map(platform: str, project_id: str, model_key: str) -> Dict[str, Dict[str, Any]]:
    """{question_key: active baseline}."""
    return {b["question_key"]: b for b in _load()["baselines"]
            if _mine(b, platform, project_id, model_key) and b.get("active")}


def approve(platform: str, project_id: str, model_key: str, items: List[Dict[str, Any]],
            user: str = "") -> List[Dict[str, Any]]:
    """Store new active versions; the previous active version of each question is
    kept as history. items: {question_key, case_id, rows, sliced, source, query,
    plan_revision, run_id, ran_at}."""
    now = datetime.now(timezone.utc).isoformat()
    created = []
    with LOCK:
        data = _load()
        for item in items:
            key = str(item["question_key"])
            same = [b for b in data["baselines"] if _mine(b, platform, project_id, model_key)
                    and b.get("question_key") == key]
            new = {"id": f"tbase-{uuid.uuid4().hex[:8]}", "platform": platform, "project_id": str(project_id),
                   "model_key": model_key or "", "question_key": key, "case_id": item.get("case_id"),
                   "version": max([int(b.get("version") or 0) for b in same] + [0]) + 1, "active": True,
                   "rows": list(item.get("rows") or []), "sliced": bool(item.get("sliced")),
                   "source": item["source"], "source_label": SOURCE_LABEL.get(item["source"], item["source"]),
                   "provenance": item.get("provenance") or "", "query": item.get("query") or "",
                   "plan_revision": item.get("plan_revision"), "run_id": item.get("run_id"),
                   "ran_at": item.get("ran_at"), "approved_by": str(user or ""), "approved_at": now}
            for b in same:
                if b.get("active"):
                    b["active"], b["superseded_at"], b["superseded_by"] = False, now, new["id"]
            data["baselines"].append(new)
            created.append(new)
        _save(data)
    return created
