"""API-process background services: stale-run sweeper and optional embedded queue worker.

Hosts without a separate worker process (Databricks Apps, single-container installs, local
``semabridge serve``) still need abandoned ``running`` rows swept, otherwise the unique
active-run index would block the project forever. Every API replica runs the sweeper; that is
safe because ``RunJobQueue.sweep_stale`` is a compare-and-set on ``status='running'``.

Settings (environment):
- ``SEMABRIDGE_SWEEP_INTERVAL_SECONDS`` (default 60; ``0`` disables the in-API sweeper)
- ``SEMABRIDGE_STALE_RUN_SECONDS`` (default 600; heartbeats refresh every 30s)
- ``SEMABRIDGE_EMBEDDED_WORKER`` (``1`` also runs the queue worker loop inside the API process; ignored on
  caller-identity profiles (SPCS, Databricks Apps), where runs execute inline as the requesting user)
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator, Mapping, Optional

from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from semabridge.engine.worker import run_worker_loop, sweep_stale_runs
from semabridge.governance.drift.scheduler import run_due_drift_schedules
from semabridge.governance.sync_scheduler import tick_due_sync_schedules
from semabridge.platform import CALLER_IDENTITY_PROFILES
from semabridge.store import ControlPlaneStore

logger = logging.getLogger(__name__)

DEFAULT_SWEEP_INTERVAL_SECONDS = 60.0
DEFAULT_STALE_RUN_SECONDS = 600
DEFAULT_DRIFT_INTERVAL_SECONDS = 300.0


@dataclass(frozen=True)
class BackgroundSettings:
    sweep_interval_seconds: float
    stale_run_seconds: int
    embedded_worker: bool
    drift_interval_seconds: float

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "BackgroundSettings":
        src = env if env is not None else os.environ
        raw_drift = src.get("SEMABRIDGE_DRIFT_INTERVAL_SECONDS")
        drift_iv = float(raw_drift) if raw_drift is not None and raw_drift != "" else DEFAULT_DRIFT_INTERVAL_SECONDS
        return cls(
            sweep_interval_seconds=float(src.get("SEMABRIDGE_SWEEP_INTERVAL_SECONDS") or DEFAULT_SWEEP_INTERVAL_SECONDS),
            stale_run_seconds=int(src.get("SEMABRIDGE_STALE_RUN_SECONDS") or DEFAULT_STALE_RUN_SECONDS),
            embedded_worker=str(src.get("SEMABRIDGE_EMBEDDED_WORKER") or "").strip().lower() in {"1", "true", "yes"},
            drift_interval_seconds=drift_iv,
        )


class StaleRunSweeper:
    """Periodically fails ``running`` jobs whose heartbeat expired (all tenants) and ticks due sync schedules."""

    def __init__(
        self,
        store: ControlPlaneStore,
        interval_seconds: float,
        stale_seconds: int,
        *,
        engine: object = None,
        run_schedules: bool = False,
    ) -> None:
        self._store = store
        self._engine = engine
        self._run_schedules = run_schedules
        self._interval = interval_seconds
        self._stale = stale_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="stale-run-sweeper", daemon=True)

    def sweep_once(self) -> int:
        swept = 0
        try:
            swept = sweep_stale_runs(self._store, stale_seconds=self._stale)
        except SQLAlchemyError as exc:
            logger.warning("Stale-run sweep failed (will retry): %s", exc)
        if self._run_schedules and self._engine is not None:
            try:
                tick_due_sync_schedules(self._engine, self._store)
            except Exception as exc:
                logger.warning("Scheduled sync tick failed (will retry): %s", exc)
        return swept

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5.0)

    def _run(self) -> None:
        self.sweep_once()
        while not self._stop.wait(self._interval):
            self.sweep_once()


class DriftScheduleRunner:
    """Periodically executes enabled drift schedules via ``run_due_drift_schedules``.

    Note: multi-replica deployments should set ``SEMABRIDGE_DRIFT_INTERVAL_SECONDS=0``
    and drive ``POST /api/drift/schedules/run-due`` from an external CronJob.
    """

    def __init__(self, container: object, interval_seconds: float) -> None:
        self._container = container
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="drift-schedule-runner", daemon=True)

    def tick_once(self) -> int:
        try:
            res = run_due_drift_schedules(self._container.store, self._container.settings, self._container.registry)
            return int(res.get("executed_count", 0))
        except Exception as exc:
            logger.warning("Scheduled drift tick failed (will retry): %s", exc)
            return 0

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5.0)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self.tick_once()


@asynccontextmanager
async def background_lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = BackgroundSettings.from_env()
    container = app.state.container
    sweeper: Optional[StaleRunSweeper] = None
    drift_runner: Optional[DriftScheduleRunner] = None
    if settings.sweep_interval_seconds > 0:
        sweeper = StaleRunSweeper(
            container.store,
            settings.sweep_interval_seconds,
            settings.stale_run_seconds,
            engine=container.engine,
            run_schedules=container.runtime.profile not in CALLER_IDENTITY_PROFILES,
        )
        sweeper.start()
        logger.info("In-API stale-run sweeper every %.0fs (stale after %ss)", settings.sweep_interval_seconds, settings.stale_run_seconds)
    if settings.drift_interval_seconds > 0:
        drift_runner = DriftScheduleRunner(container, settings.drift_interval_seconds)
        drift_runner.start()
        logger.info("In-API drift scheduler every %.1fs", settings.drift_interval_seconds)
    if settings.embedded_worker and container.runtime.profile in CALLER_IDENTITY_PROFILES:
        logger.warning(
            "SEMABRIDGE_EMBEDDED_WORKER ignored on the %s profile: runs execute inline as the caller there",
            container.runtime.profile.value,
        )
    elif settings.embedded_worker:
        # Daemon thread: the worker loop has no stop signal and ends with the process.
        worker = threading.Thread(
            target=run_worker_loop,
            kwargs={"engine": container.engine, "worker_id": f"api-embedded-{os.getpid()}", "stale_seconds": settings.stale_run_seconds},
            name="embedded-queue-worker",
            daemon=True,
        )
        worker.start()
        logger.info("Embedded queue worker started inside the API process")
    try:
        yield
    finally:
        if drift_runner is not None:
            drift_runner.stop()
        if sweeper is not None:
            sweeper.stop()
