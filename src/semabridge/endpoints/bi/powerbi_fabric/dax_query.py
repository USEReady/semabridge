"""Safe DAX query text for live metric reads (identifiers and strings escaped, never spliced raw)."""

from __future__ import annotations

import re
from typing import Optional, Sequence

_QUALIFIED_COLUMN = re.compile(r"'((?:[^']|'')+)'\[((?:[^\]]|\]\])+)\]")
_BARE_QUALIFIED = re.compile(r"([A-Za-z_][\w ]*)\[([^\[\]]+)\]")


def dax_string(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def dax_measure_ref(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def dax_column_ref(table: str, column: str) -> str:
    return "'" + table.replace("'", "''") + "'[" + column.replace("]", "]]") + "]"


def _dimension(raw: str) -> str:
    """Accept ``'Table'[Column]``, ``Table[Column]`` or ``Table.Column`` and re-emit it fully escaped."""
    text = raw.strip()
    quoted = _QUALIFIED_COLUMN.fullmatch(text)
    if quoted:
        return dax_column_ref(quoted.group(1).replace("''", "'"), quoted.group(2).replace("]]", "]"))
    bare = _BARE_QUALIFIED.fullmatch(text)
    if bare:
        return dax_column_ref(bare.group(1).strip(), bare.group(2))
    if "." in text and "[" not in text and "'" not in text:
        table, column = text.split(".", 1)
        return dax_column_ref(table.strip(), column.strip())
    raise ValueError(f"DAX dimension must be a Table[Column] reference, got {raw!r}.")


def build_dax_metric_query(metric_ids: Sequence[str], dimensions: Sequence[str] = (), where_sql: Optional[str] = None) -> str:
    if where_sql:
        raise ValueError("DAX metric queries do not accept a SQL WHERE clause.")
    if not metric_ids:
        raise ValueError("At least one measure is required.")
    measures = ", ".join(f"{dax_string(m)}, {dax_measure_ref(m)}" for m in metric_ids)
    if dimensions:
        dims = ", ".join(_dimension(d) for d in dimensions)
        return f"EVALUATE SUMMARIZECOLUMNS({dims}, {measures})"
    return f"EVALUATE ROW({measures})"
