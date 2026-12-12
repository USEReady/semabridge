"""Pure SIR-to-SIR User Override Transformations (Ontology Merges & Inline Field Renames)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional

from semabridge.sir.graph import SIRColumn, SIRMetric, SIRModel, SIRPresentation, SIRTable
from semabridge.sir.metrics import collect_lineage


def unique_override_row_id(base_key: str, seen: Dict[str, int]) -> str:
    """Guarantee a unique row_id even when two source columns normalize to the same column_id."""
    count = seen.get(base_key, 0) + 1
    seen[base_key] = count
    return base_key if count == 1 else f"{base_key}#{count}"


def _column_rule_hidden(
    tbl: SIRTable,
    col: SIRColumn,
    fk_cols: set[tuple[str, str]],
    join_cols: set[tuple[str, str]],
    metric_cols: set[tuple[str, str]],
    hierarchy_cols: set[tuple[str, str]],
) -> bool:
    key = (tbl.table_id, col.column_id)
    if not tbl.is_fact and (col.is_key or key in fk_cols):
        return True
    upper = col.source_name.strip().upper()
    if upper.endswith(("_ID", "_KEY", "_SK", "_SORT", "_SEQ", "_ORDER")):
        return True
    if key in join_cols and key not in metric_cols and key not in hierarchy_cols:
        return True
    return False


def apply_ontology_overrides(model: SIRModel, overrides: Optional[Mapping[str, Any]]) -> SIRModel:
    """Apply user Ontology Review decisions (merged duplicate synonyms, plain synonyms, descriptions & PRIVATE rules)."""
    ov = overrides or {}
    merged_into: Mapping[str, str] = ov.get("merge_into") or {}  # dup_metric_id -> primary_metric_id
    descriptions: Mapping[str, str] = ov.get("descriptions") or {}
    plain_synonyms: Mapping[str, Any] = ov.get("synonyms") or {}
    visibility: Mapping[str, str] = ov.get("visibility") or ov.get("column_visibility") or {}

    extra_syns: Dict[str, List[str]] = {}
    by_id = model.metric_map()
    for dup_id, primary_id in merged_into.items():
        dup_m = by_id.get(dup_id)
        if dup_m and primary_id in by_id and dup_id != primary_id:
            extra_syns.setdefault(primary_id, []).extend([dup_m.source_name, *dup_m.presentation.synonyms])
    for key, syns in plain_synonyms.items():
        if isinstance(syns, (list, tuple)):
            extra_syns.setdefault(str(key), []).extend(str(s) for s in syns if s)

    updated_metrics: List[SIRMetric] = []
    for m in model.metrics:
        if m.metric_id in merged_into and merged_into[m.metric_id] != m.metric_id:
            continue  # Folded into primary metric as synonym
        new_desc = descriptions.get(m.metric_id, descriptions.get(f"metric::{m.metric_id}", m.presentation.description))
        added_syns = (*extra_syns.get(m.metric_id, ()), *extra_syns.get(f"metric::{m.metric_id}", ()))
        if added_syns or new_desc != m.presentation.description:
            pres = SIRPresentation(
                label=m.presentation.label,
                description=new_desc,
                display_folder=m.presentation.display_folder,
                format_string=m.presentation.format_string,
                is_hidden=m.presentation.is_hidden,
                synonyms=m.presentation.merged_synonyms(added_syns),
                synonym_origins=dict(m.presentation.synonym_origins),
            )
            updated_metrics.append(m.model_copy(update={"presentation": pres}))
        else:
            updated_metrics.append(m)

    fk_cols = {(j.from_table_id, k.from_column_id) for j in model.joins for k in j.keys}
    join_cols = fk_cols | {(j.to_table_id, k.to_column_id) for j in model.joins for k in j.keys}
    metric_cols: set[tuple[str, str]] = set()
    for m in updated_metrics:
        _, cols, _, _ = collect_lineage(m.expr)
        metric_cols.update(cols)
    hierarchy_cols = {(h.table_id, lvl.column_id) for h in model.hierarchies for lvl in h.levels}

    updated_tables: List[SIRTable] = []
    for tbl in model.tables:
        new_cols: List[SIRColumn] = []
        for col in tbl.columns:
            ckey = f"{tbl.table_id}.{col.column_id}"
            vis_ov = str(visibility.get(ckey, visibility.get(f"col::{ckey}", ""))).strip().lower()
            if vis_ov == "public":
                hidden = False
            elif vis_ov == "private":
                hidden = True
            else:
                hidden = col.presentation.is_hidden or _column_rule_hidden(
                    tbl, col, fk_cols, join_cols, metric_cols, hierarchy_cols
                )
            cdesc = descriptions.get(ckey, descriptions.get(f"col::{ckey}", col.presentation.description))
            csyns = (*extra_syns.get(ckey, ()), *extra_syns.get(f"col::{ckey}", ()))
            if hidden != col.presentation.is_hidden or cdesc != col.presentation.description or csyns:
                cpres = SIRPresentation(
                    label=col.presentation.label,
                    description=cdesc,
                    display_folder=col.presentation.display_folder,
                    format_string=col.presentation.format_string,
                    is_hidden=hidden,
                    synonyms=col.presentation.merged_synonyms(csyns),
                    synonym_origins=dict(col.presentation.synonym_origins),
                )
                new_cols.append(col.model_copy(update={"presentation": cpres}))
            else:
                new_cols.append(col)
        tdesc = descriptions.get(tbl.table_id, descriptions.get(f"table::{tbl.table_id}", tbl.presentation.description))
        tpres = tbl.presentation if tdesc == tbl.presentation.description else tbl.presentation.model_copy(update={"description": tdesc})
        updated_tables.append(tbl.model_copy(update={"columns": tuple(new_cols), "presentation": tpres}))

    return model.model_copy(update={"tables": tuple(updated_tables), "metrics": tuple(updated_metrics)}).with_propagated_deployability()


def apply_field_overrides_to_sir(model: SIRModel, field_overrides: Optional[Mapping[str, str]]) -> SIRModel:
    """Apply user inline target column/metric identifier overrides prior to Dry-Run & Sync."""
    if not field_overrides:
        return model

    seen_keys: Dict[str, int] = {}
    new_tables: List[SIRTable] = []
    for t in model.tables:
        new_cols: List[SIRColumn] = []
        for c in t.columns:
            base_key = f"col::{t.table_id}.{c.column_id}"
            key = unique_override_row_id(base_key, seen_keys)
            ov = str(field_overrides.get(key) or "").strip()
            if ov:
                upd: Dict[str, Any] = {"source_name": ov}
                if key != base_key:
                    upd["column_id"] = re.sub(r"[^A-Za-z0-9]+", "_", ov).strip("_").lower() or f"{c.column_id}_2"
                new_cols.append(c.model_copy(update=upd))
            else:
                new_cols.append(c)
        new_tables.append(t.model_copy(update={"columns": tuple(new_cols)}))

    new_metrics: List[SIRMetric] = []
    for m in model.metrics:
        key = unique_override_row_id(f"met::{m.metric_id}", seen_keys)
        ov = str(field_overrides.get(key) or "").strip()
        if ov:
            new_metrics.append(m.model_copy(update={"source_name": ov}))
        else:
            new_metrics.append(m)

    return model.model_copy(update={"tables": tuple(new_tables), "metrics": tuple(new_metrics)})

