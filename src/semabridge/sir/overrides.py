"""Pure SIR-to-SIR User Override Transformations (Ontology Merges & Inline Field Renames)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional

from semabridge.sir.graph import SIRColumn, SIRMetric, SIRModel, SIRPresentation, SIRTable


def unique_override_row_id(base_key: str, seen: Dict[str, int]) -> str:
    """Guarantee a unique row_id even when two source columns normalize to the same column_id."""
    count = seen.get(base_key, 0) + 1
    seen[base_key] = count
    return base_key if count == 1 else f"{base_key}#{count}"


def apply_ontology_overrides(model: SIRModel, overrides: Optional[Mapping[str, Any]]) -> SIRModel:
    """Apply user Ontology Review decisions (merged duplicate synonyms & custom descriptions)."""
    if not overrides:
        return model
    merged_into: Mapping[str, str] = overrides.get("merge_into") or {}
    descriptions: Mapping[str, str] = overrides.get("descriptions") or {}
    if not merged_into and not descriptions:
        return model

    extra_syns: Dict[str, List[str]] = {}
    by_id = model.metric_map()
    for dup_id, primary_id in merged_into.items():
        dup_m = by_id.get(dup_id)
        if dup_m and primary_id in by_id and dup_id != primary_id:
            extra_syns.setdefault(primary_id, []).extend([dup_m.source_name, *dup_m.presentation.synonyms])

    updated_metrics: List[SIRMetric] = []
    for m in model.metrics:
        if m.metric_id in merged_into and merged_into[m.metric_id] != m.metric_id:
            continue  # Folded into primary metric as synonym
        new_desc = descriptions.get(m.metric_id, m.presentation.description)
        added_syns = tuple(extra_syns.get(m.metric_id, ()))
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

    return model.model_copy(update={"metrics": tuple(updated_metrics)}).with_propagated_deployability()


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
                # A rename names the deployed field only: the physical column (source_name) is still what is read.
                upd: Dict[str, Any] = {"target_name": ov}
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

