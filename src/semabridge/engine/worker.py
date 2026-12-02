"""Standalone & Embedded Durable Queue Worker Loop."""

from __future__ import annotations

import time
from typing import Optional

from semabridge.endpoints.bootstrap import register_builtin_endpoints
from semabridge.engine.pipeline import SyncEngine
from semabridge.platform import resolve_host_bound_credentials, resolve_host_runtime
from semabridge.store import ControlPlaneStore


def run_worker_loop(
    engine: SyncEngine,
    *,
    worker_id: str = "semabridge-worker-1",
    poll_interval_seconds: float = 1.0,
    max_iterations: Optional[int] = None,
) -> int:
    processed = 0
    iters = 0
    creds = resolve_host_bound_credentials()
    while max_iterations is None or iters < max_iterations:
        iters += 1
        outcome = engine.claim_and_execute_next_job(worker_id=worker_id, creds=creds)
        if outcome is not None:
            processed += 1
        elif max_iterations is None:
            time.sleep(poll_interval_seconds)
    return processed


def main() -> None:
    register_builtin_endpoints()
    ctx = resolve_host_runtime()
    store = ControlPlaneStore(ctx.database_url)
    engine = SyncEngine(store=store)
    run_worker_loop(engine)

