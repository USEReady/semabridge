"""Databricks as the BI-Truth platform under test.

* ``run_sql`` -- one approved statement through the SQL client with its default
  READ guard (anything but a read is refused before it reaches the network).
  Ask AI's own SQL execution stays disabled; this path only runs test SQL.
* ``ask``     -- a NEW Genie conversation per question, polled until done.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List

from semabridge.ai.bi_truth.base import AiAnswer, PlatformRunner, TableResult


class DatabricksTruthRunner(PlatformRunner):
    platform = "databricks"
    ai_label = "Genie"

    def __init__(self, sql_client: Any, conversation: Any, *, row_limit: int = 1000, timeout_seconds: float = 180.0,
                 poll_seconds: float = 2.0, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.sql_client = sql_client
        self.conversation = conversation
        self.row_limit = row_limit
        self.timeout_seconds = timeout_seconds
        self.poll_seconds = poll_seconds
        self._sleep = sleep
        self._clock = clock

    def run_sql(self, sql: str) -> TableResult:
        try:
            res = self.sql_client.execute(sql, row_limit=self.row_limit)
        except Exception as exc:
            return TableResult(error=f"{type(exc).__name__}: {exc}", query=sql)
        columns = [getattr(c, "name", str(c)) for c in (getattr(res, "columns", None) or [])]
        rows = [dict(r) for r in (getattr(res, "rows", None) or [])]
        truncated = bool(getattr(res, "truncated", False)) or len(rows) >= self.row_limit
        return TableResult(columns=columns or (list(rows[0].keys()) if rows else []), rows=rows,
                           truncated=truncated, query=sql)

    def ask(self, question: str, space_id: str) -> AiAnswer:
        from semabridge.ai.analyst.base import Completed, NeedsChoice, Pending, Refused

        try:
            answer = self.conversation.start(space_id, question)
            deadline = self._clock() + self.timeout_seconds
            while isinstance(answer, Pending):
                if self._clock() >= deadline:
                    return AiAnswer(status="timeout", error=f"Genie did not finish within {int(self.timeout_seconds)}s")
                self._sleep(self.poll_seconds)
                answer = self.conversation.poll(answer.handle)
        except Exception as exc:
            return AiAnswer(status="error", error=f"{type(exc).__name__}: {exc}")
        if isinstance(answer, Refused):
            return AiAnswer(status="refused", error=answer.message)
        if isinstance(answer, NeedsChoice):
            return AiAnswer(status="refused", error=answer.message)
        if not isinstance(answer, Completed):
            return AiAnswer(status="error", error=f"unexpected answer type {type(answer).__name__}")
        sql = answer.sql or ""
        if answer.result is None:
            return AiAnswer(status="no_sql" if not sql else "error", sql=sql, text=answer.text or "",
                            error=answer.note or "Genie returned no result rows")
        cols: List[str] = list(answer.result.columns)
        rows: List[Dict[str, Any]] = [dict(zip(cols, r)) for r in answer.result.rows]
        return AiAnswer(status="answered", sql=sql, text=answer.text or "",
                        result=TableResult(columns=cols, rows=rows, truncated=bool(answer.result.truncated),
                                           query=sql))
