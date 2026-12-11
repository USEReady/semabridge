"""Materialization SQL for the Power Query Studio: a user-reviewed SELECT body the server wraps in DDL.

The user (or the AI transpiler) supplies only the ``SELECT``/``WITH`` body. The server builds the DDL itself:
``CREATE OR REPLACE VIEW|TABLE <pinned FQN> AS <body>``, where the pinned FQN is the target plugin's own
base-table location for the table (``deployed_names(..).physical_tables``). A user cannot choose the object
being replaced. A full ``CREATE`` statement is accepted only if its object identifier, parsed with the
dialect's quoting and case rules, equals the pinned FQN. Comments, multiple statements, TEMP objects and
mutating keywords are rejected before any check runs.
"""

from __future__ import annotations

import json
import re
from typing import List, Optional, Tuple

from semabridge.sql_ast import SqlDialect

_COMMENT = re.compile(r"--|/\*|\*/|//")
_BODY_START = re.compile(r"^\s*(?:SELECT|WITH)\b", re.IGNORECASE)
_FORBIDDEN = re.compile(
    r"\b(?:DROP|DELETE|TRUNCATE|GRANT|REVOKE|ALTER|MERGE|INSERT|UPDATE|CREATE|CALL|EXECUTE|EXEC|COPY|PUT|"
    r"REMOVE|UNDROP|USE|SET|UNSET|OPTIMIZE|VACUUM|REFRESH|MSCK)\b|\bSYSTEM\$",
    re.IGNORECASE,
)
_DDL_HEAD = re.compile(r"^\s*CREATE\s+OR\s+REPLACE\s+(VIEW|TABLE)\s+", re.IGNORECASE)
_IDENT_PART = re.compile(r'\s*("(?:""|[^"])+"|`(?:``|[^`])+`|[A-Za-z_][A-Za-z0-9_$]*)\s*')


def strip_fences(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:sql|json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt).strip()
    return txt


