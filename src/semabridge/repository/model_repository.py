"""
ORM-based Model Repository.

SQLAlchemy 2.0 replacement for DuckDBManager.  Provides identical
public methods but uses the centralized session factory instead of
raw ``duckdb.connect()`` calls.  Supports any SQLAlchemy-compatible
dialect: SQLite (default), PostgreSQL, DuckDB (via duckdb-engine), etc.

Pydantic dataclasses ``Snapshot`` and ``ModelChange`` are re-exported
from :mod:`semabridge.repository.duckdb_manager` for backward
compatibility so that existing imports continue to work.

Usage::

    from semabridge.repository.model_repository import ModelRepository

    repo = ModelRepository()                      # uses centralized URL
    repo = ModelRepository("sqlite:///:memory:")  # tests
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import select, update, delete, and_, or_, func
from sqlalchemy.orm import Session, sessionmaker

from semabridge.repository.orm.base import Base
from semabridge.repository.orm.models import (
    Change,
    ModelVersion,
    Project,
    Run,
    SnapshotRow,
    SourceArtifact,
    SyncConflictRow,
)
from semabridge.utils.logger import get_logger

# Re-export Pydantic models for backward compat
# Import canonical schemas (avoid importing the DuckDB-backed manager)
from semabridge.repository.schemas import ModelChange, Snapshot  # noqa: F401

logger = get_logger(__name__)


def _deserialize_sml_blob(blob: Any) -> Dict[str, Any]:
    """Decode snapshot blob supporting both legacy JSON and canonical YAML."""
    if not blob:
        return {}
    if isinstance(blob, dict):
        return blob
    if isinstance(blob, bytes):
        blob = blob.decode("utf-8", errors="replace")

    text = str(blob)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        pass

    try:
        import yaml

        parsed = yaml.safe_load(text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        logger.warning("Failed to parse snapshot payload as JSON or YAML")
        return {}


def _serialize_sml_blob(sml_json: Optional[Dict[str, Any]]) -> Optional[str]:
    """Serialize snapshot payload as canonical SML YAML when possible.

    Returns `None` when `sml_json` is falsy to allow storing NULL payloads
    for failed sync attempts that didn't produce an extract.
    """
    try:
        from semabridge.formats.sml.models import SMLModel
        from semabridge.formats.sml.serializer import SMLSerializer
        if not sml_json:
            return None

        model = SMLModel.model_validate(sml_json)
        return SMLSerializer.to_yaml(model)
    except Exception:
        return json.dumps(sml_json) if sml_json else None


def _payload_for_snapshot(status: str, sml_json: Optional[Dict[str, Any]]) -> Optional[str]:
    """Return the stored payload for a snapshot row.

    Failed snapshots intentionally persist metadata only, so the semantic
    payload is cleared even if a caller passes one in.
    """
    if str(status or "").strip().lower() == "failed":
        return None
    return _serialize_sml_blob(sml_json)


class _DBAPICursorResult:
    """DuckDB-like execute result wrapper for raw DBAPI cursors.

    Legacy code expects ``conn.execute(...).fetchall()`` to work against the
    repository connection. Psycopg2 connections do not expose ``execute`` on
    the connection itself, so we adapt a cursor into that shape.
    """

    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    def fetchone(self) -> Any:
        return self._cursor.fetchone()

    def fetchall(self) -> Any:
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor)


class _CompatDBAPIConnection:
    """Compatibility wrapper that emulates DuckDB's connection.execute()."""

    def __init__(self, raw_connection: Any) -> None:
        self._raw_connection = raw_connection

    @staticmethod
    def _normalize_sql(sql: str, params: Optional[List[Any]]) -> str:
        if not params or "?" not in sql:
            return sql
        return sql.replace("?", "%s")

    @staticmethod
    def _is_result_read(sql: str) -> bool:
        first = (sql or "").lstrip().split(None, 1)
        if not first:
            return False
        return first[0].upper() in {"SELECT", "WITH", "SHOW", "DESC", "DESCRIBE", "PRAGMA"}

    def execute(self, sql: str, params: Optional[List[Any]] = None) -> _DBAPICursorResult:
        cursor = self._raw_connection.cursor()
        normalized_sql = self._normalize_sql(sql, params)
        if params:
            cursor.execute(normalized_sql, list(params))
        else:
            cursor.execute(normalized_sql)

        # Persist mutations immediately to match the old repository callers,
        # which usually rely on DuckDB autocommit-ish behavior.
        if not self._is_result_read(sql):
            try:
                self._raw_connection.commit()
            except Exception:
                pass

        return _DBAPICursorResult(cursor)

    def close(self) -> None:
        self._raw_connection.close()

    def commit(self) -> None:
        self._raw_connection.commit()

    def rollback(self) -> None:
        self._raw_connection.rollback()


