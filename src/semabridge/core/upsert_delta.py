"""UPSERT delta sync: compare a freshly extracted SML model with the last
deployed snapshot of the same project/model, and build the model to deploy.

Pure logic — no I/O. The engine loads the baseline snapshot (see
``ModelRepository.get_last_deployed_snapshot``), calls :func:`compute_delta`
and :func:`merge_upsert`, and skips the deploy when the delta has no
added/modified items.

Items are matched by normalized name: case-insensitive, and a run of
whitespace is the same as one underscore, so ``Total Units`` /
``TOTAL_UNITS`` / ``total_units`` are the same item. Underscores and word
boundaries stay significant: ``RunningMonths`` and ``Running Months``
(RUNNINGMONTHS / RUNNING_MONTHS) are different items -- both occur in one
real model, and collapsing them lost one of them on upsert.

Two items of ONE model that still map to the same key would deploy under
the same Snowflake name, so only one of them can exist in the target. They
are reported in the delta (``identity_collisions``) instead of being dropped
silently; they do not force a redeploy (the collision is in the model
itself, so it would otherwise redeploy on every sync).

Renames. A baseline item is matched to a new item first by SOURCE identity
-- ``original_name`` when the item carries one (metrics renamed by a mapping
override keep the Power BI name there), else its name -- and only then by
name. A renamed metric is therefore one "modified" item (its name is part of
the signature), and :func:`merge_upsert` does not keep the old name.

Column renames keep the physical ``unique_name`` (identity) and change the
``label``; the signature of tables and dimensions includes each column's
DEPLOYED semantic name (what the emitter puts in the DDL), so a rename -- or
a change in the naming rule itself -- is "modified" and gets deployed. The
baseline's deployed names are computed with the rule that produced them:
snapshots record ``semantic_naming_version``; a snapshot without it predates
the current rule ('Date' -> DATE) and is read with the legacy one ('Date' ->
COL_DATE), so such a baseline registers as modified exactly once (the
redeploy stores a stamped snapshot). A snapshot written by code that already
used the new rule but before the stamp existed is also read as legacy: worst
case one extra redeploy, never a missed change.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from functools import lru_cache

from semabridge.sml.models import (
    SEMANTIC_NAMING_VERSION,
    SMLAttribute,
    SMLColumn,
    SMLDataset,
    SMLDimension,
    SMLMetric,
    SMLModel,
    SMLRelationship,
)

# Report order and the SMLModel attribute that holds each kind.
DELTA_KINDS: Tuple[Tuple[str, str], ...] = (
    ("metrics", "metrics"),
    ("dimensions", "dimensions"),
    ("relationships", "relationships"),
    ("tables", "datasets"),
    ("verified_queries", "verified_queries"),
)

_ITEM_CLASSES = {
    "metrics": SMLMetric,
    "dimensions": SMLDimension,
    "relationships": SMLRelationship,
    "tables": SMLDataset,
    "verified_queries": dict,
}

# Upper bound on names listed per bucket in the one-line summary.
_SUMMARY_NAME_LIMIT = 5


def normalize_name(value: Any) -> str:
    """Identity key for an SML item: case-insensitive; whitespace runs and
    underscores are equivalent separators, but separators are significant
    (``RUNNINGMONTHS`` != ``RUNNING_MONTHS``)."""
    text = str(value or "").strip()
    return re.sub(r"[\s_]+", "_", text).strip("_").casefold()


def normalize_published_name(value: Any) -> str:
    """Published warehouse identifier key: NFKC-normalized, all separator/punctuation
    runs collapsed to ``_``, upper-cased (so ``Order Date`` == ``Order-Date``)."""
    import unicodedata

    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    return re.sub(r"[^0-9A-Za-z]+", "_", text).strip("_").upper()


def detect_published_column_collisions(
    columns: Iterable[Any],
) -> tuple[List[Any], List[Dict[str, str]]]:
    """Return ``(kept_columns, collisions)`` where duplicate published names are skipped."""
    seen: Dict[str, str] = {}
    kept: List[Any] = []
    collisions: List[Dict[str, str]] = []
    for col in columns:
        raw = _item_name(col)
        pub = normalize_published_name(raw)
        if not pub:
            continue
        if pub in seen:
            collisions.append({
                "published_name": pub,
                "kept": seen[pub],
                "skipped": raw,
            })
            continue
        seen[pub] = raw
        kept.append(col)
    return kept, collisions


def _item_name(item: Any) -> str:
    return str(_get(item, "unique_name") or _get(item, "name") or _get(item, "question") or "")


def normalize_model_name(value: Any) -> str:
    """Model identity key: alphanumerics only, so a PBIX file name
    ("Sales (EU)_v2") and its deployed form ("SALES_EU_V2") match."""
    return re.sub(r"[^0-9a-z]+", "", str(value or "").casefold())


def _ws(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _get(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _enum_text(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


def _display_name(item: Any) -> str:
    return str(_get(item, "label") or _get(item, "unique_name") or _get(item, "name") or _get(item, "question") or "")


def _norm_synonyms(item: Any) -> List[str]:
    seen: Dict[str, str] = {}
    for s in (_get(item, "synonyms") or []):
        t = _ws(s)
        if t and t.casefold() not in seen:
            seen[t.casefold()] = t
    return [seen[k] for k in sorted(seen)]


@lru_cache(maxsize=8192)
def _semantic_name(name: str, legacy: bool) -> str:
    """Deployed DIMENSION/FACT name for a column label (emitter rule:
    ``sanitize_semantic_alias`` + digit guard). ``legacy`` applies the rule
    used before 'Date' stopped getting COL_ (``sanitize_column``)."""
    from semabridge.utils.identifiers import IdentifierSanitizer

    sanitizer = IdentifierSanitizer(force_uppercase=True, suppress_reserved=True)
    out = sanitizer.sanitize_column(name) if legacy else sanitizer.sanitize_semantic_alias(name)
    if out and out[0].isdigit():
        out = f"_{out}"
    return out.upper()


def _deployed_column_name(column: Any, legacy: bool = False) -> str:
    """Name the emitter deploys a column/attribute under: label if set, else unique_name."""
    return _semantic_name(str(_get(column, "label") or _get(column, "unique_name") or ""), legacy)


def _is_legacy_naming(model: Any) -> bool:
    """True when a baseline was built with the legacy column-naming rule."""
    if model is None:
        return False
    try:
        version = int(_get(model, "semantic_naming_version") or 1)
    except (TypeError, ValueError):
        version = 1
    return version < SEMANTIC_NAMING_VERSION


def _source_key(item: Any) -> str:
    """Source identity: the pre-rename name (``original_name``) when present."""
    return normalize_name(_get(item, "original_name") or _item_name(item))


def _match(new_items: Dict[str, Any], old_items: Dict[str, Any]) -> Dict[str, str]:
    """new key -> old key. Source identity first (so a renamed metric meets its
    old self), then name; each baseline item matches at most one new item."""
    pairs: Dict[str, str] = {}
    used: set = set()
    old_by_source: Dict[str, List[str]] = {}
    for old_key, old_item in old_items.items():
        old_by_source.setdefault(_source_key(old_item), []).append(old_key)
    for new_key, new_item in new_items.items():
        for old_key in old_by_source.get(_source_key(new_item), []):
            if old_key not in used:
                pairs[new_key] = old_key
                used.add(old_key)
                break
    for new_key in new_items:
        if new_key not in pairs and new_key in old_items and new_key not in used:
            pairs[new_key] = new_key
            used.add(new_key)
    return pairs


def _signature(kind: str, item: Any, legacy: bool = False) -> Dict[str, Any]:
    """Definition fields that decide whether an item changed.

    Includes source-defined fields plus ontology-applied ``description`` and
    ``synonyms`` so metadata edits in the ontology trigger an UPSERT while an
    unchanged PBIX + unchanged ontology still compares equal. Names are
    included as deployed (metric name; columns' semantic names, computed
    with the legacy rule when ``legacy``), so renames are changes.
    """
    if kind == "verified_queries":
        return {
            "question": _ws(_get(item, "question")),
            "sql": _ws(_get(item, "sql")),
            "is_onboarding": bool(_get(item, "is_onboarding", False)),
        }
    if kind == "metrics":
        return {
            "name": normalize_name(_item_name(item)),
            "expression": _ws(_get(item, "expression")),
            "dataset": normalize_name(_get(item, "dataset")),
            "aggregation": _enum_text(_get(item, "aggregation")),
            "source_column": normalize_name(_get(item, "source_column")),
            "format_string": _get(item, "format_string") or "",
            "is_hidden": bool(_get(item, "is_hidden", False)),
            "description": _ws(_get(item, "description")),
            "synonyms": _norm_synonyms(item),
        }
    if kind == "dimensions":
        attributes = sorted(
            (
                normalize_name(_get(a, "unique_name")),
                _deployed_column_name(a, legacy),
                normalize_name(_get(a, "dataset")),
                normalize_name(_get(a, "dataset_column")),
                bool(_get(a, "is_hidden", False)),
                _ws(_get(a, "description")),
                tuple(_norm_synonyms(a)),
            )
            for a in (_get(item, "attributes") or [])
        )
        return {
            "dataset": normalize_name(_get(item, "dataset")),
            "attributes": [list(a) if isinstance(a, tuple) else a for a in attributes],
            "is_hidden": bool(_get(item, "is_hidden", False)),
            "description": _ws(_get(item, "description")),
            "synonyms": _norm_synonyms(item),
        }
    if kind == "relationships":
        return {
            "from_dataset": normalize_name(_get(item, "from_dataset")),
            "from_columns": [normalize_name(c) for c in (_get(item, "from_columns") or [])],
            "to_dataset": normalize_name(_get(item, "to_dataset")),
            "to_columns": [normalize_name(c) for c in (_get(item, "to_columns") or [])],
            "cardinality": _enum_text(_get(item, "cardinality")),
            "cross_filter": _enum_text(_get(item, "cross_filter")),
            "is_active": bool(_get(item, "is_active", True)),
        }
    # tables
    columns = sorted(
        (
            normalize_name(_get(c, "unique_name")),
            _deployed_column_name(c, legacy),
            _enum_text(_get(c, "data_type")),
            bool(_get(c, "is_hidden", False)),
            _ws(_get(c, "description")),
            tuple(_norm_synonyms(c)),
        )
        for c in (_get(item, "columns") or [])
    )
    return {
        "source_table": normalize_name(_get(item, "source_table")),
        "columns": [list(c) if isinstance(c, tuple) else c for c in columns],
        "is_hidden": bool(_get(item, "is_hidden", False)),
        "description": _ws(_get(item, "description")),
        "synonyms": _norm_synonyms(item),
    }


def _index(items: Iterable[Any], collisions: Optional[List[Dict[str, Any]]] = None,
           *, kind: str = "", side: str = "") -> Dict[str, Any]:
    """Normalized name -> item. First occurrence wins for the index, but every
    later item with the same key is reported in ``collisions`` (never dropped
    silently)."""
    indexed: Dict[str, Any] = {}
    for item in items or []:
        name = _item_name(item)
        key = normalize_name(name)
        if not key:
            continue
        if key not in indexed:
            indexed[key] = item
        elif collisions is not None:
            collisions.append({"kind": kind, "side": side, "key": key,
                               "kept": _item_name(indexed[key]), "other": name})
    return indexed


def _item_entry(kind: str, item: Any) -> Dict[str, Any]:
    """Name and owning table of one item (plus source DAX for metrics)."""
    if kind == "relationships":
        table = f"{_get(item, 'from_dataset')} -> {_get(item, 'to_dataset')}"
    elif kind == "tables":
        table = _get(item, "source_table") or _get(item, "unique_name")
    elif kind == "verified_queries":
        table = _get(item, "view_name") or "semantic_view"
    else:
        table = _get(item, "dataset")
    entry: Dict[str, Any] = {"name": _display_name(item), "table": str(table or "")}
    if kind == "metrics":
        entry["expression"] = str(_get(item, "expression") or "")
    elif kind == "verified_queries":
        entry["sql"] = str(_get(item, "sql") or "")
    return entry


def _modified_entry(kind: str, old: Any, new: Any, old_sig: Dict[str, Any], new_sig: Dict[str, Any]) -> Dict[str, Any]:
    changed_fields = sorted(k for k in new_sig if new_sig.get(k) != old_sig.get(k))
    entry: Dict[str, Any] = {
        **_item_entry(kind, new),
        "changed_fields": changed_fields,
    }
    if "name" in changed_fields:
        entry["renamed_from"] = _display_name(old)
    if changed_fields and set(changed_fields) <= {"description", "synonyms"}:
        entry["change_type"] = "metadata changed"
        entry["metadata_changed"] = True
    elif any(f in changed_fields for f in ("description", "synonyms")):
        entry["metadata_changed"] = True
    if "description" in changed_fields:
        entry["old_description"] = _ws(_get(old, "description"))
        entry["new_description"] = _ws(_get(new, "description"))
    if "synonyms" in changed_fields:
        entry["old_synonyms"] = _norm_synonyms(old)
        entry["new_synonyms"] = _norm_synonyms(new)
    if kind == "metrics":
        entry["old_expression"] = str(_get(old, "expression") or "")
        entry["new_expression"] = str(_get(new, "expression") or "")
    elif kind == "tables":
        old_cols = {c[0] for c in old_sig["columns"]}
        new_cols = {c[0] for c in new_sig["columns"]}
        entry["columns_added"] = sorted(
            _get(c, "unique_name") for c in (_get(new, "columns") or [])
            if normalize_name(_get(c, "unique_name")) in new_cols - old_cols
        )
        entry["columns_removed"] = sorted(
            _get(c, "unique_name") for c in (_get(old, "columns") or [])
            if normalize_name(_get(c, "unique_name")) in old_cols - new_cols
        )
        old_names = {c[0]: c[1] for c in old_sig["columns"]}
        entry["columns_renamed"] = [
            {"column": c[0], "old_name": old_names[c[0]], "new_name": c[1]}
            for c in new_sig["columns"]
            if c[0] in old_names and old_names[c[0]] != c[1]
        ]
    elif kind == "relationships":
        entry["old_definition"] = _relationship_text(old)
        entry["new_definition"] = _relationship_text(new)
    return entry


def _relationship_text(rel: Any) -> str:
    return (
        f"{_get(rel, 'from_dataset')}[{', '.join(_get(rel, 'from_columns') or [])}] -> "
        f"{_get(rel, 'to_dataset')}[{', '.join(_get(rel, 'to_columns') or [])}] "
        f"({_enum_text(_get(rel, 'cardinality'))}, active={bool(_get(rel, 'is_active', True))})"
    )


def compute_delta(
    new_model: SMLModel,
    baseline: Optional[Dict[str, Any]],
    *,
    baseline_snapshot_id: Optional[str] = None,
    baseline_timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    """Per-kind added / modified / removed / unchanged between baseline and new.

    ``baseline`` is the SML dict of the last deployed snapshot, or None when
    this model was never deployed (everything is then "added").
    """
    kinds: Dict[str, Dict[str, Any]] = {}
    identity_collisions: List[Dict[str, Any]] = []
    legacy_baseline = _is_legacy_naming(baseline)
    for kind, attr in DELTA_KINDS:
        new_items = _index(getattr(new_model, attr, []) or [], identity_collisions, kind=kind, side="new")
        old_items = _index((baseline or {}).get(attr) or [], identity_collisions, kind=kind, side="baseline")
        pairs = _match(new_items, old_items)
        added: List[Dict[str, Any]] = []
        modified: List[Dict[str, Any]] = []
        unchanged = 0
        for key, new_item in new_items.items():
            old_key = pairs.get(key)
            if old_key is None:
                added.append(_item_entry(kind, new_item))
                continue
            old_item = old_items[old_key]
            old_sig = _signature(kind, old_item, legacy_baseline)
            new_sig = _signature(kind, new_item)
            if old_sig == new_sig:
                unchanged += 1
            else:
                modified.append(_modified_entry(kind, old_item, new_item, old_sig, new_sig))
        matched_old = set(pairs.values())
        removed = [
            _item_entry(kind, old_item)
            for key, old_item in old_items.items()
            if key not in matched_old
        ]
        kinds[kind] = {
            "added": added,
            "modified": modified,
            "removed": removed,
            "unchanged": unchanged,
        }

    added_total = sum(len(k["added"]) for k in kinds.values())
    modified_total = sum(len(k["modified"]) for k in kinds.values())
    metadata_changed_items: List[Dict[str, Any]] = []
    ontology_changes: Dict[str, List[Dict[str, Any]]] = {
        "descriptions": [],
        "synonyms": [],
        "verified_queries": [],
    }
    for kind, _ in DELTA_KINDS:
        bucket = kinds[kind]
        for entry in bucket["modified"]:
            if entry.get("metadata_changed"):
                metadata_changed_items.append({"kind": kind, **entry})
            cf = entry.get("changed_fields") or []
            if "description" in cf:
                ontology_changes["descriptions"].append({
                    "kind": kind,
                    "name": entry.get("name"),
                    "old": entry.get("old_description", ""),
                    "new": entry.get("new_description", ""),
                })
            if "synonyms" in cf:
                ontology_changes["synonyms"].append({
                    "kind": kind,
                    "name": entry.get("name"),
                    "old": entry.get("old_synonyms", []),
                    "new": entry.get("new_synonyms", []),
                })
    for vq in kinds["verified_queries"]["added"] + kinds["verified_queries"]["modified"]:
        ontology_changes["verified_queries"].append({
            "action": "added" if vq in kinds["verified_queries"]["added"] else "modified",
            "name": vq.get("name"),
            "sql": vq.get("sql", ""),
        })

    delta = {
        "sync_mode": "upsert",
        "first_deployment": baseline is None,
        "baseline_snapshot_id": baseline_snapshot_id,
        "baseline_timestamp": baseline_timestamp,
        # Removed items are kept in the target (upsert), so only added or
        # modified items change what gets deployed. Identity collisions are
        # reported, not a change: they live in the model itself, so counting
        # them would redeploy the model on every sync.
        "has_changes": bool(added_total or modified_total),
        "identity_collisions": identity_collisions,
        "metadata_changed": bool(metadata_changed_items),
        "ontology_changes": ontology_changes,
        "totals": {
            "added": added_total,
            "modified": modified_total,
            "metadata_changed": len(metadata_changed_items),
            "removed": sum(len(k["removed"]) for k in kinds.values()),
            "unchanged": sum(k["unchanged"] for k in kinds.values()),
        },
        "kinds": kinds,
    }
    delta["summary_text"] = format_delta_summary(delta)
    return delta


def _entry_label(entry: Dict[str, Any]) -> str:
    name = str(entry.get("name") or "")
    if entry.get("renamed_from"):
        return f"{entry['renamed_from']} (renamed to {name})"
    renamed = entry.get("columns_renamed") or []
    if renamed:
        shown = ", ".join(f"{r['old_name']} renamed to {r['new_name']}" for r in renamed[:_SUMMARY_NAME_LIMIT])
        if len(renamed) > _SUMMARY_NAME_LIMIT:
            shown += f" (+{len(renamed) - _SUMMARY_NAME_LIMIT} more)"
        return f"{name} ({shown})"
    return name


def _names(entries: List[Dict[str, Any]]) -> str:
    names = [_entry_label(e) for e in entries]
    shown = ", ".join(names[:_SUMMARY_NAME_LIMIT])
    if len(names) > _SUMMARY_NAME_LIMIT:
        shown += f" (+{len(names) - _SUMMARY_NAME_LIMIT} more)"
    return shown


def format_delta_summary(delta: Dict[str, Any]) -> str:
    """One line, e.g. "1 added: Avg Revenue per Unit · 1 modified: Total Units YTD · 57 unchanged"."""
    if delta.get("first_deployment"):
        return "First deployment: no previous deployed snapshot, full model deployed"
    all_added: List[Dict[str, Any]] = []
    all_modified: List[Dict[str, Any]] = []
    all_removed: List[Dict[str, Any]] = []
    for kind, _ in DELTA_KINDS:
        bucket = (delta.get("kinds") or {}).get(kind) or {}
        all_added += bucket.get("added") or []
        all_modified += bucket.get("modified") or []
        all_removed += bucket.get("removed") or []
    parts: List[str] = []
    if all_added:
        parts.append(f"{len(all_added)} added: {_names(all_added)}")
    if all_modified:
        parts.append(f"{len(all_modified)} modified: {_names(all_modified)}")
    if all_removed:
        parts.append(f"{len(all_removed)} removed from source (kept in target): {_names(all_removed)}")
    parts.append(f"{(delta.get('totals') or {}).get('unchanged', 0)} unchanged")
    line = " · ".join(parts)
    if not delta.get("has_changes"):
        line = f"No changes · {line}"
    return line


def merge_upsert(new_model: SMLModel, baseline: Optional[Dict[str, Any]]) -> SMLModel:
    """Model to deploy: the new source model plus items only the target has.

    Source definitions win for matched items; baseline-only items (and
    baseline-only columns/attributes of matched tables/dimensions) are kept.
    At most one item per identity key ends up in the result: equal keys
    deploy under the same Snowflake name, so a second one would be a
    duplicate identifier in the DDL.
    """
    merged = new_model.model_copy(deep=True)
    if not baseline:
        return merged

    for kind, attr in DELTA_KINDS:
        cls = _ITEM_CLASSES[kind]
        current: List[Any] = getattr(merged, attr, [])
        current_keys = {normalize_name(_item_name(i)) for i in current}
        old_items = _index(baseline.get(attr) or [])
        # Baseline items matched to a source item -- by name or by source
        # identity (a renamed metric) -- are replaced by it, never kept.
        pairs = _match(_index(current), old_items)
        matched_old = set(pairs.values())
        for key, old_item in old_items.items():
            if key in current_keys or key in matched_old:
                continue  # present in the source (any spelling, or renamed): source wins
            if cls is dict:
                current.append(old_item if isinstance(old_item, dict) else old_item.model_dump())
            else:
                current.append(cls.model_validate(old_item))
            current_keys.add(key)

        if kind in ("tables", "dimensions"):
            child_attr, child_cls = ("columns", SMLColumn) if kind == "tables" else ("attributes", SMLAttribute)
            for item in current:
                old_key = pairs.get(normalize_name(item.unique_name))
                old_item = old_items.get(old_key) if old_key else None
                if old_item is None:
                    continue
                children = getattr(item, child_attr)
                child_keys = {normalize_name(c.unique_name) for c in children}
                # A column the converter renamed ('Order-Date' -> 'Order-Date_2')
                # is the same field as a baseline column under either name.
                child_keys |= {normalize_name(_get(c, "renamed_from")) for c in children if _get(c, "renamed_from")}
                # Deployed names already taken: a baseline child deploying under
                # one of them would be a second name for (or a duplicate of) a
                # source field.
                deployed_names = {_deployed_column_name(c) for c in children}
                override_deployed_names = {
                    _deployed_column_name(c)
                    for c in children
                    if str(_get(c, "label") or "").strip() and normalize_name(_get(c, "label")) != normalize_name(_get(c, "unique_name"))
                }
                for old_child in (_get(old_item, child_attr) or []):
                    child_key = normalize_name(_get(old_child, "unique_name"))
                    if not child_key or child_key in child_keys:
                        continue
                    renamed_from = normalize_name(_get(old_child, "renamed_from"))
                    if renamed_from and renamed_from in child_keys:
                        continue
                    old_dep_name = _deployed_column_name(old_child)
                    old_label = str(_get(old_child, "label") or "").strip()
                    has_override = bool(old_label and normalize_name(old_label) != child_key)
                    if old_dep_name and old_dep_name in deployed_names:
                        continue
                    children.append(child_cls.model_validate(old_child))
                    child_keys.add(child_key)
                    if old_dep_name:
                        deployed_names.add(old_dep_name)
    return merged


def parse_baseline_blob(blob: Any, snapshot_id: str) -> Dict[str, Any]:
    """Validate a stored snapshot blob as SML; raise (never fall back) if unreadable."""
    if isinstance(blob, str):
        try:
            blob = json.loads(blob)
        except Exception as exc:
            raise ValueError(f"Snapshot {snapshot_id} SML payload is not readable: {exc}") from exc
    if not isinstance(blob, dict) or not blob:
        raise ValueError(f"Snapshot {snapshot_id} has no SML payload")
    try:
        SMLModel.model_validate(blob)
    except Exception as exc:
        raise ValueError(f"Snapshot {snapshot_id} SML payload is invalid: {exc}") from exc
    return blob


_DDL_METRIC_LINE = re.compile(r'^\s*"?(\w+)"?\s*\.\s*"?(\w+)"?\s+as\s+(.*?)\s*,?\s*$', re.IGNORECASE)


def _deployed_metrics(ddl: Optional[str]) -> Dict[str, Tuple[str, str, str]]:
    """normalized metric name -> (entity, name, expression) from a semantic-view DDL."""
    found: Dict[str, Tuple[str, str, str]] = {}
    in_metrics = False
    for line in str(ddl or "").splitlines():
        stripped = line.strip().lower()
        if stripped.startswith("metrics"):
            in_metrics = True
            continue
        if in_metrics and re.match(r"^\)\s*;?\s*$|^(comment|with|dimensions|facts)", stripped):
            in_metrics = False
        if not in_metrics:
            continue
        match = _DDL_METRIC_LINE.match(line)
        if match:
            entity, name, expression = match.groups()
            found.setdefault(normalize_name(name), (entity, name, expression))
    return found


def annotate_delta(
    delta: Dict[str, Any],
    model: Optional[SMLModel],
    dropped_entities: List[Dict[str, Any]],
    *,
    deployed: bool,
    deployed_ddl: Optional[str] = None,
    view: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Add per-item status (and, for metrics, the SQL expression and how to
    query it) to a delta, once the run knows what it deployed.

    status: "deployed" / "will be deployed" (dry run), "placeholder" (deployed
    as CAST(NULL AS DOUBLE), reason from the drop ledger), "not deployed",
    or "kept in Snowflake" for items removed from the source.
    """
    drops: Dict[str, Dict[str, Any]] = {}
    for record in dropped_entities or []:
        if isinstance(record, dict) and not record.get("by_design"):
            drops.setdefault(normalize_name(record.get("entity_name")), record)
    ddl_metrics = _deployed_metrics(deployed_ddl)
    sml_metrics = {normalize_name(m.unique_name): m for m in getattr(model, "metrics", []) or []}

    for kind, _ in DELTA_KINDS:
        bucket = (delta.get("kinds") or {}).get(kind) or {}
        for item in bucket.get("removed") or []:
            item["status"] = "kept in Snowflake"
        for item in (bucket.get("added") or []) + (bucket.get("modified") or []):
            key = normalize_name(item.get("name"))
            record = drops.get(key)
            reason = str((record or {}).get("reason") or "")
            if record and reason.lower().startswith("placeholder:"):
                item["status"] = "placeholder"
                item["status_reason"] = reason
            elif record:
                item["status"] = "not deployed"
                item["status_reason"] = reason
            else:
                item["status"] = "deployed" if deployed else "will be deployed"
            if kind != "metrics":
                continue
            deployed_metric = ddl_metrics.get(key)
            if deployed_metric:
                entity, name, expression = deployed_metric
                item["sql_expression"] = expression
                if deployed and item["status"] == "deployed":
                    item["query"] = {"entity": entity, "metric": name}
            elif key in sml_metrics and getattr(sml_metrics[key], "sql_expression", None):
                item["sql_expression"] = sml_metrics[key].sql_expression
    if view:
        delta["view"] = view
    return delta