def _literal_end(sql: str, start: int) -> int:
    """Index just past the literal or quoted identifier opening at ``start``; ValueError if unterminated.

    Handles ``'..'`` (``''`` and backslash escapes), ``".."`` and backtick-quoted identifiers (doubled
    quote escapes) and Snowflake ``$$..$$`` strings, which have no escapes.
    """
    if sql.startswith("$$", start):
        end = sql.find("$$", start + 2)
        if end < 0:
            raise ValueError("Unterminated $$ string in materialization SQL.")
        return end + 2
    quote = sql[start]
    i = start + 1
    while i < len(sql):
        ch = sql[i]
        if quote == "'" and ch == "\\":
            i += 2
            continue
        if ch == quote:
            if i + 1 < len(sql) and sql[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    raise ValueError("Unterminated quoted text in materialization SQL.")


def _blank_strings(sql: str) -> str:
    """The SQL with every string literal and quoted identifier blanked, so checks see only code.

    One left-to-right scan: whichever quote form opens first owns the text up to its own terminator, so a
    quote character inside another literal (e.g. ``$$'$$``) cannot desynchronise the scan.
    """
    out: List[str] = []
    i = 0
    while i < len(sql):
        ch = sql[i]
        # ``$`` is legal inside an unquoted identifier (``a$$``), where ``$$`` does not open a string.
        dollar_quote = sql.startswith("$$", i) and not (i > 0 and (sql[i - 1].isalnum() or sql[i - 1] in "_$"))
        if ch in "'\"`" or dollar_quote:
            i = _literal_end(sql, i)
            out.append("''")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _normalize_part(part: str, dialect: SqlDialect) -> str:
    case_sensitive_quotes = dialect == SqlDialect.SNOWFLAKE
    if part[0] == '"':
        inner = part[1:-1].replace('""', '"')
        return inner if case_sensitive_quotes else inner.lower()
    if part[0] == "`":
        return part[1:-1].replace("``", "`").lower()
    return part.upper() if case_sensitive_quotes else part.lower()


def parse_identifier(text: str, dialect: SqlDialect) -> Tuple[Tuple[str, ...], str]:
    """``(normalized parts, rest of text)`` of a dotted identifier at the start of ``text``.

    Snowflake folds unquoted parts to upper case and keeps quoted parts exact. Databricks identifiers are
    case-insensitive (lower). Raises ValueError when no identifier is found."""
    parts: List[str] = []
    pos = 0
    while True:
        m = _IDENT_PART.match(text, pos)
        if not m:
            raise ValueError("Could not parse the object name in the materialization SQL.")
        parts.append(_normalize_part(m.group(1), dialect))
        pos = m.end()
        if pos < len(text) and text[pos] == ".":
            pos += 1
            continue
        return tuple(parts), text[pos:]


def _reject_unsafe(sql: str) -> str:
    code = _blank_strings(sql)
    if _COMMENT.search(code):
        raise ValueError("SQL comments are not allowed in materialization SQL; remove them and resubmit.")
    if ";" in code:
        raise ValueError("Only a single SELECT statement is allowed.")
    return code


def materialization_body(sql: str, pinned_fqn: str, dialect: SqlDialect) -> str:
    """The validated ``SELECT``/``WITH`` body of ``sql``.

    ``sql`` is either the body itself or a full ``CREATE OR REPLACE VIEW|TABLE <name> AS <body>`` whose
    ``<name>`` must be exactly ``pinned_fqn`` (no TEMP/TEMPORARY or other modifiers)."""
    cleaned = strip_fences(sql).strip().rstrip(";").strip()
    if not cleaned:
        raise ValueError("SQL statement cannot be empty.")
    _reject_unsafe(cleaned)
    head = _DDL_HEAD.match(cleaned)
    if head:
        parts, rest = parse_identifier(cleaned[head.end():], dialect)
        expected, _ = parse_identifier(pinned_fqn, dialect)
        if parts != expected:
            raise ValueError(f"Materialization must create exactly {pinned_fqn}; the SQL creates {'.'.join(parts)}.")
        as_kw = re.match(r"AS\b", rest, flags=re.IGNORECASE)
        if not as_kw:
            raise ValueError("Expected AS <SELECT ...> after the object name.")
        cleaned = rest[as_kw.end():].strip()
    elif re.match(r"^\s*CREATE\b", cleaned, flags=re.IGNORECASE):
        raise ValueError("Only CREATE OR REPLACE VIEW|TABLE of the pinned object is allowed (no TEMP or other modifiers).")
    code = _reject_unsafe(cleaned)
    if not _BODY_START.match(code):
        raise ValueError("The materialization body must be a single SELECT (or WITH ... SELECT) query.")
    if _FORBIDDEN.search(code):
        raise ValueError("Mutating or session SQL keywords are not allowed in the materialization body.")
    return cleaned


def materialization_ddl(mode: str, pinned_fqn: str, body: str) -> str:
    """The only DDL the server executes: ``CREATE OR REPLACE <VIEW|TABLE> <pinned FQN> AS <body>``."""
    kind = "TABLE" if mode == "table" else "VIEW"
    return f"CREATE OR REPLACE {kind} {pinned_fqn} AS\n{body}"


def ddl_prefix(mode: str, pinned_fqn: str) -> str:
    return f"CREATE OR REPLACE {'TABLE' if mode == 'table' else 'VIEW'} {pinned_fqn} AS"


def extract_transpiled_body(raw_response: str, pinned_fqn: str, dialect: SqlDialect) -> Tuple[str, str]:
    """``(body, notes)`` from AI output returned as JSON ``{"sql", "notes"}``, fenced SQL or raw SQL."""
    txt = (raw_response or "").strip()
    if not txt:
        raise ValueError("AI provider returned an empty response. Try again or check Settings → AI Providers.")
    cleaned = strip_fences(txt)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    parsed: Optional[object] = None
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1], strict=False)
        except json.JSONDecodeError:
            parsed = None
    if isinstance(parsed, dict) and parsed.get("sql"):
        return materialization_body(str(parsed["sql"]), pinned_fqn, dialect), str(parsed.get("notes") or "").strip()
    fenced = re.search(r"```(?:sql)?\s*([\s\S]*?)```", txt, flags=re.IGNORECASE)
    candidate = fenced.group(1) if fenced else cleaned
    if not re.match(r"^\s*(?:SELECT|WITH|CREATE)\b", candidate, flags=re.IGNORECASE):
        raise ValueError(f"AI response did not contain JSON or a SELECT query (got: {txt[:160]}).")
    return materialization_body(candidate, pinned_fqn, dialect), ""
