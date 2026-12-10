"""SIR extraction and target-table matching helpers for Enterprise Migration Advisor."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from semabridge.sir.graph import SIRModel
from semabridge.sir.types import TableKind


def normalize_identifier(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(name or "").strip())
    return cleaned.strip("_").upper()


def resolve_target_table(
    table_name: str,
    target_columns: Dict[str, Set[str]],
    norm_table_map: Dict[str, str],
    alias_map: Optional[Mapping[str, str]] = None,
) -> Tuple[Optional[str], str, List[str]]:
    upper = table_name.upper()
    if upper in target_columns:
        return upper, "exact", []
    norm = normalize_identifier(table_name)
    if norm in norm_table_map:
        return norm_table_map[norm], "normalised", []
    if alias_map:
        aliased = alias_map.get(norm)
        if aliased:
            if aliased.upper() in target_columns:
                return aliased.upper(), "normalised", []
            aliased_norm = normalize_identifier(aliased)
            if aliased_norm in norm_table_map:
                return norm_table_map[aliased_norm], "normalised", []
    suffix_matches = sorted(t for t in target_columns if normalize_identifier(t).endswith(f"_{norm}"))
    if len(suffix_matches) == 1:
        return suffix_matches[0], "suffix", []
    if len(suffix_matches) > 1:
        return None, "ambiguous", suffix_matches
    return None, "missing", []


def match_column(
    col_name: str,
    target_cols: Set[str],
    norm_cols: Set[str],
    col_alias_map: Optional[Mapping[str, str]] = None,
) -> bool:
    upper = col_name.upper()
    norm = normalize_identifier(col_name)
    if upper in target_cols or norm in norm_cols:
        return True
    if f"COL_{norm}" in norm_cols:
        return True
    if col_alias_map:
        aliased = col_alias_map.get(norm)
        if aliased and (aliased.upper() in target_cols or normalize_identifier(aliased) in norm_cols):
            return True
    return False


def extract_sir_parts(
    sir_model: Optional[SIRModel],
) -> Tuple[Dict[str, List[str]], Dict[str, str], List[Dict[str, Any]], Dict[Tuple[str, str], List[str]]]:
    """Extract (tables->cols, table_kinds, metrics, visual_col_requirers) from a canonical SIRModel."""
    tables: Dict[str, List[str]] = {}
    table_kinds: Dict[str, str] = {}
    metrics: List[Dict[str, Any]] = []
    visual_reqs: Dict[Tuple[str, str], List[str]] = defaultdict(list)

    if sir_model is None:
        return tables, table_kinds, metrics, visual_reqs

    id_to_name = {t.table_id: t.source_name for t in sir_model.tables}
    for tbl in sir_model.tables:
        cols = [c.source_name for c in tbl.columns if c.source_name]
        tables[tbl.source_name] = cols
        table_kinds[tbl.source_name] = tbl.kind.value if hasattr(tbl.kind, "value") else str(tbl.kind)

    for msr in sir_model.metrics:
        metrics.append({
            "metric_id": msr.metric_id,
            "name": msr.source_name,
            "table": id_to_name.get(msr.home_table_id, msr.home_table_id),
            "expression": msr.source_formula or "",
            "sir_metric": msr,
            "is_deployable": msr.is_deployable,
        })

    for vb in sir_model.visual_bindings:
        v_label = f"Report visual: {vb.page_name or vb.visual_id}"
        for vf in vb.fields:
            col_key = getattr(vf, "column_id", None) or (
                getattr(vf, "field_id", None) if getattr(vf, "field_kind", "") == "column" else None
            )
            if vf.table_id and col_key:
                t_name = id_to_name.get(vf.table_id, vf.table_id)
                visual_reqs[(t_name.lower(), str(col_key).lower())].append(v_label)

    return tables, table_kinds, metrics, visual_reqs