class ModelRepository:
    """SQLAlchemy-backed semantic model repository.

    Drop-in replacement for ``DuckDBManager`` with identical public API.

    Args:
        url_override: Optional SQLAlchemy connection URL.  When *None*
            the centralized session factory (which reads
            ``SEMABRIDGE_DATABASE_URL`` / ``~/.semabridge/config.yaml``)
            is used.
    """

    _schema_init_lock = threading.Lock()
    _schema_initialized_urls: set[str] = set()

    def __init__(self, url_override: Optional[str] = None) -> None:
        # When a url_override is given this instance owns its own engine.
        # When using the shared singleton, we delegate to db_manager on every
        # _session() call so that database rotation is picked up automatically.
        self._url_override = url_override

        if url_override:
            from semabridge.repository.orm.session_factory import db_manager as _dm

            self._engine = _dm.create_db_engine(url_override)
            self._SessionLocal: sessionmaker[Session] = sessionmaker(
                bind=self._engine, expire_on_commit=False
            )
            self._ensure_schema_initialized_once(self._engine)
        else:
            from semabridge.repository.orm.session_factory import db_manager as _dm

            # Eagerly create tables on the current engine.
            # _session() will re-fetch the factory on every call to pick up
            # any subsequent rotation events.
            engine = _dm.get_engine()
            self._engine = engine
            self._ensure_schema_initialized_once(engine)
            self._SessionLocal = _dm.get_session_factory()

    @classmethod
    def _ensure_schema_initialized_once(cls, engine: Any) -> None:
        """Initialize ORM schema once per database URL.

        Repeated create_all calls on DuckDB during concurrent requests can
        trigger nested transaction errors. This guard keeps initialization
        idempotent and process-safe.
        """
        if engine.dialect.name == "snowflake":
            return

        url_key = engine.url.render_as_string(hide_password=True)
        if url_key in cls._schema_initialized_urls:
            return

        with cls._schema_init_lock:
            if url_key in cls._schema_initialized_urls:
                return
            try:
                with engine.begin() as conn:
                    from sqlalchemy import text as _text
                    Base.metadata.create_all(bind=conn)

                    def _col_names(tbl: str) -> set:
                        if conn.dialect.name == "sqlite":
                            rows = conn.execute(_text(f"PRAGMA table_info('{tbl}')")).fetchall()
                            return {r[1] for r in rows}
                        rows = conn.execute(
                            _text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"),
                            {"t": tbl},
                        ).fetchall()
                        return {r[0] for r in rows}

                    def _tbl_exists(tbl: str) -> bool:
                        if conn.dialect.name == "sqlite":
                            return conn.execute(
                                _text("SELECT 1 FROM sqlite_master WHERE type='table' AND name = :t LIMIT 1"),
                                {"t": tbl},
                            ).fetchone() is not None
                        return conn.execute(
                            _text("SELECT 1 FROM information_schema.tables WHERE table_name = :t LIMIT 1"),
                            {"t": tbl},
                        ).fetchone() is not None

                    if _tbl_exists("snapshots"):
                        snapshot_columns = _col_names("snapshots")
                        # Drop stale indexes (ignore errors — DuckDB IF EXISTS is safest)
                        for idx in ("ix_snapshots_trigger", "ix_snapshots_connector"):
                            try:
                                conn.exec_driver_sql(f"DROP INDEX IF EXISTS {idx}")
                            except Exception:
                                pass
                        if "initiated_by" in snapshot_columns:
                            try:
                                conn.exec_driver_sql("ALTER TABLE snapshots DROP COLUMN initiated_by")
                                snapshot_columns.discard("initiated_by")
                            except Exception:
                                pass
                        if "connector_id" in snapshot_columns:
                            try:
                                conn.exec_driver_sql("ALTER TABLE snapshots DROP COLUMN connector_id")
                                snapshot_columns.discard("connector_id")
                            except Exception:
                                pass
                        if "trigger" in snapshot_columns:
                            try:
                                conn.exec_driver_sql("ALTER TABLE snapshots DROP COLUMN trigger")
                                snapshot_columns.discard("trigger")
                            except Exception:
                                pass
                        if "sync_mode" not in snapshot_columns:
                            conn.exec_driver_sql("ALTER TABLE snapshots ADD COLUMN sync_mode VARCHAR(20) NOT NULL DEFAULT 'copy'")
                        if "deployed_at" not in snapshot_columns:
                            ts_type = "TIMESTAMP WITH TIME ZONE" if conn.dialect.name == "postgresql" else "TIMESTAMP"
                            conn.exec_driver_sql(f"ALTER TABLE snapshots ADD COLUMN deployed_at {ts_type}")
                        if "target_database" not in snapshot_columns:
                            conn.exec_driver_sql("ALTER TABLE snapshots ADD COLUMN target_database VARCHAR(255)")
                        if "target_schema" not in snapshot_columns:
                            conn.exec_driver_sql("ALTER TABLE snapshots ADD COLUMN target_schema VARCHAR(255)")
                        if "view_name" not in snapshot_columns:
                            conn.exec_driver_sql("ALTER TABLE snapshots ADD COLUMN view_name VARCHAR(255)")
                    if _tbl_exists("table_bindings"):
                        binding_columns = _col_names("table_bindings")
                        for _bc in ("target_database", "target_schema"):
                            if _bc not in binding_columns:
                                conn.exec_driver_sql(f"ALTER TABLE table_bindings ADD COLUMN {_bc} VARCHAR(255)")
                    if _tbl_exists("runs"):
                        run_columns = _col_names("runs")
                        if "sync_mode" not in run_columns:
                            conn.exec_driver_sql("ALTER TABLE runs ADD COLUMN sync_mode VARCHAR(20) NOT NULL DEFAULT 'copy'")
                cls._schema_initialized_urls.add(url_key)
            except NotImplementedError as e:
                if "Snowflake" in str(e) or "index" in str(e).lower():
                    logger.warning(
                        f"Skipping index creation (not supported on this dialect): {e}"
                    )
                    cls._schema_initialized_urls.add(url_key)
                else:
                    raise
            except Exception as e:
                # If schema check fails due a transient/aborted DuckDB transaction,
                # avoid retrying on every request (which causes repeated 500 noise).
                # Core tables are typically already present after initial bootstrap.
                logger.warning(
                    "Skipping repeated schema initialization for %s due to error: %s",
                    url_key,
                    e,
                )
                cls._schema_initialized_urls.add(url_key)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _session(self) -> Session:
        """Return a new session (caller must close/commit).

        When using the shared ``DatabaseManager`` (no url_override), the
        session factory is re-fetched on every call so that credential
        rotations are transparently picked up without restarting the process.
        """
        if self._url_override:
            return self._SessionLocal()
        # Re-fetch from the DatabaseManager so rotation events are observed.
        from semabridge.repository.orm.session_factory import db_manager as _dm
        return _dm.get_session_factory()()

    def _get_connection(self):
        """Backward-compat shim: return a connection with DuckDB-like execute().

        Allows legacy test code that used DuckDBManager._get_connection()
        to do low-level queries with positional '?' placeholders.

        When the backing engine is PostgreSQL/psycopg2, the raw DBAPI
        connection does not expose ``execute`` on the connection object, so we
        wrap it in a small compatibility adapter.
        """
        if self._url_override:
            raw_connection = self._engine.raw_connection()
        else:
            from semabridge.repository.orm.session_factory import db_manager as _dm
            raw_connection = _dm.get_engine().raw_connection()

        if hasattr(raw_connection, "execute"):
            return raw_connection

        return _CompatDBAPIConnection(raw_connection)

    @staticmethod
    def _row_to_snapshot(row: SnapshotRow) -> Snapshot:
        return Snapshot(
            snapshot_id=row.snapshot_id,
            project_id=row.project_id,
            timestamp=str(row.timestamp),
            version_tag=row.version_tag,
            sml_blob=_deserialize_sml_blob(row.sml_blob),
            status=row.status,
            duration_ms=row.duration_ms,
            error_message=row.error_message,
            run_id=row.run_id,
            sync_mode=getattr(row, 'sync_mode', 'copy'),
        )

    # ------------------------------------------------------------------
    # Project
    # ------------------------------------------------------------------

    def ensure_project(
        self,
        project_id: str,
        name: str,
        workspace_id: str,
        adapter: str = "fabric",
        source_connection: Optional[str] = None,
        connection_tag: Optional[str] = None,
    ) -> None:
        """Ensure the project row exists.

        INSERT-only when the row already exists: parallel model runs share the
        same project_id and DuckDB is single-writer, so an unconditional UPDATE
        on every run causes TransactionContext conflicts at scale.  The project
        name/adapter/connection do not change between runs, so skipping the
        UPDATE is safe.  The UPDATE path is kept for genuine renames (e.g. user
        edits the project name) — callers that need a forced refresh should use
        update_project() directly.

        Retries with exponential back-off are kept as a safety net for the rare
        race on the very first INSERT (two threads both see "not exists" before
        either commits).
        """
        import time
        import random

        _MAX_RETRIES = 8
        _BASE_DELAY = 0.02  # 20 ms initial
        last_exc = None
        for attempt in range(_MAX_RETRIES):
            try:
                with self._session() as session:
                    existing = session.get(Project, project_id)
                    if existing:
                        # Row already present — only update mutable fields that
                        # may have legitimately changed (name rename, new tag).
                        # Do NOT touch last_updated: avoids write contention
                        # when 50 models run in parallel on the same project.
                        changed = False
                        if existing.name != name:
                            existing.name = name
                            changed = True
                        if existing.adapter != adapter:
                            existing.adapter = adapter
                            changed = True
                        if existing.source_connection != source_connection:
                            existing.source_connection = source_connection
                            changed = True
                        if connection_tag and existing.connection_tag != connection_tag:
                            existing.connection_tag = connection_tag
                            changed = True
                        if changed:
                            session.commit()
                        # No write at all when nothing changed — zero contention.
                    else:
                        session.add(
                            Project(
                                project_id=project_id,
                                name=name,
                                workspace_id=workspace_id,
                                adapter=adapter,
                                source_connection=source_connection,
                                last_updated=datetime.now(timezone.utc),
                                connection_tag=connection_tag,
                            )
                        )
                        session.commit()
                return  # success
            except Exception as exc:
                msg = str(exc).lower()
                if "transactioncontext" in msg or "conflict on update" in msg or "unique constraint" in msg:
                    last_exc = exc
                    delay = _BASE_DELAY * (2 ** attempt) + random.uniform(0, 0.01)
                    time.sleep(delay)
                    continue
                raise  # non-conflict — propagate immediately
        raise last_exc  # all retries exhausted

    # ------------------------------------------------------------------
    # Snapshots / version history
    # ------------------------------------------------------------------

    def get_head(self, project_id: str) -> Optional[Snapshot]:
        """Get the latest *successful* snapshot for a project.

        Downstream production code should always use `get_head()` which
        returns the most recent row where `status = 'success'`. Failed
        attempts are still recorded (see `commit_model`) but are excluded
        from the production head lookup to avoid replacing the last
        known-good state.
        """
        with self._session() as session:
            row = (
                session.execute(
                    select(SnapshotRow)
                    .where(
                        and_(
                            SnapshotRow.project_id == project_id,
                            SnapshotRow.status == 'success',
                        )
                    )
                    .order_by(SnapshotRow.timestamp.desc())
                    .limit(1)
                )
                .scalars()
                .first()
            )
            return self._row_to_snapshot(row) if row else None

    def get_snapshot(self, snapshot_id: str) -> Optional[Snapshot]:
        """Get a specific snapshot by ID."""
        with self._session() as session:
            row = session.get(SnapshotRow, snapshot_id)
            return self._row_to_snapshot(row) if row else None

    def get_snapshot_by_tag(
        self, project_id: str, tag: str, include_failed: bool = False
    ) -> Optional[Snapshot]:
        """Get a snapshot by its version tag.

        By default this returns the latest successful snapshot matching the
        tag. Set `include_failed=True` when inspecting failures in the UI
        or runbook tools.
        """
        with self._session() as session:
            q = select(SnapshotRow).where(
                and_(SnapshotRow.project_id == project_id, SnapshotRow.version_tag == tag)
            )
            if not include_failed:
                q = q.where(SnapshotRow.status == 'success')

            row = (
                session.execute(q.order_by(SnapshotRow.timestamp.desc()).limit(1))
                .scalars()
                .first()
            )
            return self._row_to_snapshot(row) if row else None

    def list_snapshots(
        self, project_id: str, limit: int = 10, include_failed: bool = False
    ) -> List[Snapshot]:
        """List snapshots for a project, newest first.

        By default only successful snapshots are returned. Set
        `include_failed=True` to include failed attempts for debugging or
        UI inspection.
        """
        with self._session() as session:
            q = select(SnapshotRow).where(SnapshotRow.project_id == project_id)
            if not include_failed:
                q = q.where(SnapshotRow.status == 'success')

            rows = (
                session.execute(q.order_by(SnapshotRow.timestamp.desc()).limit(limit))
                .scalars()
                .all()
            )
            return [self._row_to_snapshot(r) for r in rows]

    def commit_model(
        self,
        project_id: str,
        sml_json: Optional[Dict[str, Any]] = None,
        tag: Optional[str] = None,
        status: str = "success",
        duration_ms: Optional[int] = None,
        initiated_by: str = "cli",
        run_id: Optional[str] = None,
        sync_mode: str = "copy",
        error_message: Optional[str] = None,
        target_database: Optional[str] = None,
        target_schema: Optional[str] = None,
        view_name: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """Commit a new version of the model.

        Args:
            sync_mode: Sync mode used (copy, upsert, etc.) - v4.3 rollback metadata

        Returns:
            ``(committed: bool, snapshot_id: str)``
        """
        head = self.get_head(project_id)

        changes: List[ModelChange] = []
        # Only compute diffs when we actually have an extracted snapshot.
        if head and sml_json:
            changes = _compute_diff(head.sml_blob, sml_json)
            if not changes and not tag:
                logger.info("No changes detected. Skipping commit.")
                return False, head.snapshot_id
        elif not head:
            logger.info("No previous history. Initial commit.")

        snapshot_id = str(uuid.uuid4())
        timestamp = datetime.now(timezone.utc)

        with self._session() as session:
            session.add(
                SnapshotRow(
                    snapshot_id=snapshot_id,
                    project_id=project_id,
                    timestamp=timestamp,
                    version_tag=tag,
                    sml_blob=_payload_for_snapshot(status, sml_json),
                    status=status,
                    duration_ms=duration_ms,
                    error_message=error_message,
                    run_id=run_id,
                    sync_mode=sync_mode,
                    target_database=target_database,
                    target_schema=target_schema,
                    view_name=view_name,
                )
            )

            for change in changes:
                session.add(
                    Change(
                        change_id=str(uuid.uuid4()),
                        snapshot_id=snapshot_id,
                        object_type=change.object_type,
                        object_name=change.object_name,
                        diff_type=change.diff_type,
                        old_value=json.dumps(change.old_value)
                        if change.old_value
                        else None,
                        new_value=json.dumps(change.new_value)
                        if change.new_value
                        else None,
                    )
                )

            session.commit()

        logger.info(
            "Committed snapshot %s with %d changes (sync_mode=%s)", snapshot_id, len(changes), sync_mode
        )
        return True, snapshot_id

    def update_snapshot_status(
        self,
        snapshot_id: str,
        status: str,
        error_message: Optional[str] = None,
    ) -> bool:
        """Update the persisted status for an existing snapshot."""
        with self._session() as session:
            values: Dict[str, Any] = {"status": status, "error_message": error_message}
            result = session.execute(
                update(SnapshotRow)
                .where(SnapshotRow.snapshot_id == snapshot_id)
                .values(**values)
            )
            session.commit()

        updated = bool(getattr(result, "rowcount", 0))
        if not updated:
            logger.warning(
                "Snapshot %s not found while updating status to %s",
                snapshot_id,
                status,
            )
        return updated

    def get_table_bindings(self, project_id: str, model_key: str) -> Dict[str, str]:
        """Saved dataset_key -> physical table bindings of one project/model."""
        from semabridge.repository.orm.models import TableBinding

        with self._session() as session:
            rows = session.execute(
                select(TableBinding).where(
                    and_(TableBinding.project_id == project_id, TableBinding.model_key == model_key)
                )
            ).scalars().all()
            return {row.dataset_key: row.table_name for row in rows}

    def get_tables_created_by_other_models(self, project_id: str, model_key: str) -> Set[str]:
        """Physical tables (upper-case) that a sync of ANOTHER project/model
        created as its own namespaced table (matched_by "created"). A new
        model must not bind to these by a partial name match."""
        from semabridge.repository.orm.models import TableBinding

        with self._session() as session:
            rows = session.execute(
                select(TableBinding.project_id, TableBinding.model_key, TableBinding.table_name).where(
                    TableBinding.matched_by == "created"
                )
            ).all()
        return {
            str(table).upper() for pid, mkey, table in rows
            if table and not (pid == project_id and mkey == model_key)
        }

    def save_table_bindings(self, project_id: str, model_key: str, bindings: List[Dict[str, Any]]) -> int:
        """Insert or update bindings ({dataset_key, dataset, table, matched_by})."""
        from semabridge.repository.orm.models import TableBinding

        saved = 0
        with self._session() as session:
            for entry in bindings:
                row = session.execute(
                    select(TableBinding).where(
                        and_(
                            TableBinding.project_id == project_id,
                            TableBinding.model_key == model_key,
                            TableBinding.dataset_key == entry["dataset_key"],
                        )
                    )
                ).scalars().first()
                db = (str(entry.get("database") or "").strip().strip('"').upper() or None)
                sc = (str(entry.get("schema") or "").strip().strip('"').upper() or None)
                if row is None:
                    session.add(TableBinding(
                        binding_id=str(uuid.uuid4()),
                        project_id=project_id,
                        model_key=model_key,
                        dataset_key=entry["dataset_key"],
                        dataset_name=entry["dataset"],
                        table_name=entry["table"],
                        target_database=db,
                        target_schema=sc,
                        matched_by=entry.get("matched_by"),
                    ))
                elif (
                    row.table_name != entry["table"]
                    or (db and row.target_database != db)
                    or (sc and row.target_schema != sc)
                ):
                    same_table = row.table_name == entry["table"]
                    row.table_name = entry["table"]
                    if db:
                        row.target_database = db
                    if sc:
                        row.target_schema = sc
                    # Keep "created" ownership when a later sync re-binds the
                    # same placeholder table it created.
                    if not (row.matched_by == "created" and same_table):
                        row.matched_by = entry.get("matched_by")
                    row.updated_at = datetime.now(timezone.utc)
                else:
                    continue
                saved += 1
            session.commit()
        return saved

    def find_other_project_table_bindings(
        self,
        project_id: Optional[str],
        table_names: List[Any],
        database: Optional[str] = None,
        schema: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return saved bindings from OTHER projects pointing to the same physical table.

        ``table_names`` items are bare names (qualified by ``database``/``schema``)
        or ``"DB.SCHEMA.TABLE"`` strings / ``{"table", "database", "schema"}``
        dicts. A match needs the same fully-qualified DB.SCHEMA.TABLE; a table
        with the same name in another database/schema is a different table.
        Bindings saved before database/schema were recorded only match by name
        and are flagged ``qualified=False`` so the caller can say so.
        """
        from semabridge.repository.orm.models import TableBinding

        def _norm(v: Any) -> str:
            return str(v or "").strip().strip('"').upper()

        targets: set = set()
        for t in table_names or []:
            if isinstance(t, dict):
                tb, db, sc = _norm(t.get("table")), _norm(t.get("database") or database), _norm(t.get("schema") or schema)
            else:
                parts = [_norm(p) for p in str(t).split(".") if _norm(p)]
                if not parts:
                    continue
                tb = parts[-1]
                sc = parts[-2] if len(parts) >= 2 else _norm(schema)
                db = parts[-3] if len(parts) >= 3 else _norm(database)
            if tb:
                targets.add((db, sc, tb))
        if not targets:
            return []
        by_name: Dict[str, List[tuple]] = {}
        for db, sc, tb in targets:
            by_name.setdefault(tb, []).append((db, sc))
        with self._session() as session:
            rows = session.execute(select(TableBinding)).scalars().all()
            conflicts: List[Dict[str, Any]] = []
            for row in rows:
                if project_id and str(row.project_id) == str(project_id):
                    continue
                tb = _norm(row.table_name)
                if tb not in by_name:
                    continue
                r_db, r_sc = _norm(getattr(row, "target_database", None)), _norm(getattr(row, "target_schema", None))
                qualified = bool(r_db and r_sc)
                if qualified:
                    match = next(((db, sc) for db, sc in by_name[tb] if db and sc and db == r_db and sc == r_sc), None)
                    if match is None:
                        continue  # same name, different database/schema: another table
                conflicts.append({
                    "project_id": row.project_id,
                    "model_key": row.model_key,
                    "dataset_key": row.dataset_key,
                    "dataset_name": row.dataset_name,
                    "table_name": row.table_name,
                    "database": r_db or None,
                    "schema": r_sc or None,
                    "qualified": qualified,
                    "created_by_other_project": (row.matched_by == "created"),
                })
            return conflicts

    def mark_snapshot_deployed(
        self,
        snapshot_id: str,
        target_database: Optional[str] = None,
        target_schema: Optional[str] = None,
        view_name: Optional[str] = None,
        allow_view_takeover: bool = True,
    ) -> bool:
        """Record that `snapshot_id`'s model was successfully deployed to the target.

        Dry runs are never a baseline and must never have deployed_at set.
        """
        with self._session() as session:
            row_data = session.execute(
                select(SnapshotRow, Run.run_type)
                .outerjoin(Run, Run.run_id == SnapshotRow.run_id)
                .where(SnapshotRow.snapshot_id == snapshot_id)
            ).first()
            if not row_data:
                return False
            row, run_type = row_data
            if str(run_type or "").upper() == "DRY_RUN":
                logger.warning(
                    "Refusing to mark snapshot %s as deployed: created by DRY_RUN",
                    snapshot_id,
                )
                return False

            eff_db_val = str(target_database).strip() if target_database else (row.target_database or "")
            eff_schema_val = str(target_schema).strip() if target_schema else (row.target_schema or "")
            eff_view_val = str(view_name).strip() if view_name else (row.view_name or "")

            # Supersede any prior active deployment (same-project or cross-project)
            # for the same 4-part view key BEFORE setting row.deployed_at, so
            # ux_snapshots_active_deployed_view is never violated by autoflush.
            from sqlalchemy import text

            proj_info = session.execute(
                select(Project.database, Project.schema, Project.adapter).where(
                    Project.project_id == row.project_id
                )
            ).first()
            eff_db = (eff_db_val or (proj_info[0] if proj_info else "") or "").strip().strip('"').strip('`').upper()
            eff_schema = (eff_schema_val or (proj_info[1] if proj_info else "") or "").strip().strip('"').strip('`').upper()
            eff_view = eff_view_val.strip().strip('"').strip('`')
            eff_plat = (
                (session.execute(select(Run.target_type).where(Run.run_id == row.run_id)).scalar_one_or_none() if row.run_id else None)
                or (proj_info[2] if proj_info else None)
                or "snowflake"
            ).strip().lower()

            def _split_view(v: str, d: str, s: str) -> tuple[str, str, str]:
                parts = [p.strip().strip('"').strip('`').upper() for p in str(v or "").split(".") if p.strip()]
                if len(parts) == 3:
                    return parts[0], parts[1], parts[2]
                if len(parts) == 2:
                    return d, parts[0], parts[1]
                return d, s, (parts[0] if parts else "")

            t_db, t_sch, t_view = _split_view(eff_view, eff_db, eff_schema)
            if t_view:
                others = session.execute(
                    select(SnapshotRow, Project.database, Project.schema, Project.adapter, Run.target_type)
                    .outerjoin(Project, Project.project_id == SnapshotRow.project_id)
                    .outerjoin(Run, Run.run_id == SnapshotRow.run_id)
                    .where(
                        SnapshotRow.snapshot_id != row.snapshot_id,
                        SnapshotRow.deleted_at.is_(None),
                        SnapshotRow.deployed_at.isnot(None),
                    )
                ).all()
                superseded_pids: set[str] = set()
                for o_row, o_pdb, o_psch, o_padapt, o_rplat in others:
                    o_plat = str(o_rplat or o_padapt or "snowflake").strip().lower()
                    if o_plat != eff_plat:
                        continue
                    o_db, o_sch, o_view = _split_view(
                        o_row.view_name or "",
                        (o_row.target_database or o_pdb or "").strip().strip('"').strip('`').upper(),
                        (o_row.target_schema or o_psch or "").strip().strip('"').strip('`').upper(),
                    )
                    if (o_db, o_sch, o_view) == (t_db, t_sch, t_view):
                        if o_row.project_id != row.project_id and not allow_view_takeover:
                            full_label = ".".join(p for p in (t_db, t_sch, t_view) if p)
                            raise ValueError(
                                f"View '{full_label}' is already actively deployed by project '{o_row.project_id}'. "
                                f"Retire the duplicate project or pass allow_view_takeover=True."
                            )
                        o_row.deployed_at = None
                        o_row.status = "superseded"
                        if o_row.project_id != row.project_id:
                            superseded_pids.add(o_row.project_id)

                session.flush()

                if superseded_pids:
                    full_label = ".".join(p for p in (t_db, t_sch, t_view) if p)
                    for s_pid in superseded_pids:
                        try:
                            session.execute(
                                text(
                                    "UPDATE run_model_results SET status = 'superseded' "
                                    "WHERE project_id = :pid AND LOWER(status) = 'success' "
                                    "AND UPPER(COALESCE(view_name, '')) LIKE :vpat"
                                ),
                                {"pid": s_pid, "vpat": f"%{t_view}"},
                            )
                        except Exception:
                            pass
                    logger.warning(
                        "Deploy of %s (%s) by project '%s' superseded earlier deployment record(s) held by project(s): %s",
                        full_label,
                        eff_plat,
                        row.project_id,
                        ", ".join(sorted(superseded_pids)),
                    )

            row.deployed_at = datetime.now(timezone.utc)
            if target_database:
                row.target_database = str(target_database).strip()
            if target_schema:
                row.target_schema = str(target_schema).strip()
            if view_name:
                row.view_name = str(view_name).strip()

            proj_obj = session.get(Project, row.project_id)
            if proj_obj is not None:
                if not getattr(proj_obj, "database", None) and t_db:
                    proj_obj.database = t_db
                if not getattr(proj_obj, "schema", None) and t_sch:
                    proj_obj.schema = t_sch

            session.commit()
            return True

    def get_last_deployed_snapshot(
        self,
        project_id: Optional[str] = None,
        model_names: Optional[List[str]] = None,
        target_database: Optional[str] = None,
        target_schema: Optional[str] = None,
        view_name: Optional[str] = None,
        scan_limit: int = 500,
    ) -> Optional[Snapshot]:
        """Latest snapshot deployed to the same target semantic view from ANY SemaBridge project.

        Dry runs are never a baseline and are excluded everywhere, including
        the legacy fallback.
        """
        from semabridge.core.upsert_delta import normalize_model_name
        from semabridge.utils.name_translator import get_target_deployment_name

        wanted = {normalize_model_name(n) for n in (model_names or []) if n}
        norm_view = view_name.strip().upper() if view_name else None
        norm_db = target_database.strip().upper() if target_database else None
        norm_schema = target_schema.strip().upper() if target_schema else None

        if not wanted and not norm_view:
            raise ValueError("No model or view name given to locate the last deployed snapshot")

        with self._session() as session:
            query = (
                select(
                    SnapshotRow,
                    Run.status,
                    Run.target_type,
                    Run.run_type,
                    Project.database,
                    Project.schema,
                )
                .outerjoin(Run, Run.run_id == SnapshotRow.run_id)
                .outerjoin(Project, Project.project_id == SnapshotRow.project_id)
                .where(
                    and_(
                        SnapshotRow.status == 'success',
                        SnapshotRow.deleted_at.is_(None),
                        # Dry runs are never a baseline: exclude DRY_RUN everywhere
                        or_(Run.run_type.is_(None), func.upper(Run.run_type) != 'DRY_RUN'),
                        # Only real successful runs
                        or_(Run.status.is_(None), func.lower(Run.status) == 'success'),
                    )
                )
            )

            # If no target view is specified, fall back to project-scoped lookup
            if not norm_view and project_id:
                query = query.where(SnapshotRow.project_id == project_id)

            rows = session.execute(
                query.order_by(SnapshotRow.timestamp.desc()).limit(scan_limit)
            ).all()

        def _matches(row: SnapshotRow, proj_db: Optional[str], proj_schema: Optional[str]) -> bool:
            # 1. Database & Schema check if target database/schema is provided
            if norm_db:
                cand_db = (row.target_database or proj_db or "").strip().upper()
                if cand_db and cand_db != norm_db:
                    return False
            if norm_schema:
                cand_schema = (row.target_schema or proj_schema or "").strip().upper()
                if cand_schema and cand_schema != norm_schema:
                    return False

            # 2. Check view / model match
            if not row.sml_blob:
                return False
            blob = _deserialize_sml_blob(row.sml_blob)
            if not blob:
                raise ValueError(
                    f"Snapshot {row.snapshot_id} of project {row.project_id} could not be read"
                )

            # Direct view name match
            if norm_view:
                row_vn = (row.view_name or "").strip().upper()
                if row_vn and row_vn == norm_view:
                    return True
                # If view_name was not stored on row, derive it from sml_blob
                derived_vn = get_target_deployment_name(
                    blob.get("unique_name") or blob.get("label") or "model",
                    "snowflake",
                ).strip().upper()
                if derived_vn == norm_view:
                    return True

            # Model name match
            if wanted:
                names = {
                    normalize_model_name(blob.get("unique_name")),
                    normalize_model_name(blob.get("label")),
                }
                if bool(names & wanted):
                    return True

            return False

        # Pass 1: Snapshots explicitly marked deployed_at win
        for row, _status, _target, run_type, proj_db, proj_schema in rows:
            if str(run_type or "").upper() == "DRY_RUN":
                continue
            if row.deployed_at is not None and _matches(row, proj_db, proj_schema):
                return self._row_to_snapshot(row)

        # Pass 2: Legacy fallback for snapshots written before deployed_at column existed
        for row, run_status, target_type, run_type, proj_db, proj_schema in rows:
            if str(run_type or "").upper() == "DRY_RUN":
                continue
            if (
                row.deployed_at is None
                and str(run_status or "").lower() == "success"
                and target_type
                and _matches(row, proj_db, proj_schema)
            ):
                return self._row_to_snapshot(row)

        return None

    def get_project_deployment_info(self, project_id: str) -> Dict[str, Optional[str]]:
        """Resolve fully qualified db.schema.view, deployment status/error, and DDL path from deployment records."""
        import re
        from pathlib import Path
        from sqlalchemy import text

        info: Dict[str, Optional[str]] = {
            "semantic_view": None,
            "view_name": None,
            "database": None,
            "schema": None,
            "platform": None,
            "deploy_error": None,
            "ddl": None,
            "model_name": None,
        }
        if not project_id:
            return info

        pids = [project_id]
        try:
            from semabridge.api.services.project_shared import resolve_canonical_project_id
            c_pid = resolve_canonical_project_id(project_id)
            if c_pid and c_pid not in pids:
                pids.append(c_pid)
        except Exception:
            pass

        def _q_part(part: str) -> str:
            p = str(part or "").strip().strip('"')
            return f'"{p}"' if re.search(r"[^A-Za-z0-9_]", p) else p

        try:
            with self._session() as session:
                rows = session.execute(
                    select(SnapshotRow, Project.database, Project.schema, Project.name, Project.adapter, Run.target_type)
                    .outerjoin(Project, Project.project_id == SnapshotRow.project_id)
                    .outerjoin(Run, Run.run_id == SnapshotRow.run_id)
                    .where(
                        and_(
                            SnapshotRow.project_id.in_(pids),
                            SnapshotRow.deleted_at.is_(None),
                        )
                    )
                    .order_by(SnapshotRow.timestamp.desc())
                    .limit(25)
                ).all()

                for row, proj_db, proj_schema, proj_name, proj_adapter, run_target in rows:
                    if not info["model_name"]:
                        if row.sml_blob:
                            blob = _deserialize_sml_blob(row.sml_blob)
                            if isinstance(blob, dict):
                                info["model_name"] = blob.get("unique_name") or blob.get("label") or proj_name
                        elif proj_name:
                            info["model_name"] = proj_name
                    if not info["deploy_error"] and row.status == "failed" and row.error_message:
                        info["deploy_error"] = row.error_message

                    if row.deployed_at is not None and row.status == "success" and row.view_name:
                        raw_v = row.view_name.strip().strip('"').strip('`')
                        v_parts = [p.strip().strip('"').strip('`') for p in raw_v.split(".") if p.strip()]
                        if len(v_parts) == 3:
                            db = v_parts[0]
                            schema = v_parts[1]
                            view = v_parts[2]
                        elif len(v_parts) == 2:
                            db = row.target_database or proj_db
                            schema = v_parts[0]
                            view = v_parts[1]
                        else:
                            db = row.target_database or proj_db
                            schema = row.target_schema or proj_schema
                            view = v_parts[0] if v_parts else raw_v

                        if (not db or not schema) and pids:
                            try:
                                for candidate_pid in pids:
                                    rmr_ns = session.execute(
                                        text(
                                            "SELECT physical_namespace FROM run_model_results "
                                            "WHERE project_id = :pid AND physical_namespace IS NOT NULL LIMIT 1"
                                        ),
                                        {"pid": candidate_pid},
                                    ).scalar()
                                    if rmr_ns:
                                        ns_parts = [p.strip().strip('"').strip('`') for p in str(rmr_ns).split(".") if p.strip()]
                                        if len(ns_parts) >= 2:
                                            db = db or ns_parts[0]
                                            schema = schema or ns_parts[1]
                                            break
                            except Exception:
                                pass

                        info["database"] = db
                        info["schema"] = schema
                        info["view_name"] = view
                        plat_val = str(run_target or "").strip().lower()
                        if plat_val:
                            info["platform"] = plat_val
                        parts = [_q_part(p) for p in (db, schema, view) if p]
                        info["semantic_view"] = ".".join(parts) if parts else None
                        break

                try:
                    for candidate_pid in pids:
                        rmr = session.execute(
                            text(
                                "SELECT status, view_name, physical_namespace, error_message, model "
                                "FROM run_model_results WHERE project_id = :pid "
                                "ORDER BY created_at DESC LIMIT 1"
                            ),
                            {"pid": candidate_pid},
                        ).fetchone()
                        if rmr:
                            r_status, r_view, r_ns, r_err, r_model = rmr
                            if not info["model_name"] and r_model:
                                info["model_name"] = r_model
                            if not info["deploy_error"] and str(r_status or "").lower() == "failed" and r_err:
                                info["deploy_error"] = r_err
                            if not info["semantic_view"] and str(r_status or "").lower() == "success" and r_view:
                                raw_v = str(r_view or "").strip().strip('"').strip('`')
                                v_parts = [p.strip().strip('"').strip('`') for p in raw_v.split(".") if p.strip()]
                                if len(v_parts) == 3:
                                    db = v_parts[0]
                                    schema = v_parts[1]
                                    pure_view = v_parts[2]
                                    parts = [_q_part(p) for p in (db, schema, pure_view) if p]
                                elif len(v_parts) == 2:
                                    schema = v_parts[0]
                                    pure_view = v_parts[1]
                                    ns_parts = [p.strip().strip('"').strip('`') for p in str(r_ns or "").split(".") if p.strip()]
                                    db = ns_parts[0] if ns_parts else None
                                    parts = [_q_part(p) for p in (db, schema, pure_view) if p]
                                else:
                                    pure_view = v_parts[0] if v_parts else raw_v
                                    ns_parts = [p.strip().strip('"').strip('`') for p in str(r_ns or "").split(".") if p.strip()]
                                    parts = [_q_part(p) for p in (*ns_parts, pure_view) if p]
                                info["semantic_view"] = ".".join(parts) if parts else None
                                info["view_name"] = pure_view
                            if info["semantic_view"]:
                                break
                except Exception:
                    pass
        except Exception as exc:
            logger.debug("Database error resolving project deployment info: %s", exc)

        # Only load DDL and consider semantic view valid if it was confirmed in Snowflake
        if info["semantic_view"]:
            for candidate_pid in pids:
                for candidate in (
                    Path("output") / "reverse" / candidate_pid / "semantic_view.sql",
                    Path("output") / "reverse" / ".staging" / candidate_pid / "semantic_view.sql",
                ):
                    if candidate.is_file():
                        try:
                            info["ddl"] = candidate.read_text(encoding="utf-8")
                            break
                        except Exception:
                            pass
                if info["ddl"]:
                    break

        return info

    def list_project_deployments(
        self,
        project_id: str,
        include_unmanaged: bool = True,
    ) -> List[Dict[str, Any]]:
        """List all deployed views for a project (newest first).

        Each entry returns:
            - database: target database
            - schema: target schema
            - view: base view name
            - semantic_view: fully-qualified name (e.g. '"DB"."SCHEMA"."VIEW"')
            - platform: 'snowflake' | 'databricks'
            - deployed_at: ISO string or None
            - run_id: snapshot run id
            - snapshot_id: snapshot id
            - is_latest: True for the newest deployed view
            - managed: True for views deployed by this project; False for unmanaged views in same schema
        """
        import re
        from sqlalchemy import text, func, or_
        from semabridge.repository.orm.run_models import Run

        if not project_id:
            return []

        pids = [project_id]
        try:
            from semabridge.api.services.project_shared import resolve_canonical_project_id
            c_pid = resolve_canonical_project_id(project_id)
            if c_pid and c_pid not in pids:
                pids.append(c_pid)
        except Exception:
            pass

        def _q_part(part: str) -> str:
            p = str(part or "").strip().strip('"')
            return f'"{p}"' if re.search(r"[^A-Za-z0-9_]", p) else p

        deployments: List[Dict[str, Any]] = []
        seen_views: Set[str] = set()

        proj_db_default: Optional[str] = None
        proj_schema_default: Optional[str] = None
        proj_platform_default = "snowflake"

        try:
            with self._session() as session:
                proj_row = session.execute(
                select(Project.database, Project.schema, Project.adapter)
                .where(Project.project_id.in_(pids))
            ).first()
            if proj_row:
                proj_db_default, proj_schema_default, proj_adapter = proj_row
                if proj_adapter:
                    proj_platform_default = str(proj_adapter).lower()

            rows = session.execute(
                select(
                    SnapshotRow,
                    Project.database,
                    Project.schema,
                    Project.adapter,
                    Run.target_type,
                    Run.run_type,
                )
                .outerjoin(Project, Project.project_id == SnapshotRow.project_id)
                .outerjoin(Run, Run.run_id == SnapshotRow.run_id)
                .where(
                    and_(
                        SnapshotRow.project_id.in_(pids),
                        SnapshotRow.deleted_at.is_(None),
                        SnapshotRow.status == "success",
                        or_(Run.run_type.is_(None), func.upper(Run.run_type) != "DRY_RUN"),
                    )
                )
                .order_by(
                    func.coalesce(SnapshotRow.deployed_at, SnapshotRow.timestamp).desc()
                )
                .limit(100)
            ).all()

            for row, proj_db, proj_schema, proj_adapter, run_target, run_type in rows:
                if str(run_type or "").upper() == "DRY_RUN":
                    continue
                view_name = (row.view_name or "").strip().strip('"').strip('`')
                dep_model_name = None
                if row.sml_blob:
                    blob = _deserialize_sml_blob(row.sml_blob)
                    if isinstance(blob, dict):
                        m_label = blob.get("unique_name") or blob.get("label")
                        if m_label:
                            dep_model_name = str(m_label).strip()
                            if not view_name:
                                from semabridge.converter.model_to_snowflake_semantic_view import get_target_deployment_name
                                view_name = get_target_deployment_name(m_label, "snowflake").strip().strip('"').strip('`')
                if not view_name:
                    continue

                v_parts = [p.strip().strip('"').strip('`') for p in view_name.split(".") if p.strip()]
                if len(v_parts) == 3:
                    db = v_parts[0]
                    schema = v_parts[1]
                    pure_view = v_parts[2]
                elif len(v_parts) == 2:
                    db = row.target_database or proj_db or proj_db_default or ""
                    schema = v_parts[0]
                    pure_view = v_parts[1]
                else:
                    db = row.target_database or proj_db or proj_db_default or ""
                    schema = row.target_schema or proj_schema or proj_schema_default or ""
                    pure_view = v_parts[0] if v_parts else view_name

                view_name = pure_view
                parts = [_q_part(p) for p in (db, schema, pure_view) if p]
                semantic_view = ".".join(parts) if parts else pure_view

                norm_key = f"{db}.{schema}.{pure_view}".upper()
                if norm_key in seen_views:
                    continue
                seen_views.add(norm_key)

                platform = (run_target or proj_adapter or proj_platform_default or "snowflake").lower()
                dep_at = row.deployed_at or row.timestamp
                dep_at_str = dep_at.isoformat() if hasattr(dep_at, "isoformat") else str(dep_at) if dep_at else None

                dep_source_model_id = None
                if dep_model_name:
                    try:
                        from semabridge.ontology.models import model_key
                        dep_source_model_id = model_key(dep_model_name) or None
                    except Exception:
                        dep_source_model_id = None
                if not dep_source_model_id:
                    try:
                        from semabridge.sync.cross_platform import _resolve_logical_model_info
                        dep_source_model_id = _resolve_logical_model_info(row.project_id or project_id).get("logical_model_id") or None
                    except Exception:
                        dep_source_model_id = None

                deployments.append({
                    "database": db,
                    "schema": schema,
                    "view": view_name,
                    "semantic_view": semantic_view,
                    "model_name": dep_model_name,
                    "source_model_id": dep_source_model_id,
                    "logical_model_id": dep_source_model_id,
                    "platform": platform,
                    "deployed_at": dep_at_str,
                    "run_id": row.run_id,
                    "snapshot_id": row.snapshot_id,
                    "is_latest": False,
                    "managed": True,
                })

            try:
                for candidate_pid in pids:
                    rmr_rows = session.execute(
                        text(
                            "SELECT status, view_name, physical_namespace, run_id, created_at "
                            "FROM run_model_results WHERE project_id = :pid AND LOWER(status) = 'success' "
                            "AND view_name IS NOT NULL ORDER BY created_at DESC"
                        ),
                        {"pid": candidate_pid},
                    ).fetchall()
                    for r_status, r_view, r_ns, r_run_id, r_created in rmr_rows:
                        view_name = str(r_view or "").strip().strip('"').strip('`')
                        if not view_name:
                            continue
                        v_parts = [p.strip().strip('"').strip('`') for p in view_name.split(".") if p.strip()]
                        if len(v_parts) == 3:
                            db = v_parts[0]
                            schema = v_parts[1]
                            pure_view = v_parts[2]
                        elif len(v_parts) == 2:
                            ns_parts = [p.strip().strip('"').strip('`') for p in str(r_ns or "").split(".") if p.strip()]
                            db = ns_parts[0] if ns_parts else (proj_db_default or "")
                            schema = v_parts[0]
                            pure_view = v_parts[1]
                        else:
                            pure_view = v_parts[0] if v_parts else view_name
                            ns_parts = [p.strip().strip('"').strip('`') for p in str(r_ns or "").split(".") if p.strip()]
                            db = ns_parts[0] if len(ns_parts) > 1 else (proj_db_default or "")
                            schema = ns_parts[1] if len(ns_parts) > 1 else (ns_parts[0] if ns_parts else (proj_schema_default or ""))
                        view_name = pure_view
                        parts = [_q_part(p) for p in (db, schema, pure_view) if p]
                        semantic_view = ".".join(parts) if parts else pure_view
                        norm_key = f"{db}.{schema}.{pure_view}".upper()
                        if norm_key in seen_views:
                            continue
                        seen_views.add(norm_key)
                        dep_at_str = r_created.isoformat() if hasattr(r_created, "isoformat") else str(r_created) if r_created else None
                        rmr_logical_id = None
                        try:
                            from semabridge.sync.cross_platform import _resolve_logical_model_info
                            rmr_logical_id = _resolve_logical_model_info(candidate_pid).get("logical_model_id") or None
                        except Exception:
                            rmr_logical_id = None
                        deployments.append({
                            "database": db,
                            "schema": schema,
                            "view": view_name,
                            "semantic_view": semantic_view,
                            "logical_model_id": rmr_logical_id,
                            "source_model_id": rmr_logical_id,
                            "platform": proj_platform_default,
                            "deployed_at": dep_at_str,
                            "run_id": r_run_id,
                            "snapshot_id": None,
                            "is_latest": False,
                            "managed": True,
                        })
            except Exception:
                pass
        except Exception as exc:
            logger.debug("Database error listing project deployments: %s", exc)

        # Deduplicate deployments by canonical view name (suffix without quotes/schema)
        # If multiple entries exist for the same canonical view (e.g. bare vs qualified):
        # - keep latest deployed_at
        # - prefer database, schema, and fully-qualified semantic_view if any entry had them
        deduped: List[Dict[str, Any]] = []
        canonical_map: Dict[str, Dict[str, Any]] = {}
        for d in deployments:
            c_name = str(d.get("view") or "").strip().strip('"').split(".")[-1].upper()
            if not c_name:
                continue
            if c_name not in canonical_map:
                entry = dict(d)
                canonical_map[c_name] = entry
                deduped.append(entry)
            else:
                existing = canonical_map[c_name]
                if not (existing.get("database") and existing.get("schema")) and (d.get("database") and d.get("schema")):
                    existing["database"] = d["database"]
                    existing["schema"] = d["schema"]
                    existing["semantic_view"] = d["semantic_view"]
                t_exist = str(existing.get("deployed_at") or "")
                t_new = str(d.get("deployed_at") or "")
                if t_new and (not t_exist or t_new > t_exist):
                    existing["deployed_at"] = d["deployed_at"]
                    if d.get("run_id"):
                        existing["run_id"] = d["run_id"]
                    if d.get("snapshot_id"):
                        existing["snapshot_id"] = d["snapshot_id"]
                if d.get("managed") and not existing.get("managed"):
                    existing["managed"] = True

        deployments = deduped
        deployments.sort(
            key=lambda d: str(d.get("deployed_at") or ""),
            reverse=True,
        )

        if deployments:
            for d in deployments:
                d["is_latest"] = False
            deployments[0]["is_latest"] = True

        if include_unmanaged and (proj_db_default or proj_schema_default):
            try:
                from semabridge.sync.reverse_sync import list_snowflake_semantic_views
                sf_res = list_snowflake_semantic_views(project_id=project_id)
                if sf_res and sf_res.get("snowflake_connected") and sf_res.get("views"):
                    for sv_info in sf_res["views"]:
                        v_name = sv_info.get("name") or ""
                        v_db = sv_info.get("database_name") or proj_db_default or ""
                        v_sch = sv_info.get("schema_name") or proj_schema_default or ""
                        v_canon = v_name.strip().strip('"').split(".")[-1].upper()
                        if v_canon in canonical_map:
                            continue
                        norm_key = f"{v_db}.{v_sch}.{v_name}".upper()
                        if norm_key in seen_views:
                            continue
                        seen_views.add(norm_key)
                        parts = [_q_part(p) for p in (v_db, v_sch, v_name) if p]
                        semantic_view = ".".join(parts) if parts else v_name
                        deployments.append({
                            "database": v_db,
                            "schema": v_sch,
                            "view": v_name,
                            "semantic_view": semantic_view,
                            "platform": "snowflake",
                            "deployed_at": None,
                            "run_id": None,
                            "snapshot_id": None,
                            "is_latest": False,
                            "managed": False,
                        })
            except Exception as ex:
                logger.debug("Failed checking unmanaged semantic views for %s: %s", project_id, ex)

        return deployments

    def validate_project_view(self, project_id: str, view: str) -> str:
        """Validate that a view belongs to project deployments or target schema.

        Returns the normalized semantic_view if valid.
        Raises ValueError if neither deployed by project nor found in its schema.
        """
        if not view or not str(view).strip():
            raise ValueError("View name cannot be empty.")

        target = str(view).strip()
        deployments = self.list_project_deployments(project_id, include_unmanaged=False)

        def _clean_parts(s: str) -> List[str]:
            return [p.strip().strip('"').upper() for p in s.split(".") if p.strip()]

        t_parts = _clean_parts(target)

        def _match_deployments(dep_list: List[Dict[str, Any]]) -> Optional[str]:
            for dep in dep_list:
                sv = dep.get("semantic_view") or ""
                d_parts = _clean_parts(sv)
                v_name = (dep.get("view") or "").strip().strip('"').upper()
                d_schema = (dep.get("schema") or "").strip().strip('"').upper()

                if target.upper() == sv.upper() or target.replace('"', '').upper() == sv.replace('"', '').upper():
                    return dep["semantic_view"]
                if len(t_parts) == 1 and t_parts[0] == v_name:
                    return dep["semantic_view"]
                if len(t_parts) == 2 and t_parts[0] == d_schema and t_parts[1] == v_name:
                    return dep["semantic_view"]
                if len(t_parts) == 3 and t_parts == d_parts:
                    return dep["semantic_view"]
            return None

        matched = _match_deployments(deployments)
        if matched:
            return matched

        with self._session() as session:
            proj = session.execute(
                select(Project.database, Project.schema).where(Project.project_id == project_id)
            ).first()
            if proj:
                p_db = (proj[0] or "").strip().strip('"').upper()
                p_sch = (proj[1] or "").strip().strip('"').upper()
                if len(t_parts) == 3 and p_db and p_sch and t_parts[0] == p_db and t_parts[1] == p_sch:
                    return target
                if len(t_parts) == 2 and p_sch and t_parts[0] == p_sch:
                    return f'"{proj[0]}"."{proj[1]}"."{t_parts[1]}"' if proj[0] else target

        owners: List[str] = []
        with self._session() as session:
            dep_rows = session.execute(
                select(
                    SnapshotRow.project_id,
                    SnapshotRow.view_name,
                    SnapshotRow.target_database,
                    SnapshotRow.target_schema,
                    Project.database,
                    Project.schema,
                )
                .outerjoin(Project, Project.project_id == SnapshotRow.project_id)
                .where(
                    and_(
                        SnapshotRow.project_id != project_id,
                        SnapshotRow.deleted_at.is_(None),
                        SnapshotRow.status == "success",
                    )
                )
            ).all()
            for r_pid, r_vname, r_tdb, r_tsch, p_db, p_sch in dep_rows:
                raw_vn = (r_vname or "").strip().strip('"').strip('`')
                if not raw_vn:
                    continue
                v_parts = _clean_parts(raw_vn)
                if len(v_parts) == 3:
                    r_parts = v_parts
                elif len(v_parts) == 2:
                    r_db = (r_tdb or p_db or "").strip().strip('"').upper()
                    r_parts = [r_db, v_parts[0], v_parts[1]] if r_db else v_parts
                else:
                    r_db = (r_tdb or p_db or "").strip().strip('"').upper()
                    r_sch = (r_tsch or p_sch or "").strip().strip('"').upper()
                    r_parts = [p for p in (r_db, r_sch, v_parts[0]) if p]
                if (
                    (len(t_parts) == 1 and r_parts and t_parts[0] == r_parts[-1])
                    or (len(t_parts) == 2 and len(r_parts) >= 2 and t_parts == r_parts[-2:])
                    or (len(t_parts) == 3 and r_parts == t_parts)
                ):
                    if r_pid and r_pid not in owners:
                        owners.append(r_pid)

        owner_clause = f" (belongs to project(s): {', '.join(owners)})" if owners else ""
        raise ValueError(
            f"View '{view}' is neither deployed by project '{project_id}' nor found in its schema.{owner_clause}"
        )

    def rollback(
        self,
        project_id: str,
        target_snapshot_id: str,
        tag: Optional[str] = None,
    ) -> Tuple[bool, str, List[ModelChange]]:
        """Non-destructive rollback to a previous snapshot.

        Returns:
            ``(success, new_snapshot_id, changes)``
        """
        head = self.get_head(project_id)
        if not head:
            logger.error("No HEAD found for project")
            return False, "", []

        target = self.get_snapshot(target_snapshot_id)
        if not target:
            logger.error("Target snapshot %s not found", target_snapshot_id)
            return False, "", []

        if target.project_id != project_id:
            logger.error(
                "Snapshot %s does not belong to project %s",
                target_snapshot_id,
                project_id,
            )
            return False, "", []

        changes = _compute_diff(head.sml_blob, target.sml_blob)
        rollback_tag = tag or f"rollback_to_{target.version_tag or target_snapshot_id[:8]}"
        committed, new_snapshot_id = self.commit_model(
            project_id, target.sml_blob, rollback_tag
        )

        if committed:
            logger.info(
                "Rolled back to snapshot %s (new snapshot: %s)",
                target_snapshot_id[:12],
                new_snapshot_id[:12],
            )

        return committed, new_snapshot_id, changes

    def compare_versions(
        self, project_id: str, old_snapshot_id: str, new_snapshot_id: str
    ) -> List[Dict[str, Any]]:
        """Compare two versions and return tabular diff rows."""
        old_snap = self.get_snapshot(old_snapshot_id)
        new_snap = self.get_snapshot(new_snapshot_id)

        if not old_snap or not new_snap:
            return []
        if old_snap.project_id != project_id or new_snap.project_id != project_id:
            return []

        changes = _compute_diff(old_snap.sml_blob, new_snap.sml_blob)
        return [
            {
                "object": f"{c.object_type}.{c.object_name}",
                "previous_version": json.dumps(c.old_value, indent=2)
                if c.old_value
                else "—",
                "new_version": json.dumps(c.new_value, indent=2)
                if c.new_value
                else "—",
            }
            for c in changes
        ]

    def compare_versions_markdown(
        self, project_id: str, old_snapshot_id: str, new_snapshot_id: str
    ) -> str:
        """Compare two versions and return a markdown table."""
        diff = self.compare_versions(project_id, old_snapshot_id, new_snapshot_id)
        if not diff:
            return "No changes detected."
        lines = [
            "| Object | Previous Version | New Version |",
            "|--------|------------------|-------------|",
        ]
        for row in diff:
            prev = row["previous_version"].replace("\n", " ").replace("|", "\\|")[:100]
            new = row["new_version"].replace("\n", " ").replace("|", "\\|")[:100]
            lines.append(f"| {row['object']} | {prev} | {new} |")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Source Artifacts
    # ------------------------------------------------------------------

    def persist_source_artifact(
        self,
        run_id: str,
        source_format: Any,
        raw_json: Optional[Dict[str, Any]] = None,
        artifact_type: Optional[str] = None,
        project_id: Optional[str] = None,
        source_type_hint: Optional[str] = None,
        target_type_hint: Optional[str] = None,
        sync_mode: str = "copy",
    ) -> Optional[str]:
        """Persist a source format artifact."""
        if source_format is None and raw_json is None:
            return None

        artifact_id = str(uuid.uuid4())
        timestamp = datetime.now(timezone.utc)

        if raw_json is not None:
            content = raw_json
            source_type = artifact_type or "unknown"
        elif hasattr(source_format, "model_dump"):
            content = source_format.model_dump(mode="json")
            source_type = getattr(source_format, "source_type", "unknown")
        else:
            content = dict(source_format) if hasattr(source_format, "__iter__") else {}
            source_type = getattr(source_format, "source_type", "unknown")

        try:
            with self._session() as session:
                run = session.get(Run, run_id)
                if run is None:
                    if not project_id:
                        logger.error(
                            "Skipping source artifact %s because run %s does not exist and project_id was not provided",
                            artifact_id[:12],
                            run_id[:12],
                        )
                        return None
                    session.add(
                        Run(
                            run_id=run_id,
                            project_id=project_id,
                            started_at=timestamp,
                            status="running",
                            source_type=source_type_hint or source_type,
                            target_type=target_type_hint,
                            sync_mode=sync_mode,
                        )
                    )
                    session.commit()

                session.add(
                    SourceArtifact(
                        artifact_id=artifact_id,
                        run_id=run_id,
                        source_type=source_type,
                        content_json=json.dumps(content),
                        created_at=timestamp,
                    )
                )
                session.commit()

            logger.info(
                "Persisted source artifact %s for run %s",
                artifact_id[:12],
                run_id[:12],
            )
            return artifact_id
        except Exception as exc:
            logger.error("Failed to persist source artifact: %s", exc)
            return None

    def get_source_artifact(self, artifact_id: str) -> Optional[Dict[str, Any]]:
        """Get a source artifact by ID."""
        with self._session() as session:
            row = session.get(SourceArtifact, artifact_id)
            if not row:
                return None
            return {
                "artifact_id": row.artifact_id,
                "run_id": row.run_id,
                "source_type": row.source_type,
                "content": json.loads(row.content_json),
                "created_at": str(row.created_at),
            }

    # ------------------------------------------------------------------
    # Run tracking
    # ------------------------------------------------------------------

    def mark_run_type(self, run_id: str, run_type: str) -> None:
        """Set a run row's run_type (e.g. "DRY_RUN" for engine dry runs)."""
        with self._session() as session:
            session.execute(update(Run).where(Run.run_id == run_id).values(run_type=run_type))
            session.commit()

    def record_run_start(
        self,
        run_id: str,
        project_id: str,
        source_type: str,
        target_type: Optional[str] = None,
        sync_mode: str = "copy",
    ) -> None:
        """Record the start of an execution run (one engine row per model).

        The row is linked to the project run executing it (``parent_run_id``,
        from the per-model log scope set by the sync job) and heartbeated
        until ``record_run_complete`` (see core/run_coordination.py)."""
        from semabridge.core import run_coordination
        from semabridge.core.run_model_logs import current_scope

        timestamp = datetime.now(timezone.utc)
        scope = current_scope()
        parent_run_id = scope[1] if scope and scope[1] and scope[1] != run_id else None
        with self._session() as session:
            existing = session.get(Run, run_id)
            if existing:
                existing.project_id = project_id
                existing.source_type = source_type
                existing.target_type = target_type
                existing.sync_mode = sync_mode
                if not existing.started_at:
                    existing.started_at = timestamp
                if not existing.status:
                    existing.status = "running"
                if parent_run_id and not existing.parent_run_id:
                    existing.parent_run_id = parent_run_id
                existing.heartbeat_at = timestamp
            else:
                session.add(
                    Run(
                        run_id=run_id,
                        project_id=project_id,
                        started_at=timestamp,
                        status="running",
                        source_type=source_type,
                        target_type=target_type,
                        sync_mode=sync_mode,
                        run_kind="model",
                        parent_run_id=parent_run_id,
                        heartbeat_at=timestamp,
                        worker_id=run_coordination.WORKER_ID,
                    )
                )
            session.commit()
        run_coordination.register_live_run(run_id)

    def record_run_complete(
        self,
        run_id: str,
        status: str,
        final_step: int,
        duration_ms: int,
        error_message: Optional[str] = None,
        demo_mode: bool = False,
        demo_masked: bool = False,
    ) -> None:
        """Record the completion of an execution run.

        ``status``/``error_message`` must always be the TRUE outcome — this
        is the durable record demo-mode display masking (see
        ``core/run_helpers.mask_run_for_display``) is never allowed to
        touch. ``demo_mode``/``demo_masked`` are metadata about whether that
        later masking applied, not a place to store a masked value.
        """
        from semabridge.core import run_coordination

        run_coordination.unregister_live_run(run_id)
        timestamp = datetime.now(timezone.utc)
        with self._session() as session:
            session.execute(
                update(Run)
                .where(Run.run_id == run_id)
                .values(
                    completed_at=timestamp,
                    status=status,
                    final_step=final_step,
                    duration_ms=duration_ms,
                    error_message=error_message,
                    demo_mode=demo_mode,
                    demo_masked=demo_masked,
                )
            )
            session.commit()

    def has_any_successful_run(self, project_id: str, exclude_run_id: Optional[str] = None) -> bool:
        """True if any run for `project_id` has ever completed with
        status "success", other than `exclude_run_id` (the run currently
        in progress, if any). Used to distinguish a brand-new project's
        first sync from every subsequent one -- see
        engine/deployment/snowflake.py's options.load_source_data
        first-sync default. ORM-backed (the `runs` table), not the
        in-memory/JSON compat store, so this survives a server restart
        and can't be fooled by that store's own eviction rules.

        Fails closed (returns True, i.e. "assume NOT first sync") on any
        query error -- silently treating an unrelated DB hiccup as "this
        must be a first sync" would auto-enable a real data write with no
        way to confirm it's actually safe to do so.
        """
        try:
            with self._session() as session:
                query = select(Run.run_id).where(
                    Run.project_id == project_id,
                    Run.status == "success",
                )
                if exclude_run_id:
                    query = query.where(Run.run_id != exclude_run_id)
                return session.execute(query.limit(1)).first() is not None
        except Exception:
            logger.warning(
                "has_any_successful_run query failed for project %s; "
                "assuming a prior successful run exists (fail closed).",
                project_id, exc_info=True,
            )
            return True

    # ------------------------------------------------------------------
    # Conflicts
    # ------------------------------------------------------------------
 
    def record_sync_conflict(
        self,
        run_id: Optional[str],
        model_name: str,
        change_type: str,
        severity: str,
        description: str,
        source_value: Optional[str] = None,
        target_value: Optional[str] = None,
        job_id: Optional[str] = None,
        item_id: Optional[str] = None,
    ) -> str:
        """Record a sync conflict."""
        conflict_id = str(uuid.uuid4())
        with self._session() as session:
            session.add(
                SyncConflictRow(
                    conflict_id=conflict_id,
                    run_id=run_id,
                    job_id=job_id,
                    item_id=item_id,
                    model_name=model_name,
                    change_type=change_type,
                    severity=severity,
                    description=description,
                    source_value=source_value,
                    target_value=target_value,
                )
            )
            session.commit()
        return conflict_id
 
    def get_sync_conflicts(self, run_id: str) -> List[Dict[str, Any]]:
        """Get conflicts for a specific run."""
        with self._session() as session:
            rows = (
                session.execute(
                    select(SyncConflictRow)
                    .where(SyncConflictRow.run_id == run_id)
                )
                .scalars()
                .all()
            )
            return [
                {
                    "conflict_id": r.conflict_id,
                    "model_name": r.model_name,
                    "change_type": r.change_type,
                    "severity": r.severity,
                    "description": r.description,
                    "source_value": r.source_value,
                    "target_value": r.target_value,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Per-Model Version Control  (REQ-VC-001 / REQ-VC-002 / REQ-VC-003)
    # ------------------------------------------------------------------

    def insert_model_version(
        self,
        model_id: str,
        workspace_id: str,
        snapshot: Dict[str, Any],
        author: str = "system",
        change_summary: Optional[str] = None,
        version_tag: Optional[str] = None,
        is_rollback: bool = False,
        rollback_from_version: Optional[str] = None,
    ) -> str:
        """Insert or upsert a model version row."""
        timestamp = datetime.now(timezone.utc)
        osi_snapshot = _try_convert_to_osi(snapshot)

        with self._session() as session:
            # Upsert: overwrite same tag if non-rollback
            if version_tag and not is_rollback:
                existing = session.execute(
                    select(ModelVersion)
                    .where(
                        and_(
                            ModelVersion.model_id == model_id,
                            ModelVersion.workspace_id == workspace_id,
                            ModelVersion.version_tag == version_tag,
                            ModelVersion.is_rollback == False,
                        )
                    )
                    .limit(1)
                ).scalars().first()

                if existing:
                    existing.snapshot = json.dumps(osi_snapshot)
                    existing.change_summary = change_summary
                    existing.author = author
                    existing.created_at = timestamp
                    session.commit()
                    logger.info(
                        "Updated existing version %s tag=%s for model=%s",
                        existing.version_id[:8],
                        version_tag,
                        model_id,
                    )
                    return existing.version_id

            version_id = str(uuid.uuid4())
            session.add(
                ModelVersion(
                    version_id=version_id,
                    model_id=model_id,
                    workspace_id=workspace_id,
                    author=author,
                    created_at=timestamp,
                    change_summary=change_summary,
                    snapshot=json.dumps(osi_snapshot),
                    version_tag=version_tag,
                    is_rollback=is_rollback,
                    rollback_from_version=rollback_from_version,
                )
            )
            session.commit()

        tag_str = f" tag={version_tag}" if version_tag else ""
        logger.info(
            "Committed model version %s%s for model=%s workspace=%s",
            version_id[:8],
            tag_str,
            model_id,
            workspace_id,
        )
        return version_id

    def list_model_versions(
        self,
        model_id: str,
        workspace_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """List version history for a model, newest first."""
        with self._session() as session:
            stmt = (
                select(ModelVersion)
                .where(ModelVersion.model_id == model_id)
                .order_by(ModelVersion.created_at.desc())
                .limit(limit)
            )
            if workspace_id:
                stmt = stmt.where(ModelVersion.workspace_id == workspace_id)

            rows = session.execute(stmt).scalars().all()
            return [
                {
                    "version_id": r.version_id,
                    "model_id": r.model_id,
                    "workspace_id": r.workspace_id,
                    "author": r.author,
                    "timestamp": str(r.created_at),
                    "description": r.change_summary,
                    "version_tag": r.version_tag,
                    "is_rollback": bool(r.is_rollback),
                    "rollback_from_version": r.rollback_from_version,
                }
                for r in rows
            ]

    def delete_model_versions(
        self,
        model_id: str,
        workspace_id: Optional[str] = None,
    ) -> int:
        """Delete all version rows for a model."""
        with self._session() as session:
            stmt = delete(ModelVersion).where(ModelVersion.model_id == model_id)
            if workspace_id:
                stmt = stmt.where(ModelVersion.workspace_id == workspace_id)
            result = session.execute(stmt)
            session.commit()
            deleted = result.rowcount or 0
            logger.info("Deleted %d version(s) for model=%s", deleted, model_id)
            return deleted

    def get_model_version_snapshot(
        self, version_id: str
    ) -> Optional[Dict[str, Any]]:
        """Retrieve the full snapshot dict for a specific version."""
        with self._session() as session:
            row = session.get(ModelVersion, version_id)
            return json.loads(row.snapshot) if row else None

    def compare_model_versions_tabular(
        self, version_id_old: str, version_id_new: str
    ) -> List[Dict[str, Any]]:
        """Compare two model versions and produce a tabular diff."""
        old_snap = self.get_model_version_snapshot(version_id_old)
        new_snap = self.get_model_version_snapshot(version_id_new)
        if not old_snap or not new_snap:
            return []

        old_tag = self._get_version_tag(version_id_old) or version_id_old[:8]
        new_tag = self._get_version_tag(version_id_new) or version_id_new[:8]

        results: List[Dict[str, Any]] = []
        for c in _compute_diff(old_snap, new_snap):
            results.append(
                {
                    "object_name": c.object_name,
                    "object_type": c.object_type,
                    "property": c.diff_type,
                    "old_value": json.dumps(c.old_value) if c.old_value else None,
                    "old_version_tag": old_tag,
                    "new_value": json.dumps(c.new_value) if c.new_value else None,
                    "new_version_tag": new_tag,
                    "change_type": c.diff_type,
                }
            )
        return results

    def _get_version_tag(self, version_id: str) -> Optional[str]:
        """Fetch the version_tag for a given version_id."""
        with self._session() as session:
            row = session.get(ModelVersion, version_id)
            return row.version_tag if row else None

    def rollback_model_version(
        self,
        model_id: str,
        target_version_id: str,
        workspace_id: str,
        author: str = "system",
    ) -> str:
        """Non-destructive rollback — creates a new version from target."""
        old_snapshot = self.get_model_version_snapshot(target_version_id)
        if old_snapshot is None:
            raise ValueError(f"Version {target_version_id} not found")

        target_tag = self._get_version_tag(target_version_id) or target_version_id[:8]
        new_version_id = self.insert_model_version(
            model_id=model_id,
            workspace_id=workspace_id,
            snapshot=old_snapshot,
            author=author,
            change_summary=f"Rollback to version {target_tag}",
            is_rollback=True,
            rollback_from_version=target_version_id,
        )
        logger.info(
            "Rolled back model=%s to version %s → new version %s",
            model_id,
            target_tag,
            new_version_id[:8],
        )
        return new_version_id

    # ------------------------------------------------------------------
    # Legacy compatibility: thread cursor (no-op under ORM)
    # ------------------------------------------------------------------

    def get_thread_cursor(self) -> "Session":
        """Return a new SQLAlchemy session (replaces DuckDB cursor API).

        .. deprecated::
            Direct session usage is preferred.  This shim exists so that
            code that called ``db_manager.get_thread_cursor()`` continues
            to work.
        """
        return self._session()


# =============================================================================
# Module-level pure-Python helpers (shared with DuckDBManager)
# =============================================================================

def _compute_diff(
    old_json: Dict[str, Any], new_json: Dict[str, Any]
) -> List[ModelChange]:
    """Compute diff between two SML JSON objects."""
    EXCLUDE_FIELDS = {
        "created_at",
        "modified_at",
        "confidence",
        "row_count",
        "run_id",
        "snapshot_id",
        "timestamp",
        "duration_ms",
    }

    def normalize_value(v: Any) -> Any:
        if isinstance(v, list):
            try:
                return sorted(v, key=str)
            except TypeError:
                return v
        return v

    def normalize_item(item: Dict[str, Any]) -> Dict[str, Any]:
        return {k: normalize_value(v) for k, v in item.items() if k not in EXCLUDE_FIELDS}

    def index_by_name(items: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        return {item["unique_name"]: item for item in items}

    section_map = {
        "metrics": "metric",
        "dimensions": "dimension",
        "datasets": "dataset",
        "relationships": "relationship",
    }

    changes: List[ModelChange] = []
    for section, type_name in section_map.items():
        old_items = index_by_name(old_json.get(section, []))
        new_items = index_by_name(new_json.get(section, []))

        for key in set(old_items) | set(new_items):
            if key not in old_items:
                changes.append(
                    ModelChange(
                        object_type=type_name,
                        object_name=key,
                        diff_type="ADDED",
                        new_value=new_items[key],
                    )
                )
            elif key not in new_items:
                changes.append(
                    ModelChange(
                        object_type=type_name,
                        object_name=key,
                        diff_type="DELETED",
                        old_value=old_items[key],
                    )
                )
            else:
                old_n = normalize_item(old_items[key])
                new_n = normalize_item(new_items[key])
                if json.dumps(old_n, sort_keys=True) != json.dumps(new_n, sort_keys=True):
                    changes.append(
                        ModelChange(
                            object_type=type_name,
                            object_name=key,
                            diff_type="MODIFIED",
                            old_value=old_items[key],
                            new_value=new_items[key],
                        )
                    )
    return changes


def _try_convert_to_osi(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Attempt to serialise snapshot into OSI spec format."""
    if "datasets" in snapshot and "unique_name" in snapshot:
        return snapshot
    try:
        from semabridge.converter.sml_to_osi import SMLToOSIConverter
        from semabridge.sml.models import SMLModel

        sml = SMLModel(**snapshot)
        converter = SMLToOSIConverter()
        osi_model = converter.to_osi(sml)
        return osi_model.model_dump(mode="json")
    except Exception as exc:
        logger.debug("OSI conversion skipped (storing raw): %s", exc)
        return snapshot
