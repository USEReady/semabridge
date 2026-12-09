"""Ownership & rate limits for interactive device-code OAuth flows started through the API.

The endpoint plugin keeps the flow state itself; this registry binds every flow id to the
(tenant, user) that started it so nobody else can poll it (and harvest its tokens), and caps
how many flows one user may have pending at once (each flow runs a polling thread).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Dict

from semabridge.store import NotFoundError

MAX_PENDING_FLOWS_PER_USER = 3
FLOW_TTL_SECONDS = 15 * 60.0


class TooManyDeviceFlowsError(RuntimeError):
    """The caller already has the maximum number of pending device flows."""


@dataclass(frozen=True)
class _FlowOwner:
    tenant_id: str
    user_id: str
    plugin_id: str
    started_at: float


class DeviceFlowRegistry:
    def __init__(self, max_pending: int = MAX_PENDING_FLOWS_PER_USER, ttl_seconds: float = FLOW_TTL_SECONDS) -> None:
        self._lock = threading.Lock()
        self._flows: Dict[str, _FlowOwner] = {}
        self._max_pending = max_pending
        self._ttl = ttl_seconds

    def _expire(self, now: float) -> None:
        for fid in [f for f, o in self._flows.items() if now - o.started_at > self._ttl]:
            del self._flows[fid]

    def reserve(self, tenant_id: str, user_id: str) -> None:
        """Refuse a new flow when the user already has ``max_pending`` live ones."""
        with self._lock:
            self._expire(time.time())
            pending = sum(1 for o in self._flows.values() if (o.tenant_id, o.user_id) == (tenant_id, user_id))
            if pending >= self._max_pending:
                raise TooManyDeviceFlowsError(
                    f"You already have {pending} sign-in flow(s) in progress; finish or wait for them to expire."
                )

    def bind(self, flow_id: str, tenant_id: str, user_id: str, plugin_id: str) -> None:
        with self._lock:
            self._flows[flow_id] = _FlowOwner(tenant_id, user_id, plugin_id, time.time())

    def require_owner(self, flow_id: str, tenant_id: str, user_id: str, plugin_id: str) -> None:
        """NotFoundError (404, no existence leak) unless the caller started this flow."""
        with self._lock:
            self._expire(time.time())
            owner = self._flows.get(flow_id)
        if owner is None or (owner.tenant_id, owner.user_id, owner.plugin_id) != (tenant_id, user_id, plugin_id):
            raise NotFoundError(f"Login flow '{flow_id}' not found.")

    def release(self, flow_id: str) -> None:
        with self._lock:
            self._flows.pop(flow_id, None)


device_flows = DeviceFlowRegistry()
