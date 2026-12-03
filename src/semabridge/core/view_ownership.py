"""Cross-project target view ownership detection and explicit takeover guard.

Prevents one project from silently overwriting a target semantic view last
deployed by a different project. Checks:

1. ``snapshots`` (``SnapshotRow`` with ``deployed_at`` set and ``deleted_at`` null),
2. ``run_deploy_events`` (``RunDeployEvent`` with ``action`` in
   ``promoted``/``created``/``replaced``/``takeover`` and ``status == 'ok'``), and
3. the live target view's SemaBridge signature comment (``Created by SemaBridge |
   project=<project_id>``) when deploying to or dry-running against Snowflake.

If another project last deployed the view and takeover was not explicitly
confirmed, deployments raise ``DeploymentError`` naming both the other project
and the target view and instruct the user to rename the view or confirm a
takeover. Dry runs report the same conflict as a structured blocker.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from semabridge.connectors.sql_guard import SEMABRIDGE_SIGNATURE_COMMENT, validate_read_only_sql
from semabridge.core.engine.exceptions import DeploymentError

logger = logging.getLogger(__name__)

VIEW_OWNERSHIP_CONFLICT_CODE = "VIEW_OWNERSHIP_CONFLICT"
_COMMENT_PROJECT_RE = re.compile(
    r"created\s+by\s+semabridge\b.*?\bproject\s*=\s*([^\s|;,\"']+)",
    re.IGNORECASE,
)
_DEPLOY_OWNERSHIP_ACTIONS = frozenset({"promoted", "created", "replaced", "takeover"})


def format_view_signature_comment(project_id: str) -> str:
    """Format the live Snowflake semantic view signature comment."""
    pid = str(project_id or "").strip()
    if not pid:
        return SEMABRIDGE_SIGNATURE_COMMENT
    return f"{SEMABRIDGE_SIGNATURE_COMMENT} | project={pid}"


def parse_view_signature_comment(comment: Optional[str]) -> Optional[str]:
    """Extract the owning project_id from a SemaBridge view signature comment."""
    if not comment:
        return None
    m = _COMMENT_PROJECT_RE.search(str(comment))
    if m:
        val = str(m.group(1) or "").strip()
        return val or None
    return None


def _norm_ident(value: Any) -> str:
    if not value:
        return ""
    return str(value).strip().strip('"').strip("`").upper()


def _parse_qualified_object_name(raw: Optional[str]) -> Tuple[str, str, str]:
    """Parse DB.SCHEMA.VIEW / SCHEMA.VIEW / VIEW into normalized (db, schema, view)."""
    text = str(raw or "").strip()
    if not text:
        return "", "", ""
    parts = [p.strip('"').strip("`").upper() for p in re.findall(r'"[^"]+"|`[^`]+`|[^.]+', text) if p.strip()]
    if len(parts) >= 3:
        return parts[-3], parts[-2], parts[-1]
    if len(parts) == 2:
        return "", parts[0], parts[1]
    return "", "", parts[0]


def _format_qualified_view(database: str, schema: str, view_name: str) -> str:
    parts = [p for p in (database, schema, view_name) if p]
    if len(parts) >= 2:
        return ".".join(f'"{p}"' for p in parts)
    return view_name


def _as_utc(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _scope_matches(expected: str, actual: str) -> bool:
    if not expected or not actual:
        return True
    return expected == actual


@dataclass
class ViewOwnershipConflict:
    other_project_id: str
    other_project_name: str
    view_name: str
    database: str
    schema: str
    qualified_view: str
    sources: List[str]
    last_deployed_at: Optional[str]
    message: str

    def to_blocker_dict(self) -> Dict[str, Any]:
        return {
            "id": f"view_ownership:{self.qualified_view}",
            "type": "view_ownership_conflict",
            "validation_code": VIEW_OWNERSHIP_CONFLICT_CODE,
            "validation_status": "invalid",
            "status": "blocked",
            "source_name": self.view_name,
            "target_name": self.qualified_view,
            "view_name": self.view_name,
            "qualified_view": self.qualified_view,
            "other_project_id": self.other_project_id,
            "other_project_name": self.other_project_name,
            "sources": list(self.sources),
            "last_deployed_at": self.last_deployed_at,
            "validation_message": self.message,
            "message": self.message,
            "resolution_options": ["rename_target_view", "confirm_takeover"],
        }


def resolve_takeover_confirmed(context_or_payload: Any) -> bool:
    """Return True when the caller explicitly confirmed a target view takeover."""
    if isinstance(context_or_payload, dict):
        return bool(
            context_or_payload.get("confirm_view_takeover")
            or context_or_payload.get("takeover_confirmed")
        )
    if bool(getattr(context_or_payload, "confirm_view_takeover", False)):
        return True
    payload = getattr(context_or_payload, "config_payload", None)
    if isinstance(payload, dict) and (
        payload.get("confirm_view_takeover") or payload.get("takeover_confirmed")
    ):
        return True
    cfg = getattr(context_or_payload, "config", None)
    opts = getattr(cfg, "options", None) if cfg is not None else None
    if opts is not None and bool(getattr(opts, "confirm_view_takeover", False)):
        return True
    return False


def _resolve_project_display_name(session: Any, project_id: str) -> str:
    try:
        from semabridge.repository.orm.models import Project

        row = session.get(Project, project_id)
        if row and getattr(row, "name", None):
            return str(row.name)
    except Exception:
        pass
    try:
        from semabridge.api.services import project_shared

        compat = (getattr(project_shared, "_compat_projects", None) or {}).get(project_id)
        if isinstance(compat, dict) and compat.get("name"):
            return str(compat["name"])
    except Exception:
        pass
    return project_id


def fetch_live_snowflake_view_comment(
    sf_config: Any,
    view_name: str,
    *,
    cursor: Any = None,
) -> Optional[str]:
    """Read the live COMMENT on a Snowflake semantic view, or None if absent/unreachable."""
    bare = _parse_qualified_object_name(view_name)[2]
    if not bare:
        return None
    db_name = str(getattr(sf_config, "database", None) or "").strip().strip('"')
    schema_name = str(getattr(sf_config, "schema_name", None) or getattr(sf_config, "schema", None) or "").strip().strip('"')
    escaped = bare.replace("'", "''")
    if db_name and schema_name:
        sql = f'SHOW SEMANTIC VIEWS LIKE \'{escaped}\' IN SCHEMA "{db_name}"."{schema_name}"'
    elif schema_name:
        sql = f'SHOW SEMANTIC VIEWS LIKE \'{escaped}\' IN SCHEMA "{schema_name}"'
    else:
        sql = f"SHOW SEMANTIC VIEWS LIKE '{escaped}'"

    def _query(cur: Any) -> Optional[str]:
        validate_read_only_sql(sql, warn_only=False)
        cur.execute(sql)
        rows = cur.fetchall() or []
        cols = [str(col[0]).lower() for col in (cur.description or [])]
        if "comment" not in cols:
            return None
        comment_idx = cols.index("comment")
        name_idx = cols.index("name") if "name" in cols else None
        for row in rows:
            if name_idx is not None and str(row[name_idx] or "").strip('"').upper() != bare:
                continue
            val = row[comment_idx]
            return str(val) if val is not None else None
        return None

    if cursor is not None:
        try:
            return _query(cursor)
        except Exception as exc:
            logger.debug("Live Snowflake semantic view comment check skipped (%s): %s", bare, exc)
            return None

    if sf_config is None:
        return None
    account = str(getattr(sf_config, "account", None) or "").strip()
    user = str(getattr(sf_config, "user", None) or "").strip()
    if not (account and user):
        return None

    try:
        import snowflake.connector
        from semabridge.connectors.snowflake_connection import get_snowflake_connect_kwargs

        kwargs = get_snowflake_connect_kwargs(sf_config)
        kwargs["session_parameters"] = {"QUERY_TAG": "SemaBridge_ViewOwnershipCheck"}
        conn = snowflake.connector.connect(**kwargs)
        try:
            return _query(conn.cursor())
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("Live Snowflake semantic view comment check skipped (%s): %s", bare, exc)
        return None


def find_target_view_ownership_conflict(
    current_project_id: Optional[str],
    view_name: Optional[str],
    *,
    database: Optional[str] = None,
    schema: Optional[str] = None,
    live_comment: Optional[str] = None,
    sf_config: Any = None,
    cursor: Any = None,
    strict: bool = False,
) -> Optional[ViewOwnershipConflict]:
    """Check whether ``view_name`` was last deployed by a different project.

    Inspects ``snapshots``, ``run_deploy_events``, and (for Snowflake targets)
    the live view's SemaBridge signature comment. Returns None when unowned or
    owned by ``current_project_id``.
    """
    cur_pid = str(current_project_id or "").strip()
    if not cur_pid:
        return None

    parsed_db, parsed_schema, bare_view = _parse_qualified_object_name(view_name)
    if not bare_view:
        return None
    norm_db = _norm_ident(database) or parsed_db
    norm_schema = _norm_ident(schema) or parsed_schema

    snap_owner: Optional[Tuple[datetime, str]] = None
    event_owner: Optional[Tuple[datetime, str, str]] = None
    other_project_name: Optional[str] = None

    try:
        from sqlalchemy import select
        from semabridge.repository.orm.models import RunDeployEvent
        from semabridge.repository.orm.session_factory import db_manager
        from semabridge.repository.orm.snapshot_models import SnapshotRow

        with db_manager.get_session() as session:
            snap_rows = session.execute(
                select(SnapshotRow).where(
                    SnapshotRow.deployed_at.is_not(None),
                    SnapshotRow.deleted_at.is_(None),
                )
            ).scalars().all()
            for row in snap_rows:
                if _norm_ident(getattr(row, "view_name", None)) != bare_view:
                    continue
                if not _scope_matches(norm_db, _norm_ident(getattr(row, "target_database", None))):
                    continue
                if not _scope_matches(norm_schema, _norm_ident(getattr(row, "target_schema", None))):
                    continue
                pid = str(getattr(row, "project_id", "") or "").strip()
                if not pid:
                    continue
                ts = _as_utc(getattr(row, "deployed_at", None) or getattr(row, "timestamp", None))
                if snap_owner is None or ts > snap_owner[0]:
                    snap_owner = (ts, pid)

            event_rows = session.execute(
                select(RunDeployEvent).where(
                    RunDeployEvent.status == "ok",
                )
            ).scalars().all()
            for ev in event_rows:
                action = str(getattr(ev, "action", "") or "").strip().lower()
                if action not in _DEPLOY_OWNERSHIP_ACTIONS:
                    continue
                obj_type = str(getattr(ev, "object_type", "") or "").strip().upper()
                if obj_type and obj_type != "SEMANTIC VIEW":
                    continue
                ev_db, ev_schema, ev_view = _parse_qualified_object_name(getattr(ev, "object_name", None))
                if ev_view != bare_view:
                    continue
                if not _scope_matches(norm_db, ev_db):
                    continue
                if not _scope_matches(norm_schema, ev_schema):
                    continue
                pid = str(getattr(ev, "project_id", "") or "").strip()
                if not pid:
                    continue
                ts = _as_utc(getattr(ev, "created_at", None))
                if event_owner is None or ts > event_owner[0]:
                    event_owner = (ts, pid, action)

            latest_db_owner: Optional[str] = None
            latest_db_ts: Optional[datetime] = None
            db_sources: List[str] = []

            if snap_owner and event_owner:
                if event_owner[0] >= snap_owner[0]:
                    latest_db_owner = event_owner[1]
                    latest_db_ts = event_owner[0]
                    db_sources.append("deploy_events")
                    if snap_owner[1] == latest_db_owner:
                        db_sources.append("snapshots")
                else:
                    latest_db_owner = snap_owner[1]
                    latest_db_ts = snap_owner[0]
                    db_sources.append("snapshots")
                    if event_owner[1] == latest_db_owner:
                        db_sources.append("deploy_events")
            elif snap_owner:
                latest_db_owner = snap_owner[1]
                latest_db_ts = snap_owner[0]
                db_sources.append("snapshots")
            elif event_owner:
                latest_db_owner = event_owner[1]
                latest_db_ts = event_owner[0]
                db_sources.append("deploy_events")

            if live_comment is None and (cursor is not None or sf_config is not None):
                live_comment = fetch_live_snowflake_view_comment(
                    sf_config, bare_view, cursor=cursor,
                )
            comment_owner = parse_view_signature_comment(live_comment)

            effective_owner: Optional[str] = None
            sources: List[str] = []
            if comment_owner and comment_owner != cur_pid:
                effective_owner = comment_owner
                if latest_db_owner == comment_owner:
                    sources.extend(db_sources)
                sources.append("signature_comment")
            elif latest_db_owner and latest_db_owner != cur_pid:
                effective_owner = latest_db_owner
                sources.extend(db_sources)

            if not effective_owner or effective_owner == cur_pid:
                return None

            other_project_name = _resolve_project_display_name(session, effective_owner)
            qualified_view = _format_qualified_view(norm_db, norm_schema, bare_view)
            label = (
                f"'{other_project_name}' (id: {effective_owner})"
                if other_project_name != effective_owner
                else f"'{effective_owner}'"
            )
            message = (
                f"Target view {qualified_view} was last deployed by another project {label}. "
                "Rename the target view or confirm a takeover before deploying."
            )
            return ViewOwnershipConflict(
                other_project_id=effective_owner,
                other_project_name=other_project_name,
                view_name=bare_view,
                database=norm_db,
                schema=norm_schema,
                qualified_view=qualified_view,
                sources=sources,
                last_deployed_at=latest_db_ts.isoformat() if latest_db_ts else None,
                message=message,
            )
    except Exception as exc:
        if strict:
            raise
        logger.warning("View ownership check failed for %s.%s.%s: %s", norm_db, norm_schema, bare_view, exc)
        return None


def record_view_takeover(
    conflict: ViewOwnershipConflict,
    *,
    current_project_id: str,
    run_id: Optional[str],
    model: Optional[str],
) -> int:
    """Persist an explicit takeover event in ``run_deploy_events``."""
    from semabridge.connectors.staged_deploy import persist_deploy_events

    detail = (
        f"Explicit takeover confirmed by project '{current_project_id}' from "
        f"'{conflict.other_project_name}' ({conflict.other_project_id}) on {conflict.qualified_view}"
    )
    return persist_deploy_events(
        [{
            "action": "takeover",
            "object_type": "SEMANTIC VIEW",
            "object_name": conflict.qualified_view,
            "status": "ok",
            "detail": detail,
        }],
        run_id=run_id,
        project_id=current_project_id,
        model=model,
    )


def enforce_target_view_ownership(
    context: Any,
    view_name: Optional[str],
    *,
    database: Optional[str] = None,
    schema: Optional[str] = None,
    sf_config: Any = None,
    cursor: Any = None,
    model_label: Optional[str] = None,
    dry_run: bool = False,
) -> Optional[ViewOwnershipConflict]:
    """Check target view ownership; block or record blocker on dry run."""
    payload = getattr(context, "config_payload", None)
    logical_project_id = str(
        (payload.get("binding_project_id") if isinstance(payload, dict) else None)
        or getattr(context, "project_id", None)
        or ""
    ).strip()
    if not logical_project_id or not view_name:
        return None

    conflict = find_target_view_ownership_conflict(
        logical_project_id,
        view_name,
        database=database,
        schema=schema,
        sf_config=sf_config,
        cursor=cursor,
    )
    if conflict is None:
        if hasattr(context, "view_ownership_conflict"):
            context.view_ownership_conflict = None
        return None

    takeover_confirmed = resolve_takeover_confirmed(context)
    if dry_run:
        if not takeover_confirmed and hasattr(context, "view_ownership_conflict"):
            context.view_ownership_conflict = conflict.to_blocker_dict()
        return conflict

    if not takeover_confirmed:
        raise DeploymentError(conflict.message)

    logger.warning(
        "Explicit takeover confirmed: project '%s' taking over target view %s from '%s' (%s)",
        logical_project_id,
        conflict.qualified_view,
        conflict.other_project_name,
        conflict.other_project_id,
    )
    record_view_takeover(
        conflict,
        current_project_id=logical_project_id,
        run_id=getattr(context, "run_id", None),
        model=model_label,
    )
    return conflict
