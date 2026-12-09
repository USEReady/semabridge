"""Database-Backed Deployment Leases & Statement Journal (implements ``LeaseJournalStore``).

Lease acquisition is atomic with expiry: a single conditional UPDATE takes over an expired
(or self-held) lease, otherwise a primary-key INSERT claims a free scope. Concurrent
contenders therefore resolve through the database, across processes and replicas.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Mapping, Optional

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError

from semabridge.store.models import DeployJournalRow, DeployLeaseRow
from semabridge.store.repository import ControlPlaneStore

logger = logging.getLogger(__name__)


class DbLeaseJournalStore:
    def __init__(self, store: ControlPlaneStore) -> None:
        self._store = store

    def acquire_lease(self, scope: str, holder: str, ttl_seconds: float) -> Optional[str]:
        now = time.time()
        expires = now + ttl_seconds
        with self._store.session(is_worker=True) as sess:
            res = sess.execute(
                update(DeployLeaseRow)
                .where(
                    DeployLeaseRow.scope == scope,
                    or_(DeployLeaseRow.expires_at < now, DeployLeaseRow.holder == holder),
                )
                .values(holder=holder, acquired_at=now, expires_at=expires)
                .execution_options(synchronize_session=False)
            )
            if res.rowcount == 1:
                return None
        try:
            with self._store.session(is_worker=True) as sess:
                sess.add(DeployLeaseRow(scope=scope, holder=holder, acquired_at=now, expires_at=expires))
            return None
        except IntegrityError:
            with self._store.session(is_worker=True) as sess:
                current = sess.scalar(select(DeployLeaseRow.holder).where(DeployLeaseRow.scope == scope))
            logger.info("Lease on %s is held by %s", scope, current)
            return current or "<released concurrently>"

    def release_lease(self, scope: str, holder: str) -> None:
        with self._store.session(is_worker=True) as sess:
            sess.execute(
                delete(DeployLeaseRow)
                .where(DeployLeaseRow.scope == scope, DeployLeaseRow.holder == holder)
                .execution_options(synchronize_session=False)
            )

    def append_journal(self, plan_id: str, record: Mapping[str, Any]) -> None:
        with self._store.session(is_worker=True) as sess:
            sess.add(
                DeployJournalRow(
                    plan_id=plan_id,
                    step_order=int(record["step_order"]),
                    phase=str(record["phase"]),
                    object_name=str(record.get("object_name") or ""),
                    sql_text=str(record.get("sql") or ""),
                    status=str(record["status"]),
                    recorded_at=float(record.get("timestamp") or time.time()),
                    error=str(record.get("error") or ""),
                )
            )

    def load_journal(self, plan_id: str) -> List[Dict[str, Any]]:
        with self._store.session(is_worker=True) as sess:
            rows = sess.scalars(
                select(DeployJournalRow).where(DeployJournalRow.plan_id == plan_id).order_by(DeployJournalRow.id.asc())
            ).all()
            return [
                {
                    "plan_id": r.plan_id,
                    "step_order": r.step_order,
                    "phase": r.phase,
                    "object_name": r.object_name,
                    "sql": r.sql_text,
                    "status": r.status,
                    "timestamp": r.recorded_at,
                    "error": r.error or None,
                }
                for r in rows
            ]
