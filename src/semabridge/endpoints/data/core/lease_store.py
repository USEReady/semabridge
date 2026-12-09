"""Pluggable Deployment Lease & Statement Journal Persistence.

Endpoint plugins only see the ``LeaseJournalStore`` protocol. The engine binds a durable
implementation (database-backed, see ``semabridge.store.deploy_leases``) for the duration of
a run with ``bind_lease_journal_store``; without a binding the process-local in-memory store
is used (tests, offline CLI compiles).

The engine may also bind a deploy abort check (``bind_deploy_abort_check``): the deploy
coordinator consults it before every statement so a cancelled or swept run stops deploying.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Protocol, Tuple


class LeaseJournalStore(Protocol):
    def acquire_lease(self, scope: str, holder: str, ttl_seconds: float) -> Optional[str]:
        """Atomically take or renew the lease; returns None on success, else the live holder id."""
        ...

    def release_lease(self, scope: str, holder: str) -> None:
        """Release the lease only if still held by ``holder``."""
        ...

    def append_journal(self, plan_id: str, record: Mapping[str, Any]) -> None:
        """Durably append one executed-statement record (keys of ``JournalRecord``)."""
        ...

    def load_journal(self, plan_id: str) -> List[Dict[str, Any]]:
        """Return all records of ``plan_id`` in append order."""
        ...


class InMemoryLeaseJournalStore:
    """Process-local implementation (default when no durable store is bound)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._leases: Dict[str, Tuple[str, float]] = {}
        self._journals: Dict[str, List[Dict[str, Any]]] = {}

    def acquire_lease(self, scope: str, holder: str, ttl_seconds: float) -> Optional[str]:
        now = time.time()
        with self._lock:
            existing = self._leases.get(scope)
            if existing is not None and existing[1] > now and existing[0] != holder:
                return existing[0]
            self._leases[scope] = (holder, now + ttl_seconds)
            return None

    def release_lease(self, scope: str, holder: str) -> None:
        with self._lock:
            existing = self._leases.get(scope)
            if existing and existing[0] == holder:
                self._leases.pop(scope, None)

    def append_journal(self, plan_id: str, record: Mapping[str, Any]) -> None:
        with self._lock:
            self._journals.setdefault(plan_id, []).append(dict(record))

    def load_journal(self, plan_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._journals.get(plan_id, [])]


_BOUND_STORE: ContextVar[Optional[LeaseJournalStore]] = ContextVar("semabridge_lease_journal_store", default=None)


def bound_lease_journal_store() -> Optional[LeaseJournalStore]:
    return _BOUND_STORE.get()


@contextmanager
def bind_lease_journal_store(store: LeaseJournalStore) -> Iterator[None]:
    """Route every ``SafeDeployCoordinator`` call in this context to ``store``."""
    token = _BOUND_STORE.set(store)
    try:
        yield
    finally:
        _BOUND_STORE.reset(token)


DeployAbortCheck = Callable[[], Optional[str]]
_ABORT_CHECK: ContextVar[Optional[DeployAbortCheck]] = ContextVar("semabridge_deploy_abort_check", default=None)


def deploy_abort_reason() -> Optional[str]:
    """Reason the bound run must stop deploying, or None (also None when nothing is bound)."""
    check = _ABORT_CHECK.get()
    return check() if check is not None else None


@contextmanager
def bind_deploy_abort_check(check: DeployAbortCheck) -> Iterator[None]:
    token = _ABORT_CHECK.set(check)
    try:
        yield
    finally:
        _ABORT_CHECK.reset(token)
