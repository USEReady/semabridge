"""Shared test setup: the Dry-Run checks (semabridge.verifier) run on PostgreSQL.

Tests point the checker at the *test* database: ``SEMABRIDGE_VERIFIER_DATABASE_URL`` if already set
(CI), else ``SEMABRIDGE_TEST_DATABASE_URL`` from the environment or the workspace ``.env``. The checker
only creates temporary tables inside a rolled-back transaction, so nothing is left in that database.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

import pytest

_VERIFIER = "SEMABRIDGE_VERIFIER_DATABASE_URL"
_TEST = "SEMABRIDGE_TEST_DATABASE_URL"


def _dotenv(key: str) -> str:
    path = Path(__file__).resolve().parents[1] / ".env"
    if not path.is_file():
        return ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = raw.strip().partition("=")
        if sep and name.strip() == key:
            return value.strip().strip('"').strip("'")
    return ""


if not os.environ.get(_VERIFIER):
    _url = os.environ.get(_TEST) or _dotenv(_TEST)
    if _url:
        os.environ[_VERIFIER] = _url


@pytest.fixture(scope="module")
def scratch_db() -> Iterator[object]:
    """A rolled-back PostgreSQL transaction for tests that load their own oracle tables."""
    from semabridge.verifier.scratch_db import open_scratch_db

    with open_scratch_db() as db:
        yield db
