"""Compensating Cleanup for Failed Deployment Plans (exact staged-object drops + partial-state report)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

from semabridge.spi.endpoint import SqlExecutorFn

logger = logging.getLogger(__name__)

_CREATE_VIEW_RE = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?P<kind>SEMANTIC\s+VIEW|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(?P<fqn>(?:\"[^\"]+\"|`[^`]+`|[^\s.\"`(]+)(?:\.(?:\"[^\"]+\"|`[^`]+`|[^\s.\"`(]+))*)",
    re.IGNORECASE,
)
_IDENT_RE = re.compile(r"\"([^\"]+)\"|`([^`]+)`|([^\s.\"`]+)")

PROMOTE_RESTORE_NOTE = (
    "Promoted objects listed here were replaced in the target namespace before the failure; "
    "their previous definitions were NOT restored (automatic restore of replaced views is out of scope). "
    "Re-run Sync (or reconcile the plan) to converge the target."
)


@dataclass(frozen=True)
class CreatedObject:
    kind: str  # "VIEW" | "SEMANTIC VIEW"
    fqn: str  # exactly as written in the plan step SQL (quoting preserved)
    parts: Tuple[str, ...]  # normalized (unquoted, lower-cased) name parts


@dataclass(frozen=True)
class CleanupOutcome:
    dropped: Tuple[str, ...]
    errors: Tuple[str, ...]


def _normalize_parts(name: str) -> Tuple[str, ...]:
    return tuple(next(g for g in m.groups() if g is not None).lower() for m in _IDENT_RE.finditer(name))


def parse_created_object(sql: str) -> Optional[CreatedObject]:
    """Object created by a ``CREATE [OR REPLACE] [SEMANTIC] VIEW`` step, else None."""
    match = _CREATE_VIEW_RE.match(sql)
    if not match:
        return None
    kind = " ".join(match.group("kind").upper().split())
    fqn = match.group("fqn")
    return CreatedObject(kind=kind, fqn=fqn, parts=_normalize_parts(fqn))


def is_in_namespace(obj: CreatedObject, namespace: str) -> bool:
    """Exact (quote/case-insensitive) match of the object's container against ``namespace``."""
    ns_parts = _normalize_parts(namespace)
    return bool(ns_parts) and obj.parts[:-1] == ns_parts


def drop_staged_objects(
    staged_sql: Sequence[str],
    staging_namespace: str,
    sql_executor: SqlExecutorFn,
) -> CleanupOutcome:
    """Drop, in reverse creation order, the views that succeeded stage steps created in the staging namespace."""
    dropped: list[str] = []
    errors: list[str] = []
    seen: set[Tuple[str, ...]] = set()
    for sql in reversed(staged_sql):
        obj = parse_created_object(sql)
        if obj is None or obj.parts in seen or not is_in_namespace(obj, staging_namespace):
            continue
        seen.add(obj.parts)
        stmt = f"DROP {obj.kind} IF EXISTS {obj.fqn}"
        try:
            sql_executor(stmt)
            dropped.append(obj.fqn)
            logger.info("Rollback dropped staged %s %s", obj.kind, obj.fqn)
        except Exception as exc:  # executor errors are driver-specific; record every one
            logger.error("Rollback could not drop staged %s %s: %s", obj.kind, obj.fqn, exc)
            errors.append(f"{stmt}: {exc}")
    return CleanupOutcome(dropped=tuple(dropped), errors=tuple(errors))


def promoted_object_name(sql: str, fallback: str) -> str:
    obj = parse_created_object(sql)
    return obj.fqn if obj else fallback
