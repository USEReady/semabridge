"""Bounded LRU + TTL Introspection Cache storing extracted SIRModel objects."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

from semabridge.sir import SIRModel

_IDENTITY_KEYS = (
    "account",
    "host",
    "server_hostname",
    "user",
    "database",
    "catalog",
    "schema",
    "warehouse",
    "workspace_id",
    "dataset_id",
    "pbix_path",
)


def derive_connection_identity(config: Optional[Mapping[str, Any]]) -> str:
    """Derive a deterministic non-secret connection identity string."""
    if not config:
        return "default"
    parts = []
    for k in _IDENTITY_KEYS:
        val = str(config.get(k) or "").strip()
        if val:
            parts.append(f"{k}={val.lower()}")
    return "|".join(parts) if parts else "default"


@dataclass
class _CacheEntry:
    model: SIRModel
    expires_at: float
    project_id: str = ""


class IntrospectionCache:
    """Thread-safe bounded LRU + TTL cache for extracted SIRModel instances."""

    def __init__(self, ttl_seconds: float = 300.0, max_size: int = 128) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self.max_size = max(1, int(max_size))
        self._lock = threading.Lock()
        self._items: "OrderedDict[Tuple[str, str, str], _CacheEntry]" = OrderedDict()

    def get(self, platform: str, conn_id: str, object_key: str) -> Optional[SIRModel]:
        key = (platform.lower(), conn_id, object_key.lower())
        now = time.monotonic()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            if now >= entry.expires_at:
                self._items.pop(key, None)
                return None
            self._items.move_to_end(key)
            return entry.model

    def put(
        self,
        platform: str,
        conn_id: str,
        object_key: str,
        model: SIRModel,
        *,
        project_id: str = "",
    ) -> None:
        key = (platform.lower(), conn_id, object_key.lower())
        expires_at = time.monotonic() + self.ttl_seconds
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
            self._items[key] = _CacheEntry(model=model, expires_at=expires_at, project_id=project_id)
            while len(self._items) > self.max_size:
                self._items.popitem(last=False)

    def invalidate_view(self, platform: str, conn_id: str, object_key: str) -> int:
        key = (platform.lower(), conn_id, object_key.lower())
        with self._lock:
            return 1 if self._items.pop(key, None) is not None else 0

    def invalidate_project(self, project_id: str) -> int:
        if not project_id:
            return 0
        with self._lock:
            victims = [k for k, v in self._items.items() if v.project_id == project_id]
            for k in victims:
                self._items.pop(k, None)
            return len(victims)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


_DEFAULT_CACHE = IntrospectionCache()


def get_introspection_cache() -> IntrospectionCache:
    return _DEFAULT_CACHE


def invalidate_project_cache(project_id: str) -> int:
    return _DEFAULT_CACHE.invalidate_project(project_id)


def clear_cache() -> None:
    _DEFAULT_CACHE.clear()
