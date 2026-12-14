"""Storage for "Deploy all models" batches (table ``databricks_deploy_batches``, sb0013).

A batch is only the ORDER and the OUTCOME of several per-model deploys; each model is
still deployed through its own intent, run, journal and leases (``store``/``execute``).
Everything here is plain persistence: the queue logic lives in the batch controller.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

# Item statuses (per model) and batch statuses.
ITEM_FINAL = {"verified", "partial", "failed", "blocked", "skipped", "uncertain"}
BATCH_OPEN = {"queued", "running"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _session():
    from semabridge.target_backends.databricks.deploy import store

    store._ensure_tables()
    return store._db().get_session()


def _model():
    from semabridge.repository.orm.project_models import DatabricksDeployBatch

    return DatabricksDeployBatch


def _as_dict(row: Any) -> Dict[str, Any]:
    return {
        "batch_id": row.batch_id, "batch_key": row.batch_key, "project_id": row.project_id,
        "status": row.status, "items": json.loads(row.items_json or "[]"),
        "options": json.loads(row.options_json or "{}"), "created_by": row.created_by,
        "created_at": _aware(row.created_at), "heartbeat_at": _aware(row.heartbeat_at),
        "finished_at": _aware(row.finished_at), "cancel_requested": bool(row.cancel_requested),
        "stop_reason": row.stop_reason,
    }


def create(project_id: str, batch_key: str, items: List[Dict[str, Any]], options: Dict[str, Any],
           created_by: Optional[str]) -> Dict[str, Any]:
    """Create a batch, or return the existing one for the same ``batch_key`` (a repeated
    click or retry never makes a second batch). ``{"batch": ..., "created": bool}``."""
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    B = _model()
    with _session() as s:
        existing = s.execute(select(B).where(B.batch_key == batch_key)).scalars().first()
        if existing is not None:
            return {"batch": _as_dict(existing), "created": False}
        row = B(batch_id=uuid.uuid4().hex, batch_key=batch_key, project_id=project_id, status="queued",
                items_json=json.dumps(items), options_json=json.dumps(options or {}), created_by=created_by,
                created_at=_now(), heartbeat_at=_now(), cancel_requested=False)
        s.add(row)
        try:
            s.commit()
        except IntegrityError:          # the same key won a race: return that batch
            s.rollback()
            again = s.execute(select(B).where(B.batch_key == batch_key)).scalars().first()
            return {"batch": _as_dict(again), "created": False}
        return {"batch": _as_dict(row), "created": True}


def get(batch_id: str) -> Optional[Dict[str, Any]]:
    from sqlalchemy import select

    B = _model()
    with _session() as s:
        row = s.execute(select(B).where(B.batch_id == batch_id)).scalars().first()
        return _as_dict(row) if row is not None else None


def get_by_key(batch_key: str) -> Optional[Dict[str, Any]]:
    from sqlalchemy import select

    B = _model()
    with _session() as s:
        row = s.execute(select(B).where(B.batch_key == batch_key)).scalars().first()
        return _as_dict(row) if row is not None else None


def list_for_project(project_id: str, limit: int = 20) -> List[Dict[str, Any]]:
    from sqlalchemy import select

    B = _model()
    with _session() as s:
        rows = s.execute(select(B).where(B.project_id == project_id)
                         .order_by(B.created_at.desc(), B.id.desc()).limit(limit)).scalars().all()
        return [_as_dict(r) for r in rows]


def open_batch(project_id: str) -> Optional[Dict[str, Any]]:
    """The project's queued or running batch, if any (one at a time per project)."""
    from sqlalchemy import select

    B = _model()
    with _session() as s:
        row = s.execute(select(B).where(B.project_id == project_id, B.status.in_(sorted(BATCH_OPEN)))
                        .order_by(B.created_at.desc()).limit(1)).scalars().first()
        return _as_dict(row) if row is not None else None


def update(batch_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    """Write fields (``items`` is serialised); ``heartbeat`` refreshes heartbeat_at."""
    from sqlalchemy import select

    B = _model()
    with _session() as s:
        row = s.execute(select(B).where(B.batch_id == batch_id)).scalars().first()
        if row is None:
            return None
        if "items" in fields:
            row.items_json = json.dumps(fields.pop("items"))
        if fields.pop("heartbeat", False):
            row.heartbeat_at = _now()
        if fields.pop("finished", False):
            row.finished_at = _now()
        for key, value in fields.items():
            setattr(row, key, value)
        s.commit()
        return _as_dict(row)
