"""Builder for Snowflake semantic-view DIMENSIONS clause."""

from __future__ import annotations

from typing import Any, Dict, List, Set, Tuple, Optional
import re

from semabridge.utils.logger import get_logger
from semabridge.utils.identifiers import IdentifierSanitizer
from semabridge.utils.naming import to_alias
from semabridge.connectors.synonym_clause import column_of, element_description, synonyms_clause
from semabridge.core.drop_ledger import DropLedger, DropStage

logger = get_logger(__name__)


class DimensionsClauseBuilder:
    """Handles construction and validation of the DIMENSIONS clause."""

    def __init__(
        self,
        identifier_sanitizer: Any,
        schema_manager: Any,
        sanitizer: Any,
        translator: Any,
        behavior: Any,
        drop_ledger: Optional[DropLedger] = None,
        enriched_view_mapping: Optional[Dict[str, str]] = None,
    ):
        self.identifier_sanitizer = identifier_sanitizer
        self.schema_manager = schema_manager
        self.sanitizer = sanitizer
        self.translator = translator
        self.behavior = behavior
        self.drop_ledger: DropLedger = drop_ledger if drop_ledger is not None else DropLedger()
        self.enriched_view_mapping = enriched_view_mapping if enriched_view_mapping is not None else {}

    def build_for_sml(
        self,
        sml: Any,
        dataset_aliases: Dict[str, str],
        dataset_by_name: Dict[str, Any],
        dataset_col_lookup: Dict[str, Set[str]],
        measure_columns: Set[Tuple[str, str]],
        live_col_lookup: Optional[Dict[str, Set[str]]] = None,
        relationships: Optional[List[Any]] = None,
        excluded_fact_cols: Optional[Set[Tuple[str, str]]] = None,
    ) -> Tuple[List[str], Dict[str, List[str]]]:
        """Build DIMENSIONS clause for SML model.

        Returns (dims_lines, missing_dims) where missing_dims maps
        dataset_name → [physical_col_name, ...] for columns that exist in
        the source model but could not be confirmed in the Snowflake physical
        schema and were therefore excluded from DIMENSIONS.
        """
        return self._build_dimensions(
            sml.dimensions, sml.datasets, dataset_aliases, dataset_by_name,
            dataset_col_lookup, measure_columns, sml.unique_name or sml.label,
            is_osi=False, live_col_lookup=live_col_lookup or {},
            relationships=getattr(sml, "relationships", []) or [],
            model=sml,
            excluded_fact_cols=excluded_fact_cols,
        )

    def build_for_osi(
        self,
        osi: Any,
        dataset_aliases: Dict[str, str],
        dataset_by_name: Dict[str, Any],
        dataset_col_lookup: Dict[str, Set[str]],
        measure_columns: Set[Tuple[str, str]],
        live_col_lookup: Optional[Dict[str, Set[str]]] = None,
        excluded_fact_cols: Optional[Set[Tuple[str, str]]] = None,
    ) -> Tuple[List[str], Dict[str, List[str]]]:
        """Build DIMENSIONS clause for OSI model.

        Returns (dims_lines, missing_dims).  See build_for_sml for details.
        """
        return self._build_dimensions(
            osi.dimensions, osi.datasets, dataset_aliases, dataset_by_name,
            dataset_col_lookup, measure_columns, osi.unique_name or osi.label,
            is_osi=True, live_col_lookup=live_col_lookup or {},
            relationships=getattr(osi, "relationships", []) or [],
            model=osi,
            excluded_fact_cols=excluded_fact_cols,
        )

    def _is_hidden_column(self, dataset_obj: Any, raw_col: Any, phys_col: str, attr: Any = None) -> bool:
        if attr is not None and getattr(attr, "is_hidden", False):
            return True
        if dataset_obj is None:
            return False
        if getattr(dataset_obj, "is_hidden", False):
            return True
        targets = {str(raw_col or "").strip().upper(), str(phys_col or "").strip().upper()} - {""}
        for col in getattr(dataset_obj, "columns", []) or []:
            c_name = str(getattr(col, "unique_name", "") or "").strip().upper()
            c_phys = str(self.identifier_sanitizer.sanitize_column(getattr(col, "unique_name", "")) or "").strip().upper()
            if c_name in targets or c_phys in targets:
                if getattr(col, "is_hidden", False):
                    return True
        return False

    def _build_dimensions(
        self,
        dimensions: List[Any],
        datasets: List[Any],
        dataset_aliases: Dict[str, str],
        dataset_by_name: Dict[str, Any],
        dataset_col_lookup: Dict[str, Set[str]],
        measure_columns: Set[Tuple[str, str]],
        model_name: str,
        is_osi: bool,
        live_col_lookup: Optional[Dict[str, Set[str]]] = None,
        relationships: Optional[List[Any]] = None,
        model: Optional[Any] = None,
        excluded_fact_cols: Optional[Set[Tuple[str, str]]] = None,
    ) -> Tuple[List[str], Dict[str, List[str]]]:
        dims_lines: List[str] = []
        # Tracks columns present in the source model but skipped because they
        # were not confirmed in the live Snowflake physical schema.
        # Structure: { dataset_unique_name: [phys_col, ...] }
        missing_dims: Dict[str, List[str]] = {}
        added_dimensions = set()
        added_physical_dimensions = set()
        used_dimension_aliases_by_dataset: Dict[str, Set[str]] = {}
        alias_to_phys_col: Dict[Tuple[str, str], str] = {}

        # 1. Add explicitly defined dimensions
        for dim in dimensions:
            for attr in dim.attributes:
                if str(attr.dataset or "").startswith(("LocalDateTable_", "DateTableTemplate_", "ClusterMappingTable", "ClusterMapping")):
                    continue
                alias = dataset_aliases.get(attr.dataset)
                if not alias:
                    continue

                dataset_obj = dataset_by_name.get(attr.dataset)
                if not dataset_obj:
                    continue
                raw_col = getattr(attr, "dataset_column", None) or getattr(attr, "source_column", None) or attr.unique_name
                phys_col = self.schema_manager._resolve_physical_column_name(dataset_obj, raw_col)
                if str(phys_col or "").upper().startswith(("ALL_", "__SB_")):
                    continue
                
                is_split = bool(getattr(attr, "is_split", False) or getattr(attr, "is_split_dimension", False))
                if not is_split:
                    # Prefer live (confirmed Snowflake) schema over modeled fallback.
                    _live = (live_col_lookup or {}).get(attr.dataset)
                    if _live is not None:
                        if phys_col not in _live:
                            missing_dims.setdefault(attr.dataset, [])
                            if phys_col not in missing_dims[attr.dataset]:
                                missing_dims[attr.dataset].append(phys_col)
                            self.drop_ledger.record(
                                "column", attr.unique_name, DropStage.SCHEMA_VALIDATION,
                                f"Column '{phys_col}' is present in the model but not found in the "
                                f"live Snowflake schema for dataset '{attr.dataset}'",
                                dataset=attr.dataset,
                            )
                            continue
                    else:
                        known_phys = dataset_col_lookup.get(attr.dataset, set())
                        if known_phys and phys_col not in known_phys:
                            self.drop_ledger.record(
                                "column", attr.unique_name, DropStage.SCHEMA_VALIDATION,
                                f"Column '{phys_col}' is present in the model but not found in the "
                                f"known physical schema for dataset '{attr.dataset}' "
                                "(no live Snowflake schema was fetched to confirm it)",
                                dataset=attr.dataset,
                            )
                            continue

                semantic_name = self.sanitizer.sanitize_semantic_name(attr.unique_name)
                dim_key = (alias, semantic_name, phys_col)
                physical_dim_key = (alias, phys_col)
                
                if excluded_fact_cols and (alias.upper(), str(phys_col).upper()) in excluded_fact_cols:
                    continue

                if self._is_measure_column(attr, phys_col, measure_columns, is_osi):
                    continue
                
                if dim_key not in added_dimensions and physical_dim_key not in added_physical_dimensions:
                    ds_used = used_dimension_aliases_by_dataset.setdefault(alias, set())
                    from semabridge.core.upsert_delta import normalize_published_name
                    pub_key = normalize_published_name(semantic_name)
                    if pub_key and pub_key in ds_used:
                        self.drop_ledger.record(
                            "column", attr.unique_name, DropStage.SCHEMA_VALIDATION,
                            f"Published column collision on '{alias}': '{attr.unique_name}' normalizes to '{pub_key}', which is already published",
                            dataset=attr.dataset,
                        )
                        continue
                    emitted_name = self._resolve_unique_dimension_alias(
                        semantic_name, ds_used, attr.unique_name
                    )
                    if pub_key:
                        ds_used.add(pub_key)
                    col_synonyms = self._lookup_attribute_synonyms(
                        attr,
                        dataset_by_name,
                        phys_col,
                    )
                    # If logical name changed or has a collision suffix, keep PBIX name as synonym
                    orig_pbix = getattr(attr, "unique_name", None) or getattr(attr, "source_column", None)
                    if orig_pbix and str(orig_pbix).strip().upper() != emitted_name.strip().upper():
                        if orig_pbix not in col_synonyms:
                            col_synonyms.append(orig_pbix)

                    alias_to_phys_col[(alias, emitted_name.strip().upper())] = phys_col
                    alias_to_phys_col[(alias, semantic_name.strip().upper())] = phys_col
                    if orig_pbix:
                        alias_to_phys_col[(alias, str(orig_pbix).strip().upper())] = phys_col

                    priv_prefix = "PRIVATE " if self._is_hidden_column(dataset_obj, raw_col, phys_col, attr=attr) else ""
                    if is_split and getattr(attr, "expression", None):
                        ref_expr = f"({attr.expression})"
                    else:
                        ref_expr = self.sanitizer.format_physical_column_ref(alias, phys_col, model_name=model_name)
                    dims_lines.append(
                        f'  {priv_prefix}{alias}."{emitted_name}" AS '
                        f'{ref_expr}'
                        f'{synonyms_clause(col_synonyms, element_description(attr, column_of(dataset_obj, raw_col)))}'
                    )
                    added_dimensions.add(dim_key)
                    added_physical_dimensions.add(physical_dim_key)
                    
        # 2. Add raw attributes
        added_dataset_cols: Set[Tuple[str, str]] = set()
        for dataset in datasets:
            if str(dataset.unique_name or "").startswith(("LocalDateTable_", "DateTableTemplate_")):
                continue
            alias = dataset_aliases.get(dataset.unique_name)
            if not alias:
                continue
                
            _SYNTHETIC_COLS = {
                "MAX_DATE",
                "MAX_MONTHINDEX", "MAX_YEARINDEX", "MAX_QUARTERINDEX", "MAX_WEEKINDEX",
            }
            _LIVE_ONLY_COLS = {"MONTHINDEX", "YEARINDEX", "QUARTERINDEX", "WEEKINDEX"}
            _has_live = dataset.unique_name in (live_col_lookup or {})

            for col in dataset.columns:
                if col.unique_name.startswith("RowNumber") or col.unique_name.startswith("_"):
                    continue
                if col.unique_name.upper() in _SYNTHETIC_COLS or col.unique_name.upper().startswith(("_CURRENT_", "_ALL_")):
                    continue

                col_key = (alias, col.unique_name.strip().upper())
                if col_key in added_dataset_cols:
                    continue
                added_dataset_cols.add(col_key)

                semantic_source_name = str(getattr(col, "label", None) or col.unique_name)
                semantic_name = self.sanitizer.sanitize_semantic_name(semantic_source_name)

                # Duplicate (_2) dimensions must point to the same physical column as the dimension they duplicate.
                # No expression may reference another dimension's logical name.
                dup_phys = (
                    alias_to_phys_col.get((alias, col.unique_name.strip().upper()))
                    or alias_to_phys_col.get((alias, semantic_name.strip().upper()))
                    or alias_to_phys_col.get((alias, semantic_source_name.strip().upper()))
                )
                if dup_phys:
                    phys_col = dup_phys
                else:
                    phys_col = self.schema_manager._resolve_physical_column_name(dataset, col.unique_name)
                if str(phys_col or "").upper().startswith(("ALL_", "__SB_")):
                    continue

                if not _has_live and col.unique_name.upper() in _LIVE_ONLY_COLS:
                    missing_dims.setdefault(dataset.unique_name, [])
                    if phys_col not in missing_dims[dataset.unique_name]:
                        missing_dims[dataset.unique_name].append(phys_col)
                    self.drop_ledger.record(
                        "column", col.unique_name, DropStage.SCHEMA_VALIDATION,
                        f"Column '{phys_col}' is a date-intelligence anchor only safe to emit "
                        f"when the live Snowflake schema confirms it exists; no live schema was "
                        f"available for dataset '{dataset.unique_name}'",
                        dataset=dataset.unique_name,
                    )
                    continue

                is_split = bool(getattr(col, "is_split", False) or getattr(col, "is_split_dimension", False))
                source_expr = getattr(col, 'source_expression', None)
                is_calc = bool(getattr(col, "is_calculated", False)) or bool(
                    source_expr and not IdentifierSanitizer.is_physical_source_column(source_expr)
                )
                if not is_split and is_calc:
                    # A DAX calculated column has no physical column unless the
                    # user materialized it; emit it only when the live schema
                    # confirms the column, otherwise record a by-design drop.
                    _live_calc = (live_col_lookup or {}).get(dataset.unique_name)
                    if not (_live_calc and phys_col in _live_calc):
                        dax = str(getattr(col, "expression", None) or source_expr or "").strip()
                        self.drop_ledger.record(
                            "column", col.unique_name, DropStage.DDL_EMISSION,
                            "calculated column — DAX expression is not materialized in Snowflake; "
                            "add it as a column in the source table/view to include it",
                            dataset=dataset.unique_name,
                            detail=f"DAX: {dax[:500]}" if dax else None,
                            by_design=True,
                        )
                        continue

                if not is_split:
                    _live = (live_col_lookup or {}).get(dataset.unique_name)
                    if _live is not None:
                        if phys_col not in _live:
                            missing_dims.setdefault(dataset.unique_name, [])
                            if phys_col not in missing_dims[dataset.unique_name]:
                                missing_dims[dataset.unique_name].append(phys_col)
                            self.drop_ledger.record(
                                "column", col.unique_name, DropStage.SCHEMA_VALIDATION,
                                f"Column '{phys_col}' is present in the model but not found in the "
                                f"live Snowflake schema for dataset '{dataset.unique_name}'",
                                dataset=dataset.unique_name,
                            )
                            continue
                    else:
                        known_phys = dataset_col_lookup.get(dataset.unique_name, set())
                        if known_phys and phys_col not in known_phys:
                            self.drop_ledger.record(
                                "column", col.unique_name, DropStage.SCHEMA_VALIDATION,
                                f"Column '{phys_col}' is present in the model but not found in the "
                                f"known physical schema for dataset '{dataset.unique_name}' "
                                "(no live Snowflake schema was fetched to confirm it)",
                                dataset=dataset.unique_name,
                            )
                if excluded_fact_cols and (alias.upper(), str(phys_col).upper()) in excluded_fact_cols:
                    continue

                dim_key = (alias, semantic_name, phys_col)
                physical_dim_key = (alias, phys_col)
                if dim_key in added_dimensions or physical_dim_key in added_physical_dimensions:
                    continue

                sync_all = self.behavior.semantic_model.sync_all_attributes
                if not is_osi and getattr(col, "is_measure_candidate", False) and not sync_all:
                    continue
                
                if self._measure_key(dataset.unique_name, col.unique_name) in measure_columns:
                    if not sync_all:
                        continue
                
                ds_used = used_dimension_aliases_by_dataset.setdefault(alias, set())
                from semabridge.core.upsert_delta import normalize_published_name
                pub_key = normalize_published_name(semantic_name)
                if pub_key and pub_key in ds_used:
                    self.drop_ledger.record(
                        "column", col.unique_name, DropStage.SCHEMA_VALIDATION,
                        f"Published column collision on '{alias}': '{col.unique_name}' normalizes to '{pub_key}', which is already published",
                        dataset=dataset.unique_name,
                    )
                    continue
                emitted_name = self._resolve_unique_dimension_alias(
                    semantic_name, ds_used, semantic_source_name
                )
                if pub_key:
                    ds_used.add(pub_key)
                col_syns = list(getattr(col, "synonyms", []) or [])
                if semantic_source_name and semantic_source_name.strip().upper() != emitted_name.strip().upper():
                    if semantic_source_name not in col_syns:
                        col_syns.append(semantic_source_name)
                priv_prefix = "PRIVATE " if self._is_hidden_column(dataset, col.unique_name, phys_col) else ""
                is_split = bool(getattr(col, "is_split", False) or getattr(col, "is_split_dimension", False))
                if is_split and getattr(col, "expression", None):
                    ref_expr = f"({col.expression})"
                else:
                    ref_expr = self.sanitizer.format_physical_column_ref(alias, phys_col, model_name=model_name)
                dims_lines.append(
                    f'  {priv_prefix}{alias}."{emitted_name}" AS '
                    f'{ref_expr}'
                    f'{synonyms_clause(col_syns, element_description(col))}'
                )
                added_dimensions.add((alias, emitted_name, phys_col))
                added_physical_dimensions.add((alias, phys_col))
                alias_to_phys_col[(alias, emitted_name.strip().upper())] = phys_col

        # 3. Add extra physical/synthetic columns present in live_col_lookup / dataset_col_lookup
        for dataset in datasets:
            alias = dataset_aliases.get(dataset.unique_name)
            if not alias:
                continue

            candidate_cols: Set[str] = set()
            if live_col_lookup and dataset.unique_name in live_col_lookup:
                candidate_cols.update(live_col_lookup[dataset.unique_name])
            elif dataset_col_lookup and dataset.unique_name in dataset_col_lookup:
                candidate_cols.update(dataset_col_lookup[dataset.unique_name])
                # The modelled fallback includes DAX calculated columns, which
                # have no physical column (they were ledgered in step 2).
                calc_phys: Set[str] = set()
                for c in getattr(dataset, "columns", []) or []:
                    c_src = getattr(c, "source_expression", None)
                    if getattr(c, "is_calculated", False) or (
                        c_src and not IdentifierSanitizer.is_physical_source_column(c_src)
                    ):
                        calc_phys.add(str(c.unique_name).upper())
                        calc_phys.add(str(self.schema_manager._resolve_physical_column_name(dataset, c.unique_name) or "").upper())
                if calc_phys:
                    candidate_cols = {cc for cc in candidate_cols if str(cc).upper() not in calc_phys}

            is_enriched_target = bool(
                (
                    self.enriched_view_mapping
                    and (
                        self.enriched_view_mapping.get(dataset.unique_name)
                        or self.enriched_view_mapping.get(str(dataset.unique_name or "").casefold())
                        or self.enriched_view_mapping.get(str(dataset.unique_name or "").upper())
                    )
                )
                or (getattr(dataset, "source_table", None) and "_ENRICHED" in str(dataset.source_table).upper())
            )

            if is_enriched_target and self.translator and getattr(self.translator, "anchor_flag_map", None):
                ds_flags = self.translator.anchor_flag_map.get(str(dataset.unique_name or "").casefold()) or {}
                for flag_val in ds_flags.values():
                    if isinstance(flag_val, str) and flag_val:
                        candidate_cols.add(flag_val)
            if is_enriched_target and model is not None:
                from semabridge.converter.scalar_dim_lookup import match_scalar_dim_lookup_pattern
                from semabridge.converter.whole_table_all import match_whole_table_all_pattern
                metrics_dict = {
                    (getattr(m, "unique_name", None) or getattr(m, "name", "")).casefold(): getattr(m, "expression", "")
                    for m in (getattr(model, "metrics", []) or [])
                }
                for m in getattr(model, "metrics", []) or []:
                    m_ds = getattr(m, "dataset", None)
                    if m_ds and str(m_ds).casefold() == str(dataset.unique_name).casefold():
                        expr = getattr(m, "expression", "") or ""
                        pat = match_scalar_dim_lookup_pattern(expr)
                        if pat:
                            candidate_cols.add(pat.helper_name)
                        wpat = match_whole_table_all_pattern(expr, fact_table=dataset.unique_name, metrics_dict=metrics_dict)
                        if wpat:
                            candidate_cols.add(wpat.helper_name)

            ds_orig_cols = {
                self.identifier_sanitizer.sanitize_column(c.unique_name).upper()
                for c in getattr(dataset, "columns", []) or []
                if getattr(c, "unique_name", None)
            }
            for phys_col in sorted(candidate_cols):
                if not phys_col or phys_col.startswith("RowNumber"):
                    continue
                if phys_col.startswith("_") and not phys_col.upper().startswith(("_CURRENT_", "_ALL_", "_COL_")):
                    continue

                physical_dim_key = (alias, phys_col)
                if physical_dim_key in added_physical_dimensions:
                    continue

                semantic_name = self.sanitizer.sanitize_semantic_name(phys_col)
                dim_key = (alias, semantic_name, phys_col)
                if dim_key in added_dimensions:
                    continue

                ds_used = used_dimension_aliases_by_dataset.setdefault(alias, set())
                emitted_name = self._resolve_unique_dimension_alias(
                    semantic_name, ds_used, phys_col
                )
                if excluded_fact_cols and (alias.upper(), str(phys_col).upper()) in excluded_fact_cols:
                    continue

                is_helper = (
                    phys_col.startswith("IS_")
                    or phys_col.startswith(("_CURRENT_", "_ALL_", "_COL_"))
                    or phys_col == "MAX_DATE"
                    or (phys_col.startswith("ALL_") and phys_col not in ds_orig_cols)
                    or (
                        phys_col.upper() not in ds_orig_cols
                        and semantic_name.upper() not in ds_orig_cols
                        and emitted_name.upper() not in ds_orig_cols
                    )
                    or self._is_hidden_column(dataset, phys_col, phys_col)
                )
                priv_prefix = "PRIVATE " if is_helper else ""
                dims_lines.append(
                    f'  {priv_prefix}{alias}."{emitted_name}" AS '
                    f'{self.sanitizer.format_physical_column_ref(alias, phys_col, model_name=model_name)}'
                )
                added_dimensions.add(dim_key)
                added_physical_dimensions.add(physical_dim_key)

        # Fallback
        if not dims_lines and datasets:
            fallback_alias = dataset_aliases.get(datasets[0].unique_name, "")
            ds_used = used_dimension_aliases_by_dataset.setdefault(fallback_alias, set())
            self._apply_fallback(datasets[0], dataset_aliases, dataset_col_lookup, measure_columns, ds_used, dims_lines, model_name, is_osi)

        # 4. Duplicate dimensions for inactive-relationship alias tables ONLY when USERELATIONSHIP uses them
        from semabridge.utils.identifiers import inactive_role_alias_map, _relationship_signature

        seen_inact_aliases = set()
        role_aliases = inactive_role_alias_map(relationships or (), model)
        for rel in relationships or ():
            inact_alias = role_aliases.get(_relationship_signature(rel)) if not getattr(rel, "is_active", True) else None
            if inact_alias:
                to_ds = getattr(rel, "to_dataset", None)
                if to_ds:
                    base_alias = dataset_aliases.get(to_ds)
                    if base_alias and inact_alias != base_alias and inact_alias not in seen_inact_aliases:
                        seen_inact_aliases.add(inact_alias)
                        prefix_pat = re.compile(rf'^\s*(?:PRIVATE\s+)?{re.escape(base_alias)}\.', re.IGNORECASE)
                        alias_dims = []
                        for l in list(dims_lines):
                            if prefix_pat.search(l):
                                rep_line = re.sub(rf'\b{re.escape(base_alias)}\b', inact_alias, l)
                                alias_dims.append(rep_line)
                        dims_lines.extend(alias_dims)

        return dims_lines, missing_dims

    def _is_measure_column(self, attr: Any, phys_col: str, measure_columns: Set[Tuple[str, str]], is_osi: bool) -> bool:
        if is_osi:
            return (
                self._measure_key(attr.dataset, phys_col) in measure_columns
                or self._measure_key(attr.dataset, attr.source_column) in measure_columns
                or self._measure_key(attr.dataset, attr.unique_name) in measure_columns
            )
        else:
            raw_col = getattr(attr, "dataset_column", None) or attr.unique_name
            return (
                self._measure_key(attr.dataset, raw_col) in measure_columns
                or self._measure_key(attr.dataset, attr.unique_name) in measure_columns
                or self._measure_key(attr.dataset, phys_col) in measure_columns
            )

    def _lookup_attribute_synonyms(
        self,
        attr: Any,
        dataset_by_name: Dict[str, Any],
        phys_col: str,
    ) -> List[str]:
        from semabridge.utils.synonyms import lookup_attribute_synonyms
        dataset_obj = dataset_by_name.get(attr.dataset)
        return lookup_attribute_synonyms(attr, dataset_obj, phys_col)


    def _measure_key(self, dataset_name: Optional[str], column_name: Optional[str]) -> Tuple[str, str]:
        return (
            str(dataset_name or "").strip().casefold(),
            self.identifier_sanitizer.sanitize_column(column_name or ""),
        )

    def _resolve_unique_dimension_alias(
        self,
        base_alias: str,
        used_aliases: Set[str],
        original_dimension_name: str
    ) -> str:
        """Ensure dimension alias is unique across a semantic view."""
        if base_alias not in used_aliases:
            used_aliases.add(base_alias)
            return base_alias

        idx = 2
        while True:
            candidate = self.sanitizer.sanitize_semantic_name(f"{base_alias}_{idx}")
            if candidate not in used_aliases:
                used_aliases.add(candidate)
                logger.warning(
                    "Dimension alias collision for '%s' (base '%s'); using '%s'",
                    original_dimension_name,
                    base_alias,
                    candidate,
                )
                return candidate
            idx += 1

    def _apply_fallback(
        self,
        first_ds: Any,
        dataset_aliases: Dict[str, str],
        dataset_col_lookup: Dict[str, Set[str]],
        measure_columns: Set[Tuple[str, str]],
        used_dimension_aliases: Set[str],
        dims_lines: List[str],
        model_name: Optional[str],
        is_osi: bool
    ) -> None:
        alias = dataset_aliases.get(first_ds.unique_name)
        known_phys = dataset_col_lookup.get(first_ds.unique_name, set())
        for col in first_ds.columns:
            phys = (self.identifier_sanitizer.sanitize_column(col.unique_name) if is_osi 
                    else self.schema_manager._resolve_physical_column_name(first_ds, col.unique_name))
            
            if self._measure_key(first_ds.unique_name, col.unique_name) in measure_columns:
                continue
            
            if not is_osi and getattr(col, "is_measure_candidate", False):
                continue

            if not col.unique_name.startswith("_") and phys in known_phys:
                semantic = self.sanitizer.sanitize_semantic_name(col.unique_name)
                emitted_name = self._resolve_unique_dimension_alias(semantic, used_dimension_aliases, col.unique_name)
                dims_lines.append(
                    f'  {alias}."{emitted_name}" AS '
                    f'{self.sanitizer.format_physical_column_ref(alias, phys, model_name=model_name)}'
                    f'{synonyms_clause(list(getattr(col, "synonyms", []) or []))}'
                )
                return

        # Last resort
        if first_ds.columns:
            col = first_ds.columns[0]
            semantic = self.sanitizer.sanitize_semantic_name(col.unique_name)
            phys = (self.identifier_sanitizer.sanitize_column(col.unique_name) if is_osi 
                    else self.schema_manager._resolve_physical_column_name(first_ds, col.unique_name))
            emitted_name = self._resolve_unique_dimension_alias(semantic, used_dimension_aliases, col.unique_name)
            dims_lines.append(
                f'  {alias}."{emitted_name}" AS '
                f'{self.sanitizer.format_physical_column_ref(alias, phys, model_name=model_name)}'
                f'{synonyms_clause(list(getattr(col, "synonyms", []) or []))}'
            )
