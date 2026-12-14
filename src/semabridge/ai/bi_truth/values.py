"""One value normaliser for every side of a BI-Truth comparison (review fixes B1-B4).

The sides arrive in different shapes: Power BI (ADOMD values, entered values,
approved baselines from JSON), the metric view's SQL (Python ``Decimal`` /
``date`` / ``datetime`` from the Databricks client) and Genie (text). Before they
are compared -- and before they are stored -- each side goes through
``ValueNormalizer`` so that:

* **decimals stay exact** (B1): a ``Decimal`` is never turned into a float; a
  measure value is kept as its exact decimal text (``"1250.50"``), which the
  comparator reads as a number;
* **every source is treated the same** (B2): the same rules for Power BI, the
  view's SQL, Genie and baselines;
* **dates follow the column's meaning** (B3): a midnight date-time equals a date
  only when the breakdown column is a DATE column; for a TIMESTAMP column the time
  part always counts;
* **nothing is silently stringified** (B4): a value of a type we don't know is an
  explicit error for that side ("unsupported value type ..."), never ``str(x)``.

Breakdown (dimension) values are made comparable by the column's kind: numbers
in canonical form (``1.50`` == ``1.5``), dates and timestamps in ISO form,
true/false as booleans, text unchanged.
"""

from __future__ import annotations

import math
import re
from dataclasses import replace
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from semabridge.ai.bi_truth.base import TableResult
from semabridge.ai.bi_truth.checks import DIM, VALUE, _norm

DATE, TIMESTAMP, NUMBER, BOOL, TEXT = "date", "timestamp", "number", "bool", "text"

_NUMBER_TYPES = ("INT", "BIGINT", "SMALLINT", "TINYINT", "LONG", "SHORT", "BYTE", "DOUBLE", "FLOAT", "DECIMAL",
                 "NUMERIC", "REAL")
_ISO = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(\.\d+)?)?)?\s*(Z|[+-]\d{2}:?\d{2})?\s*$")
_PLAIN_NUMBER = re.compile(r"^\s*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?\s*$")


class UnsupportedValue(ValueError):
    """A value whose type BI-Truth does not know how to compare."""


def kind_of_type(type_name: Optional[str]) -> Optional[str]:
    """The comparison kind of a Unity Catalog / Spark SQL type name (None: unknown)."""
    t = str(type_name or "").strip().upper()
    if not t:
        return None
    if t == "DATE":
        return DATE
    if t.startswith("TIMESTAMP"):
        return TIMESTAMP
    if t.startswith(_NUMBER_TYPES):
        return NUMBER
    if t in ("BOOLEAN", "BOOL"):
        return BOOL
    if t.startswith(("STRING", "VARCHAR", "CHAR")):
        return TEXT
    return None


def infer_kind(result: Optional[TableResult]) -> Optional[str]:
    """The breakdown column's kind from the TYPED values the view's SQL returned
    (used for questions saved before the column type was recorded)."""
    if result is None or result.error:
        return None
    for row in result.rows:
        v = next((val for k, val in row.items() if _norm(k) == DIM), None) if isinstance(row, dict) else None
        if v is None:
            continue
        if isinstance(v, bool):
            return BOOL
        if isinstance(v, datetime):
            return TIMESTAMP
        if isinstance(v, date):
            return DATE
        if isinstance(v, (int, float, Decimal)):
            return NUMBER
        return TEXT
    return None


def _decimal_text(d: Decimal) -> str:
    """Exact decimal text without exponent: Decimal('1250.50') -> '1250.50'."""
    if not d.is_finite():
        raise UnsupportedValue(f"non-finite decimal {d}")
    return format(d, "f")


def _canonical_number(v: Any) -> str:
    """1.50 / 1.5 / Decimal('1.500') / '1.5' -> '1.5'; 2024 / 2024.0 -> '2024'."""
    if isinstance(v, float):
        if not math.isfinite(v):
            raise UnsupportedValue(f"non-finite number {v!r}")
        d = Decimal(repr(v))
    elif isinstance(v, (int, Decimal)):
        d = Decimal(v)
    else:
        d = Decimal(str(v).strip())
    if not d.is_finite():
        raise UnsupportedValue(f"non-finite number {v!r}")
    d = d.normalize()
    text = format(d, "f")
    return "0" if text in ("-0", "") else text


