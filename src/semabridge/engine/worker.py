"""Standalone & Embedded Durable Queue Worker Loop with Recovery & Stale-Run Sweeper.

Heartbeats are owned by ``SyncEngine.execute_run`` (every execution path); this loop only
claims jobs and sweeps runs whose heartbeat expired.
"""

from __future__ import annotations

import logging
import time
from typing import Mapping, Optional

from semabridge.endpoints.bootstrap import register_builtin_endpoints
from semabridge.engine.pipeline import SyncEngine
from semabridge.platform import (
    DeploymentProfile,
    HostRuntimeContext,
    database_password_provider,
    detect_deployment_profile,
    require_durable_database,
    resolve_host_bound_credentials,
    resolve_host_runtime,
)
from semabridge.spi import RunCredentials
from semabridge.store import (
    ControlPlaneStore,
    RunJobQueue,
    SettingsService,
    import_accounts_from_dotenv,
)

logger = logging.getLogger(__name__)

# Single-tenant native apps run as the app identity by design; elsewhere a queued run must
# use the requesting tenant's saved accounts, never the host's service credentials.
APP_IDENTITY_PROFILES = frozenset({DeploymentProfile.SNOWFLAKE_NATIVE, DeploymentProfile.DATABRICKS_APP})


def queue_host_credentials(env: Optional[Mapping[str, str]] = None) -> Optional[RunCredentials]:
    """Host-bound credentials queued runs may use, or None when the app identity is not the intended identity."""
    profile = detect_deployment_profile(env)
    if profile not in APP_IDENTITY_PROFILES:
        return None
    creds = resolve_host_bound_credentials(env=env)
    return creds if creds.auth_mode != "none" else None


def open_control_plane_store(ctx: HostRuntimeContext, database_url: Optional[str] = None) -> ControlPlaneStore:
    """The control-plane store for this host; refuses hosts whose only option would be ephemeral SQLite."""
    if database_url is None:
        require_durable_database(ctx)
        return ControlPlaneStore(ctx.database_url, password_provider=database_password_provider(ctx))
    return ControlPlaneStore(database_url)


def sweep_stale_runs(store: ControlPlaneStore, stale_seconds: int = 600) -> int:
    """Mark abandoned 'running' jobs across all tenants whose heartbeat expired as 'failed'."""
    return len(RunJobQueue(store).sweep_stale(stale_seconds))


def run_worker_loop(
    engine: SyncEngine,
    *,
    worker_id: str = "semabridge-worker-1",
    poll_interval_seconds: float = 1.0,
    max_iterations: Optional[int] = None,
    stale_seconds: int = 600,
) -> int:
    processed = 0
    iters = 0
    creds = queue_host_credentials()
    logger.info("Worker %s started (host identity for queued runs: %s)", worker_id, "yes" if creds else "no")
    while max_iterations is None or iters < max_iterations:
        iters += 1
        try:
            if iters == 1 or iters % 30 == 0:
                sweep_stale_runs(engine.store, stale_seconds=stale_seconds)
            outcome = engine.claim_and_execute_next_job(worker_id=worker_id, creds=creds)
            if outcome is not None:
                processed += 1
            elif max_iterations is None:
                time.sleep(poll_interval_seconds)
        except Exception as exc:
            logger.exception("Worker loop iteration %s failed: %s", iters, exc)
            if max_iterations is None:
                time.sleep(poll_interval_seconds)
    return processed


def main() -> None:
    reg = register_builtin_endpoints()
    store = open_control_plane_store(resolve_host_runtime())
    settings = SettingsService(store=store)
    import_accounts_from_dotenv(settings)
    engine = SyncEngine(store=store, registry=reg, settings=settings)
    run_worker_loop(engine)
