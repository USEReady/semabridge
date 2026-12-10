"""Thread-safe Snapshot-Scoped Live Query Result Cache shared by Engine & Governance."""

from __future__ import annotations

import threading
import time
from typing import Dict, Optional, Tuple

from semabridge.spi import QueryResult

RESULT_TTL_SECONDS = 15 * 60
_CACHE_LOCK = threading.Lock()
_RESULT_CACHE: Dict[Tuple[str, str, str], Tuple[float, QueryResult]] = {}


def get_cached_result(
    key: Tuple[str, str, str], now: Optional[float] = None
) -> Optional[Tuple[QueryResult, float]]:
    """Return ``(QueryResult, fetched_at)`` if a fresh entry exists for ``key``, else None."""
    ts = time.time() if now is None else now
    with _CACHE_LOCK:
        hit = _RESULT_CACHE.get(key)
    if hit and ts - hit[0] < RESULT_TTL_SECONDS:
        return hit[1], hit[0]
    return None


def put_cached_result(key: Tuple[str, str, str], result: QueryResult, fetched_at: Optional[float] = None) -> None:
    ts = time.time() if fetched_at is None else fetched_at
    with _CACHE_LOCK:
        _RESULT_CACHE[key] = (ts, result)


def invalidate_project_results(project_id: str) -> None:
    """Drop all cached target & source live results belonging to ``project_id``."""
    with _CACHE_LOCK:
        for k in [k for k in _RESULT_CACHE if k[0] in {project_id, f"src:{project_id}"}]:
            _RESULT_CACHE.pop(k, None)

