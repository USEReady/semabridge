"""Deploy Lease Keeper: renews a held deployment lease while statements execute.

A lease has a finite TTL so a crashed deployer cannot block a project forever; a live deploy that
outlasts the TTL must therefore renew it. The keeper renews every ``ttl / 3`` seconds. If a renewal
finds another holder (the lease expired and was taken over) the keeper is marked lost and the
coordinator stops before the next statement, so two deploys never keep running side by side.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from semabridge.endpoints.data.core.lease_store import LeaseJournalStore

logger = logging.getLogger(__name__)


class LeaseKeeper:
    def __init__(self, store: LeaseJournalStore, scope: str, token: str, ttl_seconds: float) -> None:
        self._store = store
        self._scope = scope
        self._token = token
        self._ttl = ttl_seconds
        self._stop = threading.Event()
        self._lost_to: Optional[str] = None
        self._renewed_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, name=f"lease-{scope[:16]}", daemon=True)

    def __enter__(self) -> "LeaseKeeper":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5.0)

    def renew_now(self) -> None:
        if self._lost_to is not None:
            return
        holder = self._store.acquire_lease(self._scope, self._token, self._ttl)
        if holder is None:
            self._renewed_at = time.monotonic()
        else:
            self._lost_to = holder
            logger.error("Deploy lease %s on %s was taken over by %s", self._token, self._scope, holder)

    def lost_reason(self) -> Optional[str]:
        """Non-None once the lease is (or may be) held by someone else: taken over, or not renewed within its TTL."""
        if self._lost_to is None and time.monotonic() - self._renewed_at >= self._ttl:
            return f"Deployment lease on '{self._scope}' could not be renewed within its {self._ttl:.0f}s TTL; deploy stopped."
        if self._lost_to is None:
            return None
        return f"Deployment lease on '{self._scope}' expired and is now held by {self._lost_to}; deploy stopped."

    def _run(self) -> None:
        while not self._stop.wait(max(self._ttl / 3.0, 0.05)):
            try:
                self.renew_now()
            except Exception as exc:  # store backends raise driver-specific errors; retry next tick
                logger.warning("Renewing deploy lease %s on %s failed (will retry): %s", self._token, self._scope, exc)
            if self._lost_to is not None:
                return
