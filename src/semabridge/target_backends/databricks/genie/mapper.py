"""Genie messages -> SemaBridge answers. Pure: no I/O. UNCONFIRMED until the probe.

The only place that knows Genie's message and query-result shapes (as
documented): a message has ``status`` and ``attachments``; an attachment holds
``text.content`` (Genie's text answer) and/or ``query`` (``query`` = the SQL,
``description``); the result of a query attachment is fetched separately as a
``statement_response`` (``manifest.schema.columns`` + ``result.data_array``).
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple

from semabridge.ai.analyst.base import AnalystAnswer, Completed, ConversationHandle, Pending, Refused, ResultTable

BACKEND = "databricks_genie"
MAX_ROWS = 1000

COMPLETED = "COMPLETED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"
EXPIRED = "QUERY_RESULT_EXPIRED"
TERMINAL = {COMPLETED, FAILED, CANCELLED, EXPIRED}


def message_state(message: Mapping[str, Any]) -> str:
    return str((message or {}).get("status") or "").upper()


def message_ids(payload: Mapping[str, Any]) -> Tuple[str, str]:
    """(conversation_id, message_id) from a start-conversation / send-message /
    get-message response."""
    p = payload or {}
    msg = p.get("message") if isinstance(p.get("message"), dict) else p
    conv = p.get("conversation_id") or msg.get("conversation_id") or ((p.get("conversation") or {}).get("id"))
    mid = p.get("message_id") or msg.get("message_id") or msg.get("id")
    return str(conv or ""), str(mid or "")


def message_of(payload: Mapping[str, Any]) -> Dict[str, Any]:
    p = payload or {}
    return dict(p["message"]) if isinstance(p.get("message"), dict) else dict(p)


def handle_for(space_id: str, conversation_id: str, message_id: str) -> ConversationHandle:
    return ConversationHandle(backend=BACKEND, ids={"space_id": space_id, "conversation_id": conversation_id,
                                                     "message_id": message_id})


def query_attachment(message: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    for a in (message or {}).get("attachments") or []:
        if isinstance(a, dict) and isinstance(a.get("query"), dict) and a["query"].get("query"):
            return a
    return None


def _text(message: Mapping[str, Any]) -> Optional[str]:
    parts: List[str] = []
    for a in (message or {}).get("attachments") or []:
        text = (a.get("text") or {}).get("content") if isinstance(a, dict) else None
        if text and str(text).strip():
            parts.append(str(text).strip())
    return "\n\n".join(parts) or None


def _safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def result_table(payload: Mapping[str, Any], *, max_rows: int = MAX_ROWS) -> Optional[ResultTable]:
    sr = (payload or {}).get("statement_response") or payload or {}
    manifest = sr.get("manifest") or {}
    columns = tuple(str(c.get("name") or "") for c in ((manifest.get("schema") or {}).get("columns") or []))
    data = (sr.get("result") or {}).get("data_array") or []
    if not columns and not data:
        return None
    rows = tuple(tuple(_safe(v) for v in row) for row in data[:max_rows])
    total = manifest.get("total_row_count")
    total = int(total) if isinstance(total, (int, float)) or str(total or "").isdigit() else None
    truncated = len(data) > max_rows or (total is not None and total > len(rows))
    return ResultTable(columns=columns, rows=rows, truncated=truncated, row_count=total)


def to_answer(message: Mapping[str, Any], handle: ConversationHandle,
              result_payload: Optional[Mapping[str, Any]] = None) -> AnalystAnswer:
    state = message_state(message)
    if state not in TERMINAL:
        return Pending(handle=handle, status=state or "SUBMITTED")
    if state in (FAILED, CANCELLED):
        err = (message or {}).get("error") or {}
        detail = str(err.get("error") or err.get("message") or "").strip() if isinstance(err, dict) else str(err)
        what = "failed" if state == FAILED else "was cancelled"
        return Refused(reason_code=f"genie_{state.lower()}",
                       message=f"Genie {what}" + (f": {detail[:300]}" if detail else "."), handle=handle)
    attachment = query_attachment(message)
    query = (attachment or {}).get("query") or {}
    note = None
    if state == EXPIRED:
        note = "The query result has expired in Genie. Ask the question again to see current data."
    return Completed(handle=handle, text=_text(message), sql=str(query.get("query") or "") or None,
                     sql_description=str(query.get("description") or "") or None,
                     result=result_table(result_payload) if result_payload else None, note=note)