def _parse_iso(text: str) -> Optional[datetime]:
    m = _ISO.match(text)
    if not m:
        return None
    day, hh, mm, ss, frac, tz = m.groups()
    y, mo, d = (int(x) for x in day.split("-"))
    micro = int(round(float(frac) * 1_000_000)) if frac else 0
    dt = datetime(y, mo, d, int(hh or 0), int(mm or 0), int(ss or 0), min(micro, 999_999))
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        hours, minutes = int(tz[1:3]), int(tz[-2:])
        from datetime import timedelta

        dt = (dt - sign * timedelta(hours=hours, minutes=minutes))          # to UTC
    return dt


def _as_utc_naive(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _timestamp_text(dt: datetime) -> str:
    dt = _as_utc_naive(dt)
    return dt.isoformat(sep=" ", timespec="microseconds" if dt.microsecond else "seconds")


def _value_to_json(v: Any) -> Any:
    """A measure value, JSON-safe and exact."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v
    if isinstance(v, Decimal):
        return _decimal_text(v)
    if isinstance(v, datetime):
        return _timestamp_text(v)
    if isinstance(v, date):
        return v.isoformat()
    raise UnsupportedValue(f"unsupported value type {type(v).__name__}")


def _dim(v: Any, kind: Optional[str]) -> Any:
    """A breakdown value in the comparable form for its column kind."""
    if v is None:
        return None
    if kind == DATE:
        if isinstance(v, datetime):
            dt = _as_utc_naive(v) if v.tzinfo else v
            return dt.date().isoformat() if dt.time() == time(0) else _timestamp_text(dt)
        if isinstance(v, date):
            return v.isoformat()
        if isinstance(v, str):
            dt = _parse_iso(v)
            if dt is not None:
                return dt.date().isoformat() if dt.time() == time(0) else _timestamp_text(dt)
            return v
    elif kind == TIMESTAMP:
        if isinstance(v, datetime):
            return _timestamp_text(v)
        if isinstance(v, date):
            return _timestamp_text(datetime(v.year, v.month, v.day))
        if isinstance(v, str):
            dt = _parse_iso(v)
            return _timestamp_text(dt) if dt is not None else v
    elif kind == NUMBER:
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float, Decimal)) or (isinstance(v, str) and _PLAIN_NUMBER.match(v)):
            try:
                return _canonical_number(v)
            except (InvalidOperation, ValueError):
                return v
        if isinstance(v, str):
            return v
    elif kind == BOOL:
        if isinstance(v, bool):
            return v
        if isinstance(v, str) and v.strip().lower() in ("true", "false"):
            return v.strip().lower() == "true"
        if isinstance(v, (int, Decimal)) and v in (0, 1):
            return bool(v)
    # text, or kind unknown: no meaning is assumed; only make the value JSON-safe and exact
    if isinstance(v, Decimal):
        return _canonical_number(v)
    if isinstance(v, datetime):
        return _timestamp_text(v)
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (str, bool, int, float)):
        return v
    raise UnsupportedValue(f"unsupported value type {type(v).__name__} in the breakdown")


class ValueNormalizer:
    """Databricks BI-Truth: makes each side comparable and storable (see module doc)."""

    def kind_for(self, case: Dict[str, Any], typed_side: Optional[TableResult]) -> Optional[str]:
        dim = case.get("dimension") or {}
        return kind_of_type(dim.get("type")) or infer_kind(typed_side)

    def __call__(self, result: Optional[TableResult], *, sliced: bool, kind: Optional[str],
                 label: str = "") -> Optional[TableResult]:
        if result is None or result.error:
            return result
        rows: List[Dict[str, Any]] = []
        try:
            for row in result.rows:
                if not isinstance(row, dict):
                    raise UnsupportedValue(f"unsupported row type {type(row).__name__}")
                out = {}
                for key, value in row.items():
                    if sliced and _norm(key) == DIM:
                        out[key] = _dim(value, kind)
                    else:
                        out[key] = _value_to_json(value)
                rows.append(out)
        except UnsupportedValue as exc:
            return replace(result, rows=[], error=f"{label or 'a side'}: {exc}")
        return replace(result, rows=rows)
