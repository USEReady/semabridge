"""Alembic environment: runs against the connection handed over by ``semabridge.store.migrate``."""

from __future__ import annotations

from alembic import context
from sqlalchemy import Connection

from semabridge.store.models import Base

target_metadata = Base.metadata


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


connection = context.config.attributes.get("connection")
if connection is None:
    raise RuntimeError("SemaBridge migrations run via semabridge.store.migrate (no connection supplied).")
_run(connection)
