"""Background BI-Truth runs with progress.

A run can take minutes (one Genie conversation per question), longer than a
page waits. The run happens on a thread; the page polls its progress. One run
per model at a time. Jobs live in memory: after a server restart a run that was
going is reported as interrupted (its record says "running" but no job has it).
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Set

_LOCK = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}


class Busy(RuntimeError):
    """A run of this model is already going."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def start(scope: str, run_id: str, work: Callable[[Callable[[int, int, str], None]], Any],
          on_error: Callable[[BaseException], None]) -> Dict[str, Any]:
    """Run ``work(progress)`` on a thread. ``scope`` (project + model) allows one
    running job at a time; ``on_error`` records a failed run."""
    with _LOCK:
        if any(j["scope"] == scope and j["status"] == "running" for j in _JOBS.values()):
            raise Busy("a run of this model is already going")
        job = {"id": f"tjob-{uuid.uuid4().hex[:8]}", "scope": scope, "run_id": run_id, "status": "running",
               "done": 0, "total": 0, "current": "", "error": None, "started_at": _now(), "finished_at": None}
        _JOBS[job["id"]] = job

    def progress(done: int, total: int, current: str) -> None:
        with _LOCK:
            job.update(done=int(done), total=int(total), current=str(current or "")[:300])

    def body() -> None:
        try:
            work(progress)
            status, error = "finished", None
        except BaseException as exc:          # the run must end in a state the page can show
            status, error = "failed", f"{type(exc).__name__}: {exc}"
            try:
                on_error(exc)
            except Exception:
                pass
        with _LOCK:
            job.update(status=status, error=error, finished_at=_now())

    threading.Thread(target=body, name=f"bi-truth-{job['id']}", daemon=True).start()
    return dict(job)


def get(job_id: str) -> Optional[Dict[str, Any]]:
    with _LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None


def running_run_ids() -> Set[str]:
    with _LOCK:
        return {j["run_id"] for j in _JOBS.values() if j["status"] == "running"}
