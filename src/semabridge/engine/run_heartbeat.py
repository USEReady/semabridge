"""Run Heartbeat & Ownership Guard.

``run_heartbeat`` keeps ``RunJobRow.heartbeat_at`` fresh for the whole duration of any execution
path and yields a ``RunGuard``. When a heartbeat compare-and-set fails (the run was swept as
stale, or finalized elsewhere) the guard is marked lost, and every later ``RunGuard.check`` raises
``RunOwnershipLostError`` so a swept run stops doing work instead of racing its replacement.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator, Optional

from sqlalchemy.exc import SQLAlchemyError

from semabridge.store import RunJobQueue

logger = logging.getLogger(__name__)


class RunCancelledError(RuntimeError):
    """Cooperative cancellation triggered at a pipeline step boundary."""


class RunOwnershipLostError(RunCancelledError):
    """The run row is no longer ``running`` for this executor (swept as stale or finalized elsewhere)."""


@dataclass
class RunGuard:
    jobs: Optional[RunJobQueue]
    run_id: Optional[str]
    tenant_id: str
    owner: str
    lost: threading.Event = field(default_factory=threading.Event)

    def abort_reason(self, *, verify_ownership: bool = False) -> Optional[str]:
        """Why the run must stop now, or None. ``verify_ownership`` re-checks ownership synchronously."""
        if not self.run_id or self.jobs is None:
            return None
        if verify_ownership and not self.lost.is_set() and not self.jobs.heartbeat(self.run_id, self.tenant_id, self.owner):
            self.lost.set()
        if self.lost.is_set():
            return f"Run '{self.run_id}' lost ownership (swept as stale or finalized elsewhere); stopping."
        if self.jobs.is_cancel_requested(self.run_id, self.tenant_id):
            return f"Run '{self.run_id}' cancelled cooperatively."
        return None

    def check(self, *, verify_ownership: bool = False) -> None:
        reason = self.abort_reason(verify_ownership=verify_ownership)
        if reason is None:
            return
        if self.lost.is_set():
            raise RunOwnershipLostError(reason)
        raise RunCancelledError(reason)


@contextmanager
def run_heartbeat(
    jobs: RunJobQueue,
    run_id: Optional[str],
    tenant_id: str,
    owner: str,
    interval_seconds: float = 30.0,
) -> Iterator[RunGuard]:
    """Refresh the heartbeat every ``interval_seconds`` until the block exits or the run stops being ours."""
    guard = RunGuard(jobs if run_id else None, run_id, tenant_id, owner)
    if not run_id:
        yield guard
        return
    stop_evt = threading.Event()

    def _beat() -> None:
        while not stop_evt.wait(interval_seconds):
            try:
                alive = jobs.heartbeat(run_id, tenant_id, owner)
            except SQLAlchemyError as exc:
                logger.warning("Heartbeat for run %s failed (will retry): %s", run_id, exc)
                continue
            if not alive:
                guard.lost.set()
                logger.warning("Run %s is no longer running for owner %s; marking it lost.", run_id, owner)
                return

    thread = threading.Thread(target=_beat, name=f"hb-{run_id[:16]}", daemon=True)
    thread.start()
    try:
        yield guard
    finally:
        stop_evt.set()
        thread.join(timeout=5.0)
