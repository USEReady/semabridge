"""Idempotent Control-Plane Column Migration Helper for Existing SQLite/PostgreSQL Stores."""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

_REQUIRED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("sb_projects", "source_account_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ("sb_projects", "target_account_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
    ("sb_drift_events", "resolved", "BOOLEAN NOT NULL DEFAULT FALSE"),
)


def ensure_schema_columns(engine: Engine) -> None:
    """Add newly introduced columns to pre-existing tables without losing user state."""
    insp = inspect(engine)
    existing_tables = set(insp.get_table_names())
    with engine.begin() as conn:
        for table_name, col_name, col_ddl in _REQUIRED_COLUMNS:
            if table_name not in existing_tables:
                continue
            existing_cols = {c["name"] for c in insp.get_columns(table_name)}
            if col_name not in existing_cols:
                conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}"))

