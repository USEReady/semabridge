"""Row-capped live query results shared by the warehouse plugins.

A result whose rows were cut at the cap says so (``truncated``) all the way to the caller; the cap comes from
the caller (``max_rows``), else the target config's ``max_result_rows``, else ``DEFAULT_MAX_ROWS``.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Mapping, Optional, Sequence

from semabridge.spi import QueryResult

logger = logging.getLogger(__name__)

DEFAULT_MAX_ROWS = 200


def resolve_max_rows(config: Mapping[str, Any], max_rows: Optional[int] = None) -> int:
    value = max_rows if max_rows is not None else int(config.get("max_result_rows") or DEFAULT_MAX_ROWS)
    if value < 1:
        raise ValueError(f"max_result_rows must be a positive integer, got {value}.")
    return value


def capped_result(
    columns: Sequence[str],
    raw_rows: Sequence[Sequence[Any]],
    limit: int,
    sql: str,
    *,
    more_available: bool = False,
    cell: Callable[[Any], Any] = lambda v: v,
) -> QueryResult:
    """Build at most ``limit`` row dicts; ``more_available`` flags rows the server already withheld."""
    rows = tuple({c: cell(v) for c, v in zip(columns, r)} for r in raw_rows[:limit])
    truncated = more_available or len(raw_rows) > limit
    if truncated:
        logger.warning("Query result truncated to %d rows (max_result_rows=%d): %s", len(rows), limit, " ".join(sql.split())[:180])
    return QueryResult(rows=rows, truncated=truncated, row_limit=limit)
