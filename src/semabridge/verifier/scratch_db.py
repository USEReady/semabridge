"""PostgreSQL scratch database for the Dry-Run checks.

Every check opens its own connection and works inside one transaction on TEMPORARY tables, which
only that connection can see. The transaction is always rolled back, so nothing is ever written to
the database and concurrent Dry-Runs cannot see each other's rows. Each test query runs inside a
SAVEPOINT: PostgreSQL refuses further statements in a transaction after an error, and the savepoint
lets the next column or measure be checked after one fails.

The database is configured with ``SEMABRIDGE_VERIFIER_DATABASE_URL`` (environment, else the workspace
``.env``), e.g. ``postgresql://user:password@localhost:5432/semabridge``. It needs only a login that may
create temporary tables (PostgreSQL's default for every user).
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, List, Optional, Sequence, Tuple

import psycopg2
import psycopg2.extras

VERIFIER_URL_ENV = "SEMABRIDGE_VERIFIER_DATABASE_URL"
CONNECT_TIMEOUT_S = 10
STATEMENT_TIMEOUT_MS = 30_000

# Raised by a failing check query; callers record it as a failed check.
VerifierSqlError = psycopg2.Error


def check_error_text(exc: BaseException) -> str:
    """First line of an error (PostgreSQL appends the SQL text and a caret on later lines)."""
    lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
    return lines[0] if lines else type(exc).__name__


class VerifierUnavailableError(RuntimeError):
    """The Dry-Run checks cannot run: no PostgreSQL database is configured or it cannot be reached."""


def _dotenv_value(key: str) -> str:
    path = Path.cwd() / ".env"
    if os.environ.get("SEMABRIDGE_DISABLE_DOTENV") or not path.is_file():
        return ""
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            name, sep, value = raw.strip().partition("=")
            if sep and name.strip() == key and not raw.lstrip().startswith("#"):
                return value.strip().strip('"').strip("'")
    except (OSError, UnicodeDecodeError):
        return ""
    return ""


def verifier_database_url() -> str:
    """libpq URL of the scratch database (an SQLAlchemy ``postgresql+psycopg2://`` URL is accepted)."""
    url = (os.environ.get(VERIFIER_URL_ENV) or _dotenv_value(VERIFIER_URL_ENV)).strip()
    if not url:
        raise VerifierUnavailableError(
            f"Dry-Run checks need PostgreSQL: set {VERIFIER_URL_ENV} "
            "(e.g. postgresql://user:password@localhost:5432/semabridge) in the environment or .env."
        )
    scheme, sep, rest = url.partition("://")
    if not sep or scheme.split("+", 1)[0] not in {"postgresql", "postgres"}:
        raise VerifierUnavailableError(f"{VERIFIER_URL_ENV} must be a postgresql:// URL.")
    return f"postgresql://{rest}"


class ScratchDb:
    """One rolled-back transaction of temporary tables. Use ``open_scratch_db()`` to create one."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Optional[Sequence[Any]] = None) -> None:
        """Setup statement (CREATE / ALTER / INSERT). An error here ends the whole check."""
        with self._conn.cursor() as cur:
            cur.execute(sql, params)

    def insert_rows(self, table_sql: str, rows: Sequence[Sequence[Any]]) -> None:
        """Insert all ``rows`` into ``table_sql`` (already quoted) in one round trip."""
        if not rows:
            return
        with self._conn.cursor() as cur:
            psycopg2.extras.execute_values(cur, f"INSERT INTO {table_sql} VALUES %s", list(rows), page_size=1000)

    def fetchall(self, sql: str) -> List[Tuple[Any, ...]]:
        """Run one check query. On error the transaction is restored and ``VerifierSqlError`` raised."""
        with self._conn.cursor() as cur:
            cur.execute("SAVEPOINT sb_check")
            try:
                cur.execute(sql)
                rows = cur.fetchall() if cur.description else []
            except psycopg2.Error:
                cur.execute("ROLLBACK TO SAVEPOINT sb_check")
                raise
            cur.execute("RELEASE SAVEPOINT sb_check")
            return rows

    def fetchone(self, sql: str) -> Optional[Tuple[Any, ...]]:
        rows = self.fetchall(sql)
        return rows[0] if rows else None


@contextmanager
def open_scratch_db(url: Optional[str] = None) -> Iterator[ScratchDb]:
    """Yield a ``ScratchDb``; everything it created is discarded on exit (rollback, then close)."""
    dsn = url or verifier_database_url()
    try:
        conn = psycopg2.connect(dsn, connect_timeout=CONNECT_TIMEOUT_S, application_name="semabridge-dry-run-check")
    except psycopg2.OperationalError as exc:
        detail = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        raise VerifierUnavailableError(f"Dry-Run checks cannot reach PostgreSQL: {detail}") from exc
    try:
        with conn.cursor() as cur:
            cur.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
            # Temporary tables shadow any real table of the same name; nothing outside pg_temp is touched.
            cur.execute("SET LOCAL search_path = pg_temp")
        yield ScratchDb(conn)
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()
