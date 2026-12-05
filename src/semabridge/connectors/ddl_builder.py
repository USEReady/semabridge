"""Semantic view DDL orchestration for Snowflake emission."""



from __future__ import annotations



import re

import hashlib

from pathlib import Path

from typing import Any, Dict, List, Optional, Set, Tuple



from semabridge.intermediate.models import OSIDataset, OSIModel

from semabridge.sml.models import SMLDataset, SMLModel

from semabridge.core.drop_ledger import DropLedger, DropStage

from semabridge.utils.identifiers import IdentifierSanitizer

from semabridge.utils.logger import get_logger

from semabridge.connectors.ddl_helpers import (

    fix_global_sums,

    deduplicate_metrics_lines,

    deduplicate_metrics_lines_osi,

    extract_expr_key,

    extract_expr_key_osi,

)

from semabridge.connectors.alias_registry import AliasRegistry

from semabridge.connectors.tables_clause_builder import TablesClauseBuilder

from semabridge.connectors.semantic_ddl_sanitizer import SemanticDDLSanitizer

from semabridge.connectors.history_snapshot_orchestrator import HistorySnapshotOrchestrator

from semabridge.connectors.relationships_clause_builder import RelationshipsClauseBuilder

from semabridge.connectors.dimensions_clause_builder import DimensionsClauseBuilder

from semabridge.connectors.metrics_clause_builder import MetricsClauseBuilder

from semabridge.connectors.ddl_validator import validate_semantic_ddl

from semabridge.utils.null_sentinel import is_null_cast_sql

from semabridge.core.exceptions import ConnectorError



logger = get_logger(__name__)







def _debug_ddl_path(model) -> Path:

    """Per-view debug DDL file, so parallel models in one batch don't

    overwrite each other's debug output."""

    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(getattr(model, "unique_name", "") or "")).strip("_")

    filename = f"debug_generated_sql_{name}.sql" if name else "debug_generated_sql.sql"

    return Path("output/debug") / filename



class SemanticViewBuilder:

    """Facade for semantic-view DDL orchestration.



    Delegates specific clause generation to dedicated builder components.

    """



    def __init__(

        self,

        *,

        config: Any,

        behavior: Any,

        identifier_sanitizer: Any,

        live_schema_metadata: dict[str, set[str]],

        dup_name_repo: Any = None,

        schema_manager: Any = None,

        translator: Any = None,

        drop_ledger: Optional[DropLedger] = None,

        enriched_view_mapping: Optional[Dict[str, str]] = None,

        failed_enrichment_datasets: Optional[Set[str]] = None,

    ) -> None:

        self.config = config

        self.behavior = behavior

        self.identifier_sanitizer = identifier_sanitizer

        self.live_schema_metadata = live_schema_metadata

        self.enriched_view_mapping: Dict[str, str] = (

            enriched_view_mapping if enriched_view_mapping is not None else {}

        )

        self.failed_enrichment_datasets: Set[str] = (

            failed_enrichment_datasets if failed_enrichment_datasets is not None else set()

        )

        self.schema_manager = schema_manager

        self.dup_name_repo = dup_name_repo

        self.translator = translator

        # Set by the deploying caller before generate_ddls()/generate_ddls_from_osi()

        # when a live Snowflake cursor is available. None (the default, e.g. for

        # DDL-preview-only callers with no live connection) means anchor values

        # that require a live lookup (see TablesClauseBuilder) are skipped rather

        # than embedded as an unsupported subquery.

        self.cursor: Any = None

        # Populated after generate_ddls() — maps dataset_name → [phys_col, ...]

        # for columns present in the source model but absent from the Snowflake

        # physical schema.  Callers can surface these as warnings/conflicts.

        self.missing_dims: Dict[str, List[str]] = {}

        # Shared across every sub-builder so all drop reasons (schema

        # mismatch, DDL-emission skips, unresolved references, dropped

        # relationships) land in one place — see core/drop_ledger.py.

        self.drop_ledger: DropLedger = drop_ledger if drop_ledger is not None else DropLedger()
        self.validation_advisories: List[str] = []
        self.project_id: Optional[str] = getattr(config, "project_id", None)



        # Modular components

        self.sanitizer = SemanticDDLSanitizer(identifier_sanitizer, drop_ledger=self.drop_ledger)

        self.snapshot_orchestrator = HistorySnapshotOrchestrator(identifier_sanitizer, schema_manager, config)

        self.relationships_builder = RelationshipsClauseBuilder(

            identifier_sanitizer, schema_manager, self.sanitizer, drop_ledger=self.drop_ledger

        )

        self.dimensions_builder = DimensionsClauseBuilder(

            identifier_sanitizer, schema_manager, self.sanitizer, translator, behavior,

            drop_ledger=self.drop_ledger,

            enriched_view_mapping=self.enriched_view_mapping,

        )

        self.no_populated_date_link_datasets: Set[str] = set()

        self.metrics_builder = MetricsClauseBuilder(

            identifier_sanitizer, schema_manager, self.sanitizer, translator, config, dup_name_repo,

            drop_ledger=self.drop_ledger,

            enriched_view_mapping=self.enriched_view_mapping,

            no_populated_date_link_datasets=self.no_populated_date_link_datasets,

            failed_enrichment_datasets=self.failed_enrichment_datasets,

            live_schema_metadata=self.live_schema_metadata,

        )



    def _precompute_suggestions(self, model: Any) -> dict[str, list[str]]:

        """

        Analyze model and suggest pre-computed columns for cross-table references.

        This runs automatically and tells you what columns to add to fact table.

        NO HARDCODING!

        """

        suggestions: dict[str, list[str]] = {}

        details: list[dict[str, str]] = []

        dataset_names = {

            str(getattr(ds, "unique_name", "")).strip().casefold(): str(getattr(ds, "unique_name", "")).strip()

            for ds in getattr(model, "datasets", []) or []

            if getattr(ds, "unique_name", None)

        }



        def resolve_dataset(name: str) -> str:

            clean = str(name or "").strip().strip("'\"")

            return dataset_names.get(clean.casefold(), clean)



        # Measure references (Table[Measure]) aren't columns to pre-compute.

        metric_names = {

            str(getattr(m, "unique_name", "") or "").strip().casefold()

            for m in getattr(model, "metrics", []) or []

        }

        columns_by_dataset = {

            str(getattr(ds, "unique_name", "")).strip().casefold(): {

                str(getattr(c, "unique_name", "") or "").strip().casefold()

                for c in getattr(ds, "columns", []) or []

            }

            for ds in getattr(model, "datasets", []) or []

        }



        def precomputed_name(source_table: str, column: str) -> str:

            return self.identifier_sanitizer.sanitize_column(f"{source_table}_{column}")



        connected_pairs = {
            (str(getattr(r, "from_dataset", "")).casefold(), str(getattr(r, "to_dataset", "")).casefold())
            for r in getattr(model, "relationships", []) or []
            if getattr(r, "is_active", True)
        }

        def add_suggestion(target_dataset: str, source_table: str, column: str) -> None:

            target_dataset = resolve_dataset(target_dataset)

            source_table = resolve_dataset(source_table)

            column = str(column or "").strip()

            if not target_dataset or not source_table or not column:

                return

            if target_dataset.casefold() == source_table.casefold():

                return

            if (target_dataset.casefold(), source_table.casefold()) in connected_pairs or (source_table.casefold(), target_dataset.casefold()) in connected_pairs:
                return

            source_columns = columns_by_dataset.get(source_table.casefold())

            if source_columns is None:

                return

            if column.casefold() in metric_names and column.casefold() not in source_columns:

                return

            col_alias = precomputed_name(source_table, column)

            suggestions.setdefault(target_dataset, [])

            if col_alias not in suggestions[target_dataset]:

                suggestions[target_dataset].append(col_alias)

            key = (target_dataset.casefold(), source_table.casefold(), column.casefold())

            existing = {

                (d["target_dataset"].casefold(), d["source_dataset"].casefold(), d["source_column"].casefold())

                for d in details

            }

            if key not in existing:

                details.append(

                    {

                        "target_dataset": target_dataset,

                        "source_dataset": source_table,

                        "source_column": column,

                        "precomputed_column": col_alias,

                    }

                )



        for metric in model.metrics:

            if getattr(metric, "is_placeholder", False) or is_null_cast_sql(getattr(metric, "sql_expression", None)):

                continue

            dax = getattr(metric, 'expression', '') or ''

            metric_dataset = getattr(metric, "dataset", "") or ""



            def _is_fanout_agg(tbl: str, col: str) -> bool:
                # Never fan-out on the table's own columns or measure-only tables
                if not tbl or not metric_dataset or tbl.strip().upper() == metric_dataset.strip().upper():
                    return False
                m_ds_obj = next((d for d in getattr(model, "datasets", []) or [] if getattr(d, "unique_name", None) == metric_dataset), None)
                if m_ds_obj and getattr(m_ds_obj, "is_measure_table", False):
                    return False
                # Must be a related table reachable through a relationship
                has_rel = False
                for rel in getattr(model, "relationships", []) or []:
                    from_ds = getattr(rel, "from_dataset", "") or getattr(rel, "from_table", "") or ""
                    to_ds = getattr(rel, "to_dataset", "") or getattr(rel, "to_table", "") or ""
                    if (from_ds.upper() == metric_dataset.upper() and to_ds.upper() == tbl.upper()) or \
                       (to_ds.upper() == metric_dataset.upper() and from_ds.upper() == tbl.upper()):
                        has_rel = True
                        break
                if not has_rel:
                    return False

                return bool(re.search(
                    rf'\b(?:SUM|AVG|AVERAGE|AVERAGEX|COUNT|COUNTA)\s*\(\s*(?!DISTINCT\b)(?:RELATED\s*\(\s*)?[\'"]?{re.escape(tbl)}[\'"]?\s*\[\s*{re.escape(col)}\s*\]',
                    dax,
                    re.IGNORECASE,
                ))

            # Detect RELATED('Table'[Column]) and RELATED(Table[Column]) patterns.
            related_pattern = r'RELATED\(\s*[\'"]?([^\'"\[\]]+)[\'"]?\s*\[\s*([^\]]+?)\s*\]\s*\)'
            for table, column in re.findall(related_pattern, dax, re.IGNORECASE):
                if _is_fanout_agg(table, column):
                    logger.info(
                        "Skipping precompute suggestion for '%s[%s]' on fact table '%s': "
                        "aggregating dimension column causes fan-out duplication",
                        table, column, metric_dataset,
                    )
                    continue
                add_suggestion(metric_dataset, table, column)

            # Detect direct 'Table'[Column] references (cross-table).
            direct_pattern = r'[\'"]?([^\'"\[\]\(\),]+)[\'"]?\s*\[\s*([^\]]+?)\s*\]'
            for table, column in re.findall(direct_pattern, dax, re.IGNORECASE):
                table = str(table or "").strip()
                if not table:
                    continue
                if _is_fanout_agg(table, column):
                    logger.info(
                        "Skipping precompute suggestion for '%s[%s]' on fact table '%s': "
                        "aggregating dimension column causes fan-out duplication",
                        table, column, metric_dataset,
                    )
                    continue
                add_suggestion(metric_dataset, table, column)



        self._precompute_details = details

        

        if suggestions:

            logger.debug(

                "Pre-compute suggestions for cross-table references: %s",

                "; ".join(f"{table}: {', '.join(cols)}" for table, cols in suggestions.items()),

            )

        

        return suggestions



    def get_precompute_details(self) -> list[dict[str, str]]:

        """Return rich precompute suggestions from the latest analysis run."""

        return list(getattr(self, "_precompute_details", []) or [])



    def _reanchor_disconnected_fact_metrics(self, model: Any) -> None:
        """Re-anchor metrics in multi-fact models placed on the wrong fact table.

        Rule: A metric is placed on a table that reaches every table its expression
        references via the model's many-to-one relationships. If none can, drop it with a reason.
        No hardcoded table or metric names!
        """
        metrics = getattr(model, "metrics", []) or []
        datasets = {getattr(d, "unique_name", None): d for d in getattr(model, "datasets", []) or [] if getattr(d, "unique_name", None)}
        if not metrics or not datasets:
            return

        def _clean_id(s: Any) -> str:
            return re.sub(r'[^a-zA-Z0-9]', '', str(s or '')).upper()

        # 1. Build reachability graph (many-to-one transitive closure)
        reach: dict[str, set[str]] = {ds_name: {ds_name} for ds_name in datasets}
        connected_datasets: set[str] = set()
        for rel in getattr(model, "relationships", []):
            f = getattr(rel, "from_dataset", None)
            t = getattr(rel, "to_dataset", None)
            if f in reach and t in datasets:
                reach[f].add(t)
            if f and f in datasets:
                connected_datasets.add(f)
            if t and t in datasets:
                connected_datasets.add(t)

        changed = True
        while changed:
            changed = False
            for f, targets in reach.items():
                new_targets = set(targets)
                for t in list(targets):
                    new_targets.update(reach.get(t, set()))
                if len(new_targets) > len(targets):
                    reach[f] = new_targets
                    changed = True

        def _add_ref(ds: Any, ref_set: set[str]) -> None:
            if ds and (not connected_datasets or ds in connected_datasets):
                ref_set.add(ds)

        # 2. Map columns to datasets
        col_to_ds: dict[str, set[str]] = {}
        ds_cols: dict[str, set[str]] = {}
        from semabridge.utils.naming import to_physical_name, to_alias

        for ds_name, ds in datasets.items():
            ds_cols[ds_name] = {_clean_id(c.unique_name) for c in getattr(ds, "columns", []) or []}
            for c in getattr(ds, "columns", []) or []:
                c_norm = _clean_id(c.unique_name)
                col_to_ds.setdefault(c_norm, set()).add(ds_name)
                phys_norm = _clean_id(to_physical_name(c.unique_name))
                col_to_ds.setdefault(phys_norm, set()).add(ds_name)
                ds_cols[ds_name].add(phys_norm)

        metric_map = {_clean_id(m.unique_name): m for m in metrics}

        # 3. Iteratively resolve and re-anchor metrics
        for _ in range(6):
            any_changed = False
            for m in metrics:
                curr_ds = getattr(m, "dataset", None)
                m_name = getattr(m, "unique_name", "") or ""
                dax_expr = getattr(m, "expression", "") or ""
                sql_expr = getattr(m, "sql_expression", "") or ""
                ref_tables: set[str] = set()

                if sql_expr and not re.match(r"^\(?\s*CAST\s*\(\s*NULL", sql_expr, re.IGNORECASE):
                    # Check explicit table.col in SQL, ignoring dimensions in PARTITION BY EXCLUDING
                    clean_sql = re.sub(r'\bPARTITION\s+BY\s+EXCLUDING\s+[^)]+\)', '', sql_expr, flags=re.IGNORECASE)
                    for t_match, col_match in re.findall(r'([a-zA-Z0-9_]+)\."?([a-zA-Z0-9_]+)"?', clean_sql):
                        t_clean = _clean_id(t_match)
                        col_clean = _clean_id(col_match)
                        if col_clean in metric_map:
                            target_m = metric_map[col_clean]
                            if target_m.dataset:
                                _add_ref(target_m.dataset, ref_tables)
                        else:
                            matched_ds = None
                            for ds_name in datasets:
                                if _clean_id(ds_name) == t_clean:
                                    matched_ds = ds_name
                                    break
                            if matched_ds:
                                _add_ref(matched_ds, ref_tables)
                            else:
                                owners = col_to_ds.get(col_clean, set())
                                if len(owners) == 1:
                                    _add_ref(next(iter(owners)), ref_tables)
                                elif owners:
                                    for o in owners:
                                        _add_ref(o, ref_tables)
                    if "OVER" in sql_expr.upper():
                        m_win = re.findall(r'(?:SUM|AVG|COUNT|MIN|MAX)\s*\(\s*\(?\s*([a-zA-Z0-9_]+)\."?[a-zA-Z0-9_]+"?', sql_expr, re.IGNORECASE)
                        for t_cand in m_win:
                            for ds_name in datasets:
                                if _clean_id(ds_name) == _clean_id(t_cand):
                                    _add_ref(ds_name, ref_tables)
                else:
                    # Check explicit Table[ColOrMeasure] in DAX, ignoring excluded dimensions in ALL/ALLEXCEPT
                    clean_dax = re.sub(r'\b(?:ALL|ALLEXCEPT|REMOVEFILTERS)\s*\([^)]*\)', '', dax_expr, flags=re.IGNORECASE)
                    for q_tbl, b_tbl, col_match in re.findall(r"(?:'([^']+)'|\b([a-zA-Z0-9_]+))\s*\[([^\]]+)\]", clean_dax):
                        t_match = q_tbl or b_tbl
                        t_clean = _clean_id(t_match)
                        col_clean = _clean_id(col_match)
                        if col_clean in metric_map:
                            target_m = metric_map[col_clean]
                            if target_m.dataset:
                                _add_ref(target_m.dataset, ref_tables)
                        else:
                            for ds_name in datasets:
                                if _clean_id(ds_name) == t_clean:
                                    _add_ref(ds_name, ref_tables)

                    # Check bare [Identifier] in DAX
                    for col_match in re.findall(r'\[([^\]]+)\]', clean_dax):
                        c_clean = _clean_id(col_match)
                        if c_clean in metric_map:
                            target_m = metric_map[c_clean]
                            if target_m.dataset:
                                _add_ref(target_m.dataset, ref_tables)
                        elif c_clean in col_to_ds:
                            owners = col_to_ds[c_clean]
                            if len(owners) == 1:
                                _add_ref(next(iter(owners)), ref_tables)
                            elif curr_ds not in owners:
                                for o in owners:
                                    _add_ref(o, ref_tables)

                if not ref_tables:
                    continue

                if curr_ds and (not connected_datasets or curr_ds in connected_datasets) and ref_tables.issubset(reach.get(curr_ds, set())):
                    continue

                candidates = [
                    ds_name for ds_name in datasets
                    if (not connected_datasets or ds_name in connected_datasets)
                    and ref_tables.issubset(reach.get(ds_name, set()))
                ]

                if candidates:
                    candidates.sort(key=lambda c: len(reach[c]))
                    best_cand = candidates[0]
                    if best_cand != curr_ds:
                        logger.info("Re-anchoring metric '%s' from '%s' to '%s' (referenced tables: %s)", m_name, curr_ds, best_cand, sorted(ref_tables))
                        m.dataset = best_cand
                        any_changed = True
                        if curr_ds and m.sql_expression:
                            curr_alias = to_alias(curr_ds).upper()
                            best_alias = to_alias(best_cand).upper()
                            m.sql_expression = re.sub(rf'\b{re.escape(curr_alias)}\b', best_alias, m.sql_expression)
                            m.sql_expression = re.sub(
                                rf'\b{re.escape(curr_ds.lower())}\b',
                                best_cand.lower(),
                                m.sql_expression,
                                flags=re.IGNORECASE
                            )
            if not any_changed:
                break

        # 4. Final verification: drop metrics that cannot reach all referenced tables
        surviving_metrics = []
        dropped_metrics = getattr(model, "dropped_metrics", []) or []
        for m in metrics:
            curr_ds = getattr(m, "dataset", None)
            m_name = getattr(m, "unique_name", "") or ""
            dax_expr = getattr(m, "expression", "") or ""
            sql_expr = getattr(m, "sql_expression", "") or ""
            ref_tables = set()

            if sql_expr and not re.match(r"^\(?\s*CAST\s*\(\s*NULL", sql_expr, re.IGNORECASE):
                clean_sql = re.sub(r'\bPARTITION\s+BY\s+EXCLUDING\s+[^)]+\)', '', sql_expr, flags=re.IGNORECASE)
                for t_match, col_match in re.findall(r'([a-zA-Z0-9_]+)\."?([a-zA-Z0-9_]+)"?', clean_sql):
                    t_clean = _clean_id(t_match)
                    col_clean = _clean_id(col_match)
                    if col_clean in metric_map:
                        if metric_map[col_clean].dataset:
                            _add_ref(metric_map[col_clean].dataset, ref_tables)
                    else:
                        for ds_name in datasets:
                            if _clean_id(ds_name) == t_clean:
                                _add_ref(ds_name, ref_tables)
                                break
                if "OVER" in sql_expr.upper():
                    m_win = re.findall(r'(?:SUM|AVG|COUNT|MIN|MAX)\s*\(\s*\(?\s*([a-zA-Z0-9_]+)\."?[a-zA-Z0-9_]+"?', sql_expr, re.IGNORECASE)
                    for t_cand in m_win:
                        for ds_name in datasets:
                            if _clean_id(ds_name) == _clean_id(t_cand):
                                _add_ref(ds_name, ref_tables)
            else:
                clean_dax = re.sub(r'\b(?:ALL|ALLEXCEPT|REMOVEFILTERS)\s*\([^)]*\)', '', dax_expr, flags=re.IGNORECASE)
                for q_tbl, b_tbl, col_match in re.findall(r"(?:'([^']+)'|\b([a-zA-Z0-9_]+))\s*\[([^\]]+)\]", clean_dax):
                    t_match = q_tbl or b_tbl
                    col_clean = _clean_id(col_match)
                    if col_clean in metric_map:
                        if metric_map[col_clean].dataset:
                            _add_ref(metric_map[col_clean].dataset, ref_tables)
                    else:
                        for ds_name in datasets:
                            if _clean_id(ds_name) == _clean_id(t_match):
                                _add_ref(ds_name, ref_tables)

                for col_match in re.findall(r'\[([^\]]+)\]', clean_dax):
                    c_clean = _clean_id(col_match)
                    if c_clean in metric_map:
                        if metric_map[c_clean].dataset:
                            _add_ref(metric_map[c_clean].dataset, ref_tables)
                    elif c_clean in col_to_ds:
                        owners = col_to_ds[c_clean]
                        if len(owners) == 1:
                            _add_ref(next(iter(owners)), ref_tables)

            if not ref_tables or (curr_ds and ref_tables.issubset(reach.get(curr_ds, {curr_ds}))):
                surviving_metrics.append(m)
            else:
                is_empty_string = not bool(dax_expr.strip().strip('"\'')) if dax_expr else False
                if is_empty_string:
                    reason = f"Unsupported (empty string constant)"
                    logger.warning("Dropping empty string constant metric '%s': %s", m_name, reason)
                    if getattr(self, "drop_ledger", None):
                        self.drop_ledger.record("metric", m_name, DropStage.DDL_EMISSION, reason, dataset=curr_ds)
                    if hasattr(model, "record_dropped_metric"):
                        model.record_dropped_metric(m_name, reason)
                    elif hasattr(dropped_metrics, "append"):
                        dropped_metrics.append({"name": m_name, "reason": reason})
                else:
                    reason = "placeholder: not computable"
                    by_design = False
                    untranslated = not sql_expr or bool(
                        re.match(r"^\(?\s*CAST\s*\(\s*NULL", sql_expr, re.IGNORECASE)
                    )
                    prior = str(getattr(m, "sync_failure_reason", None) or "").strip()
                    if untranslated and prior:
                        # The metric already failed translation for a specific
                        # reason (e.g. it depends on a metric excluded by
                        # design). Report that reason, not a generic one --
                        # this record is the first for the metric, so it is
                        # what the run report shows.
                        from semabridge.core.drop_ledger import classify_drop_reason as _classify
                        clean = re.sub(r"^BY_DESIGN_EXCLUDED:\s*", "", prior, flags=re.I)
                        reason = f"placeholder: {clean}"[:500]
                        by_design = bool(_classify(prior) or _classify(clean))
                    logger.info("Emitting unreachable metric '%s' on '%s' as NULL placeholder: %s", m_name, curr_ds, reason)
                    m.sql_expression = "CAST(NULL AS DOUBLE)"
                    m.is_placeholder = True
                    if hasattr(m, "sync_failure_reason") and not getattr(m, "sync_failure_reason", None):
                        m.sync_failure_reason = reason
                    if hasattr(m, "advisory_categories"):
                        cats = list(getattr(m, "advisory_categories", None) or [])
                        if "translation_declined" not in cats:
                            cats.append("translation_declined")
                        m.advisory_categories = cats
                    if hasattr(m, "advisory_notes"):
                        notes = list(getattr(m, "advisory_notes", None) or [])
                        if reason and reason not in notes:
                            notes.append(reason)
                        m.advisory_notes = notes
                    surviving_metrics.append(m)
                    if getattr(self, "drop_ledger", None):
                        self.drop_ledger.record("metric", m_name, DropStage.DDL_EMISSION, reason, dataset=curr_ds, by_design=by_design)
                    if hasattr(model, "record_dropped_metric"):
                        model.record_dropped_metric(m_name, reason)
                    elif hasattr(dropped_metrics, "append"):
                        dropped_metrics.append({"name": m_name, "reason": reason})

        model.metrics = surviving_metrics





    def generate_ddls(self, sml: SMLModel) -> list[str]:

        if not sml.datasets:

            return []



        self._reanchor_disconnected_fact_metrics(sml)

        logger.info(

            "generate_ddls: building semantic view for model=%s datasets=%s metrics=%s",

            sml.unique_name or sml.label or "<unnamed_sml_model>",

            len(getattr(sml, "datasets", []) or []),

            len(getattr(sml, "metrics", []) or []),

        )

        self._precompute_suggestions(sml)

        snapshot_ddls, source_overrides = self.snapshot_orchestrator.build_for_sml(sml)

        all_ddls = list(snapshot_ddls)



        original_sources: dict[str, str] = {}

        try:

            for dataset in sml.datasets:

                if dataset.unique_name in source_overrides:

                    original_sources[dataset.unique_name] = dataset.source_table

                    dataset.source_table = source_overrides[dataset.unique_name]

            auto_enrich = bool(
                getattr(self.behavior, "snowflake", None)
                and getattr(self.behavior.snowflake, "auto_create_enriched_view", True)
            )
            if auto_enrich:
                from semabridge.converter.whole_table_all import match_whole_table_all_pattern
                _metrics_dict = {
                    (getattr(m, "unique_name", None) or getattr(m, "name", "")).casefold(): getattr(m, "expression", "")
                    for m in (getattr(sml, "metrics", []) or [])
                }
                for m in getattr(sml, "metrics", []) or []:
                    dax = getattr(m, "expression", "") or ""
                    sql = getattr(m, "sql_expression", "") or ""
                    ds = getattr(m, "dataset", None)
                    if not ds or ds in self.enriched_view_mapping:
                        continue
                    needs_enrich = False
                    if "ALL(" in dax.upper() or "REMOVEFILTERS" in dax.upper():
                        if match_whole_table_all_pattern(dax, fact_table=ds, metrics_dict=_metrics_dict) is not None:
                            needs_enrich = True
                    if not needs_enrich:
                        from semabridge.converter.scalar_dim_lookup import match_scalar_dim_lookup_pattern
                        if (
                            match_scalar_dim_lookup_pattern(dax) is not None
                            or re.search(r'\b_CURRENT_(?!DATE\b|TIMESTAMP\b|TIME\b|USER\b)[A-Za-z0-9_]+\b', sql or "", re.IGNORECASE)
                            or re.search(r'\b_CURRENT_(?!DATE\b|TIMESTAMP\b|TIME\b|USER\b)[A-Za-z0-9_]+\b', dax or "", re.IGNORECASE)
                        ):
                            needs_enrich = True
                    if needs_enrich:
                        safe_ds = self.identifier_sanitizer.sanitize_table_name(ds)
                        fq_view = f'"{self.config.database}"."{self.config.schema_name}"."{safe_ds}_ENRICHED"'
                        self.enriched_view_mapping[ds] = fq_view

            semantic_ddl = self._generate_semantic_view(sml)

            

            try:

                debug_file = _debug_ddl_path(sml)

                debug_file.parent.mkdir(parents=True, exist_ok=True)

                debug_file.write_text(semantic_ddl, encoding="utf-8")

            except Exception as exc:

                logger.warning("Failed to persist debug DDL: %s", exc)



            errors = validate_semantic_ddl(semantic_ddl)

            if errors:
                # One impossible metric must never fail the whole model.
                semantic_ddl, errors = self._isolate_unreachable_metrics(semantic_ddl, errors)
            if errors:

                raise ConnectorError("Invalid semantic DDL: " + "; ".join(errors))



            self._guard_relationship_clause(

                model_name=sml.unique_name or sml.label or "model",

                relationships=getattr(sml, "relationships", []),

                semantic_ddl=semantic_ddl,

                fail_on_missing=bool(getattr(self.behavior.snowflake, "fail_on_missing_relationships", True)),

            )

        finally:

            for dataset in sml.datasets:

                if dataset.unique_name in original_sources:

                    dataset.source_table = original_sources[dataset.unique_name]



        return [*all_ddls, semantic_ddl]



    def generate_ddls_from_osi(self, osi: OSIModel) -> list[str]:

        if not osi.datasets:

            return []



        self._reanchor_disconnected_fact_metrics(osi)

        snapshot_ddls, source_overrides = self.snapshot_orchestrator.build_for_osi(osi)

        all_ddls = list(snapshot_ddls)



        original_sources: dict[str, str] = {}

        try:

            for dataset in osi.datasets:

                if dataset.unique_name in source_overrides:

                    original_sources[dataset.unique_name] = dataset.source_table

                    dataset.source_table = source_overrides[dataset.unique_name]

            auto_enrich = bool(
                getattr(self.behavior, "snowflake", None)
                and getattr(self.behavior.snowflake, "auto_create_enriched_view", True)
            )
            if auto_enrich:
                from semabridge.converter.whole_table_all import match_whole_table_all_pattern
                _metrics_dict = {
                    (getattr(m, "unique_name", None) or getattr(m, "name", "")).casefold(): getattr(m, "expression", "")
                    for m in (getattr(osi, "metrics", []) or [])
                }
                for m in getattr(osi, "metrics", []) or []:
                    dax = getattr(m, "expression", "") or ""
                    sql = getattr(m, "sql_expression", "") or ""
                    ds = getattr(m, "dataset", None)
                    if not ds or ds in self.enriched_view_mapping:
                        continue
                    needs_enrich = False
                    if "ALL(" in dax.upper() or "REMOVEFILTERS" in dax.upper():
                        if match_whole_table_all_pattern(dax, fact_table=ds, metrics_dict=_metrics_dict) is not None:
                            needs_enrich = True
                    if not needs_enrich:
                        from semabridge.converter.scalar_dim_lookup import match_scalar_dim_lookup_pattern
                        if (
                            match_scalar_dim_lookup_pattern(dax) is not None
                            or re.search(r'\b_CURRENT_(?!DATE\b|TIMESTAMP\b|TIME\b|USER\b)[A-Za-z0-9_]+\b', sql or "", re.IGNORECASE)
                            or re.search(r'\b_CURRENT_(?!DATE\b|TIMESTAMP\b|TIME\b|USER\b)[A-Za-z0-9_]+\b', dax or "", re.IGNORECASE)
                        ):
                            needs_enrich = True
                    if needs_enrich:
                        safe_ds = self.identifier_sanitizer.sanitize_table_name(ds)
                        fq_view = f'"{self.config.database}"."{self.config.schema_name}"."{safe_ds}_ENRICHED"'
                        self.enriched_view_mapping[ds] = fq_view

            semantic_ddl = self._generate_semantic_view_from_osi(osi)

            

            try:

                debug_file = _debug_ddl_path(osi)

                debug_file.parent.mkdir(parents=True, exist_ok=True)

                debug_file.write_text(semantic_ddl, encoding="utf-8")

            except Exception as exc:

                logger.warning("Failed to persist debug DDL: %s", exc)



            errors = validate_semantic_ddl(semantic_ddl)

            if errors:

                raise ConnectorError("Invalid semantic DDL: " + "; ".join(errors))



            self._guard_relationship_clause(

                model_name=osi.unique_name or osi.label or "model",

                relationships=getattr(osi, "relationships", []),

                semantic_ddl=semantic_ddl,

                fail_on_missing=bool(getattr(self.behavior.snowflake, "fail_on_missing_relationships", True)),

            )

        finally:

            for dataset in osi.datasets:

                if dataset.unique_name in original_sources:

                    dataset.source_table = original_sources[dataset.unique_name]



        return [*all_ddls, semantic_ddl]



    def _generate_semantic_view(self, sml: SMLModel) -> str:

        """SML implementation via builders."""

        self._migrate_numeric_leading_identifiers(sml)

        self._apply_proactive_suffixes(sml)

        

        from semabridge.utils.name_translator import get_target_deployment_name

        

        view_name_raw = sml.unique_name or sml.label or "model"

        safe_view_name = get_target_deployment_name(view_name_raw, "snowflake")

        full_view_name = f'"{self.config.database}"."{self.config.schema_name}"."{safe_view_name}"'

        

        lines = [f"CREATE OR REPLACE SEMANTIC VIEW {full_view_name}"]

        definitions = []

        registry = AliasRegistry()

        

        # PRE-COMPUTE: METRIC COUNTS AND RELATED DATASETS

        metric_counts = {}

        for m in sml.metrics:

            if m.dataset: metric_counts[m.dataset] = metric_counts.get(m.dataset, 0) + 1

        related_ds = {r.from_dataset for r in sml.relationships if r.is_active} | {r.to_dataset for r in sml.relationships if r.is_active}



        # TABLES

        tbuilder = TablesClauseBuilder(

            self.identifier_sanitizer, self.schema_manager, self.config, self.behavior,

            self.live_schema_metadata, cursor=self.cursor,

            enriched_view_mapping=self.enriched_view_mapping,

            failed_enrichment_datasets=self.failed_enrichment_datasets,

            drop_ledger=getattr(self, "drop_ledger", None),

        )

        tables_lines, declared_pk, rel_pk_map, ds_lookup, ds_by_name, live_ds_lookup = tbuilder.build_for_sml(sml, registry, metric_counts, related_ds)

        if tables_lines: definitions.append("TABLES (\n" + ",\n".join(tables_lines) + "\n)")



        # RELATIONSHIPS

        rel_lines = self.relationships_builder.build_for_sml(sml, registry.dataset_aliases, ds_by_name, ds_lookup, declared_pk, rel_pk_map)

        if rel_lines: definitions.append("RELATIONSHIPS (\n" + ",\n".join(rel_lines) + "\n)")



        # PRE-EMIT INTEGRITY CHECK

        self._validate_pre_emit_integrity(declared_pk, rel_lines, sml.relationships, registry.dataset_aliases, ds_by_name)



        # FACTS (numeric non-key fact columns, placed between RELATIONSHIPS and DIMENSIONS)
        facts_lines, fact_phys_keys = self._build_facts_clause(
            sml, registry.dataset_aliases, ds_by_name, ds_lookup, live_ds_lookup
        )
        if facts_lines:
            definitions.append("FACTS (\n" + ",\n".join(facts_lines) + "\n)")

        # DIMENSIONS

        measure_cols = self._collect_measure_columns(sml, ds_lookup)

        dims_lines, _missing = self.dimensions_builder.build_for_sml(
            sml, registry.dataset_aliases, ds_by_name, ds_lookup, measure_cols,
            live_col_lookup=live_ds_lookup, excluded_fact_cols=fact_phys_keys,
        )

        for _ds, _cols in _missing.items():

            self.missing_dims.setdefault(_ds, [])

            for _c in _cols:

                if _c not in self.missing_dims[_ds]:

                    self.missing_dims[_ds].append(_c)

        dimensions_block_idx = None

        if dims_lines:

            dimensions_block_idx = len(definitions)

            definitions.append("DIMENSIONS (\n" + ",\n".join(dims_lines) + "\n)")



        # METRICS

        from semabridge.utils.identifier_normalizer import IdentifierNormalizer

        alias_by_raw = IdentifierNormalizer(self.identifier_sanitizer).build_alias_lookup(sml.datasets, registry.dataset_aliases)

        all_phys = {c for cols in ds_lookup.values() for c in cols}

        emittable = {self.identifier_sanitizer.to_alias(m.unique_name) for m in sml.metrics if (m.source_column and m.aggregation) or m.sql_expression or getattr(m, "expression", None)}



        self.metrics_builder.enriched_view_mapping = self.enriched_view_mapping
        self.metrics_builder.failed_enrichment_datasets = self.failed_enrichment_datasets
        self.metrics_builder.failed_enriched_view_datasets = getattr(self, "failed_enriched_view_datasets", {})
        self.metrics_builder.live_schema_metadata = self.live_schema_metadata

        self.metrics_builder.no_populated_date_link_datasets = self.no_populated_date_link_datasets

        # Pass emitted dimensions and physical-to-emitted mapping so NON ADDITIVE BY
        # and PARTITION BY EXCLUDING resolve to the exact declared dimension names in DIMENSIONS
        _emitted_dims = {}
        _emitted_dim_by_phys = {}
        for _dl in (dims_lines or []):
            _dm = re.match(r'^\s*(?:(?:PRIVATE|PUBLIC)\s+)?([A-Za-z0-9_]+)\."([^"]+)"\s+AS\s+([A-Za-z0-9_]+)\."([^"]+)"', _dl)
            if _dm:
                _t_alias = _dm.group(1).upper()
                _emitted = _dm.group(2)
                _phys_col = _dm.group(4)
                _emitted_dims.setdefault(_t_alias, []).append(_emitted)
                _emitted_dim_by_phys[(_t_alias, _phys_col.upper())] = _emitted
                _emitted_dim_by_phys[(_t_alias, _emitted.upper())] = _emitted
            else:
                _dm2 = re.match(r'^\s*(?:(?:PRIVATE|PUBLIC)\s+)?([A-Za-z0-9_]+)\."([^"]+)"\s+AS', _dl)
                if _dm2:
                    _t_alias = _dm2.group(1).upper()
                    _emitted = _dm2.group(2)
                    _emitted_dims.setdefault(_t_alias, []).append(_emitted)
                    _emitted_dim_by_phys[(_t_alias, _emitted.upper())] = _emitted
        self.metrics_builder.emitted_dimensions = _emitted_dims
        self.metrics_builder.emitted_dim_by_phys = _emitted_dim_by_phys

        metrics_lines = self.metrics_builder.build_for_sml(sml, registry.dataset_aliases, ds_by_name, ds_lookup, alias_by_raw, all_phys, emittable)



        # CROSS-CLAUSE DEDUPLICATION

        if dims_lines and metrics_lines and dimensions_block_idx is not None:

            metrics_lines, definitions[dimensions_block_idx] = self._deduplicate_cross_clause(metrics_lines, dims_lines, definitions[dimensions_block_idx])



        if metrics_lines: definitions.append("METRICS (\n" + "\n".join(metrics_lines) + "\n)")

        # AI_VERIFIED_QUERIES
        vqueries = list(getattr(sml, "verified_queries", []) or [])
        if not vqueries and getattr(self, "project_id", None):
            try:
                from semabridge.ai.verified_queries_service import list_verified_queries_for_project
                vqueries = list_verified_queries_for_project(self.project_id)
            except Exception as exc:
                logger.debug("Could not load verified queries from database: %s", exc)

        vq_clause = self._build_ai_verified_queries_clause(vqueries, safe_view_name)
        if vq_clause:
            definitions.append(vq_clause)

        final_ddl = lines[0] + "\n" + "\n".join(definitions) + ";"

        return fix_global_sums(final_ddl, self.translator)



    def _generate_semantic_view_from_osi(self, osi: OSIModel) -> str:

        """OSI implementation via builders."""

        self._apply_proactive_suffixes(osi)

        from semabridge.utils.name_translator import get_target_deployment_name

        

        view_name_raw = osi.unique_name or osi.label or "model"

        safe_view_name = get_target_deployment_name(view_name_raw, "snowflake")

        full_view_name = f'"{self.config.database}"."{self.config.schema_name}"."{safe_view_name}"'



        

        lines = [f"CREATE OR REPLACE SEMANTIC VIEW {full_view_name}"]

        definitions = []

        registry = AliasRegistry()

        

        metric_counts = {}

        for m in osi.metrics:

            if m.dataset: metric_counts[m.dataset] = metric_counts.get(m.dataset, 0) + 1

        related_ds = {r.from_dataset for r in osi.relationships if r.is_active} | {r.to_dataset for r in osi.relationships if r.is_active}



        # TABLES

        tbuilder = TablesClauseBuilder(

            self.identifier_sanitizer, self.schema_manager, self.config, self.behavior,

            self.live_schema_metadata, cursor=self.cursor,

            enriched_view_mapping=self.enriched_view_mapping,

            failed_enrichment_datasets=self.failed_enrichment_datasets,

            drop_ledger=getattr(self, "drop_ledger", None),

        )

        tables_lines, declared_pk, rel_pk_map, ds_lookup, ds_by_name, live_ds_lookup = tbuilder.build_for_osi(osi, registry, metric_counts, related_ds)

        if tables_lines: definitions.append("TABLES (\n" + ",\n".join(tables_lines) + "\n)")



        # RELATIONSHIPS

        rel_lines = self.relationships_builder.build_for_osi(osi, registry.dataset_aliases, ds_by_name, ds_lookup, declared_pk, rel_pk_map)

        if rel_lines: definitions.append("RELATIONSHIPS (\n" + ",\n".join(rel_lines) + "\n)")



        # FACTS (numeric non-key fact columns, placed between RELATIONSHIPS and DIMENSIONS)
        facts_lines, fact_phys_keys = self._build_facts_clause(
            osi, registry.dataset_aliases, ds_by_name, ds_lookup, live_ds_lookup
        )
        if facts_lines:
            definitions.append("FACTS (\n" + ",\n".join(facts_lines) + "\n)")

        # DIMENSIONS

        measure_cols = self._collect_measure_columns(osi, ds_lookup)

        dims_lines, _missing = self.dimensions_builder.build_for_osi(
            osi, registry.dataset_aliases, ds_by_name, ds_lookup, measure_cols,
            live_col_lookup=live_ds_lookup, excluded_fact_cols=fact_phys_keys,
        )

        for _ds, _cols in _missing.items():

            self.missing_dims.setdefault(_ds, [])

            for _c in _cols:

                if _c not in self.missing_dims[_ds]:

                    self.missing_dims[_ds].append(_c)

        dimensions_block_idx = None

        if dims_lines:

            dimensions_block_idx = len(definitions)

            definitions.append("DIMENSIONS (\n" + ",\n".join(dims_lines) + "\n)")



        # METRICS

        from semabridge.utils.identifier_normalizer import IdentifierNormalizer

        alias_by_raw = IdentifierNormalizer(self.identifier_sanitizer).build_alias_lookup(osi.datasets, registry.dataset_aliases)

        all_phys = {c for cols in ds_lookup.values() for c in cols}

        emittable = {self.identifier_sanitizer.to_alias(m.unique_name) for m in osi.metrics if (m.source_column and m.aggregation) or getattr(m, "expression", None) or getattr(m, "sql_expression", None)}

        

        self.metrics_builder.enriched_view_mapping = self.enriched_view_mapping
        self.metrics_builder.failed_enrichment_datasets = self.failed_enrichment_datasets
        self.metrics_builder.failed_enriched_view_datasets = getattr(self, "failed_enriched_view_datasets", {})
        self.metrics_builder.live_schema_metadata = self.live_schema_metadata

        self.metrics_builder.no_populated_date_link_datasets = self.no_populated_date_link_datasets

        # Pass emitted dimensions and physical-to-emitted mapping so NON ADDITIVE BY
        # and PARTITION BY EXCLUDING resolve to the exact declared dimension names in DIMENSIONS
        _emitted_dims = {}
        _emitted_dim_by_phys = {}
        for _dl in (dims_lines or []):
            _dm = re.match(r'^\s*(?:(?:PRIVATE|PUBLIC)\s+)?([A-Za-z0-9_]+)\."([^"]+)"\s+AS\s+([A-Za-z0-9_]+)\."([^"]+)"', _dl)
            if _dm:
                _t_alias = _dm.group(1).upper()
                _emitted = _dm.group(2)
                _phys_col = _dm.group(4)
                _emitted_dims.setdefault(_t_alias, []).append(_emitted)
                _emitted_dim_by_phys[(_t_alias, _phys_col.upper())] = _emitted
                _emitted_dim_by_phys[(_t_alias, _emitted.upper())] = _emitted
            else:
                _dm2 = re.match(r'^\s*(?:(?:PRIVATE|PUBLIC)\s+)?([A-Za-z0-9_]+)\."([^"]+)"\s+AS', _dl)
                if _dm2:
                    _t_alias = _dm2.group(1).upper()
                    _emitted = _dm2.group(2)
                    _emitted_dims.setdefault(_t_alias, []).append(_emitted)
                    _emitted_dim_by_phys[(_t_alias, _emitted.upper())] = _emitted
        self.metrics_builder.emitted_dimensions = _emitted_dims
        self.metrics_builder.emitted_dim_by_phys = _emitted_dim_by_phys

        metrics_lines = self.metrics_builder.build_for_osi(osi, registry.dataset_aliases, ds_by_name, ds_lookup, alias_by_raw, all_phys, emittable)

        

        if dims_lines and metrics_lines and dimensions_block_idx is not None:

            metrics_lines, definitions[dimensions_block_idx] = self._deduplicate_cross_clause(metrics_lines, dims_lines, definitions[dimensions_block_idx])



        if metrics_lines: definitions.append("METRICS (\n" + "\n".join(metrics_lines) + "\n)")

        # AI_VERIFIED_QUERIES
        vqueries = list(getattr(osi, "verified_queries", []) or [])
        if not vqueries and getattr(self, "project_id", None):
            try:
                from semabridge.ai.verified_queries_service import list_verified_queries_for_project
                vqueries = list_verified_queries_for_project(self.project_id)
            except Exception as exc:
                logger.debug("Could not load verified queries from database: %s", exc)

        vq_clause = self._build_ai_verified_queries_clause(vqueries, safe_view_name)
        if vq_clause:
            definitions.append(vq_clause)

        final_ddl = lines[0] + "\n" + "\n".join(definitions) + ";"

        return fix_global_sums(final_ddl, self.translator)



    @staticmethod

    def _sanitize_view_name(name: str) -> str:

        """Preserve model name casing for semantic-view object names."""

        raw = str(name or "").strip() or "model"

        clean = re.sub(r"[^A-Za-z0-9_$]", "_", raw)

        clean = re.sub(r"_+", "_", clean).strip("_")

        if not clean:

            clean = "model"

        if clean[0].isdigit():

            clean = f"_{clean}"

        return clean



    def _collect_measure_columns(self, model: Any, ds_lookup: Dict[str, Set[str]]) -> Set[Tuple[str, str]]:

        measure_columns = set()

        for metric in model.metrics:

            if metric.source_column:

                col_norm = self.identifier_sanitizer.sanitize_column(metric.source_column)

                measure_columns.add((str(metric.dataset or "").strip().casefold(), col_norm))

                for ds_name, cols in ds_lookup.items():

                    if col_norm in {c.upper() for c in cols}:

                        measure_columns.add((ds_name.strip().casefold(), col_norm))

        return measure_columns



    def _build_facts_clause(
        self,
        model: Any,
        dataset_aliases: Dict[str, str],
        ds_by_name: Dict[str, Any],
        ds_lookup: Dict[str, Set[str]],
        live_ds_lookup: Optional[Dict[str, Set[str]]],
    ) -> Tuple[List[str], Set[Tuple[str, str]]]:
        """Emit numeric non-key fact columns in the semantic-view FACTS clause."""
        facts_lines: List[str] = []
        fact_phys_keys: Set[Tuple[str, str]] = set()
        rels = list(getattr(model, "relationships", []) or [])

        many_side: Set[str] = set()
        one_side: Set[str] = set()
        active_n1 = False
        rel_cols_by_ds: Dict[str, Set[str]] = {}
        for rel in rels:
            for c in getattr(rel, "from_columns", None) or []:
                rel_cols_by_ds.setdefault(str(getattr(rel, "from_dataset", "") or "").casefold(), set()).add(str(c).strip().upper())
            for c in getattr(rel, "to_columns", None) or []:
                rel_cols_by_ds.setdefault(str(getattr(rel, "to_dataset", "") or "").casefold(), set()).add(str(c).strip().upper())
            if not getattr(rel, "is_active", True):
                continue
            card = getattr(rel, "cardinality", None)
            card_str = str(getattr(card, "value", card) or "many_to_one").lower().replace("-", "_").strip()
            if card_str in ("many_to_one", "manytoone", "m:1", "*:1", ""):
                active_n1 = True
                if getattr(rel, "from_dataset", None):
                    many_side.add(rel.from_dataset)
                if getattr(rel, "to_dataset", None):
                    one_side.add(rel.to_dataset)
            elif card_str in ("one_to_many", "onetomany", "1:m", "1:*"):
                active_n1 = True
                if getattr(rel, "to_dataset", None):
                    many_side.add(rel.to_dataset)
                if getattr(rel, "from_dataset", None):
                    one_side.add(rel.from_dataset)

        metric_names_by_ds: Dict[str, Set[str]] = {}
        for m in getattr(model, "metrics", []) or []:
            m_ds = str(getattr(m, "dataset", "") or "").casefold()
            m_alias = self.identifier_sanitizer.to_alias(str(getattr(m, "unique_name", "") or "")).upper()
            if m_alias:
                metric_names_by_ds.setdefault(m_ds, set()).add(m_alias)

        _NUMERIC_TYPES = {"integer", "float", "decimal", "int64", "double", "number"}
        model_name = getattr(model, "unique_name", None) or getattr(model, "label", None)

        for ds_name, ds in ds_by_name.items():
            alias = dataset_aliases.get(ds_name)
            if not alias:
                continue
            if active_n1:
                is_fact = ds_name in (many_side - one_side) or getattr(ds, "table_type", "").upper() == "FACT"
            else:
                is_fact = bool(getattr(ds, "is_fact", False)) or getattr(ds, "table_type", "").upper() == "FACT"
            if not is_fact:
                continue

            ds_rel_cols = rel_cols_by_ds.get(ds_name.casefold(), set())
            ds_metric_names = metric_names_by_ds.get(ds_name.casefold(), set())
            live_cols = (live_ds_lookup or {}).get(ds_name)
            known_cols = ds_lookup.get(ds_name, set())

            for col in getattr(ds, "columns", []) or []:
                c_name = str(getattr(col, "unique_name", "") or "")
                if not c_name or c_name == "_" or c_name.startswith(("RowNumber", "_", "_CURRENT_", "_ALL_", "_COL_")):
                    continue
                if getattr(col, "is_key", False):
                    continue
                if getattr(col, "is_calculated", False):
                    continue
                src_expr = getattr(col, "source_expression", None)
                if src_expr and not IdentifierSanitizer.is_physical_source_column(src_expr):
                    continue
                dt = getattr(col, "data_type", None)
                dt_str = str(getattr(dt, "value", dt) or "").lower()
                if dt_str not in _NUMERIC_TYPES:
                    continue

                phys_col = self.schema_manager._resolve_physical_column_name(ds, c_name)
                if not phys_col:
                    continue
                if c_name.strip().upper() in ds_rel_cols or phys_col.strip().upper() in ds_rel_cols:
                    continue
                if live_cols is not None:
                    if phys_col not in live_cols:
                        continue
                elif known_cols and phys_col not in known_cols:
                    continue

                semantic_name = self.sanitizer.sanitize_semantic_name(
                    str(getattr(col, "label", None) or c_name)
                )
                if semantic_name.upper() in ds_metric_names:
                    continue
                key = (alias.upper(), phys_col.upper())
                if key in fact_phys_keys:
                    continue
                fact_phys_keys.add(key)
                priv = "PRIVATE " if (getattr(col, "is_hidden", False) or getattr(ds, "is_hidden", False)) else ""
                facts_lines.append(
                    f'  {priv}{alias}."{semantic_name}" AS '
                    f'{self.sanitizer.format_physical_column_ref(alias, phys_col, model_name=model_name)}'
                )

        return facts_lines, fact_phys_keys

    def _deduplicate_cross_clause(self, metrics_lines: List[str], dims_lines: List[str], dims_block: str) -> Tuple[List[str], str]:

        metric_keys = {extract_expr_key(line) for line in metrics_lines if extract_expr_key(line)}

        filtered_dims = [line for line in dims_lines if extract_expr_key(line) not in metric_keys]

        if len(filtered_dims) < len(dims_lines):

            logger.warning("Removed duplicate entries from DIMENSIONS that exist in METRICS")

            dims_block = "DIMENSIONS (\n" + ",\n".join(filtered_dims) + "\n)" if filtered_dims else ""

        return metrics_lines, dims_block

    def _build_ai_verified_queries_clause(
        self,
        queries: List[Any],
        view_name: str,
    ) -> Optional[str]:
        """Validate verified queries against the semantic view and emit the AI_VERIFIED_QUERIES clause.

        Invalid queries are reported and excluded (never silently dropped).
        """
        if not queries:
            return None

        import time
        from semabridge.connectors.sql_guard import validate_safe_sql

        valid_entries = []
        for item in queries:
            if isinstance(item, dict):
                q_name = item.get("name") or item.get("unique_name") or "query"
                question = str(item.get("question") or "").strip()
                sql = str(item.get("sql") or "").strip()
                verified_at = int(item.get("verified_at") or time.time())
                is_onboarding = "TRUE" if bool(item.get("is_onboarding", False)) else "FALSE"
                steward = str(item.get("verified_by") or "")
            else:
                q_name = getattr(item, "name", None) or getattr(item, "unique_name", None) or "query"
                question = str(getattr(item, "question", "") or "").strip()
                sql = str(getattr(item, "sql", "") or "").strip()
                verified_at = int(getattr(item, "verified_at", 0) or time.time())
                is_onboarding = "TRUE" if bool(getattr(item, "is_onboarding", False)) else "FALSE"
                steward = str(getattr(item, "verified_by", "") or "")

            q_alias = re.sub(r"[^A-Za-z0-9_]", "_", q_name).strip("_") or "verified_query"
            steward_clean = steward.replace("'", "''")

            # 1. Syntax & security validation
            is_valid = True
            err_msg = ""
            if not sql or not question:
                is_valid = False
                err_msg = "Question or SQL statement is empty."
            else:
                try:
                    validate_safe_sql(sql)
                    clean_sql = re.sub(r"--[^\r\n]*", "", sql)
                    clean_sql = re.sub(r"/\*.*?\*/", "", clean_sql, flags=re.DOTALL).strip()
                    if not re.match(r"^(SELECT|WITH)\b", clean_sql, re.IGNORECASE):
                        is_valid = False
                        err_msg = "Only read-only SELECT or WITH statements are allowed."
                except Exception as exc:
                    is_valid = False
                    err_msg = f"SQL security guard rejected statement: {exc}"

            # 2. Syntax check for unbalanced quotes / parentheses
            if is_valid:
                if sql.count("(") != sql.count(")"):
                    is_valid = False
                    err_msg = "Unbalanced parentheses in query SQL."
                elif sql.count("'") % 2 != 0:
                    is_valid = False
                    err_msg = "Unclosed single quote in query SQL."

            # 3. Live warehouse compilation check if cursor is available
            if is_valid and self.cursor:
                try:
                    test_compile_sql = f"SELECT * FROM ({sql.rstrip(';')}) WHERE 1=0"
                    self.cursor.execute(test_compile_sql)
                except Exception as exc:
                    is_valid = False
                    err_msg = f"Warehouse compilation failed: {exc}"

            if not is_valid:
                warning_text = (
                    f"Verified query '{q_alias}' failed validation against semantic view '{view_name}': {err_msg}. "
                    f"Excluded from DDL."
                )
                logger.warning(warning_text)
                if hasattr(self, "validation_advisories"):
                    self.validation_advisories.append(warning_text)
                continue

            escaped_q = question.replace("\\", "\\\\").replace("'", "''")
            escaped_sql = sql.replace("\\", "\\\\").replace("'", "''")

            entry = (
                f"    {q_alias} AS (\n"
                f"      QUESTION '{escaped_q}'\n"
                f"      VERIFIED_AT {verified_at}\n"
                f"      ONBOARDING_QUESTION {is_onboarding}\n"
                f"      VERIFIED_BY '(STEWARD = {steward_clean})'\n"
                f"      SQL '{escaped_sql}'\n"
                f"    )"
            )
            valid_entries.append(entry)

        if not valid_entries:
            return None

        return "AI_VERIFIED_QUERIES (\n" + ",\n".join(valid_entries) + "\n)"



    def _precompute_duplicate_mappings(self, model: Any, is_osi: bool = False) -> None:

        """Persist duplicate mappings for all datasets/metrics before emit."""

        if is_osi:

            self._precompute_duplicate_mappings_for_osi(model)

        else:

            self._precompute_duplicate_mappings_for_sml(model)



    def _precompute_duplicate_mappings_for_sml(self, sml: SMLModel) -> None:

        for dataset in sml.datasets:

            self._collect_physical_source_columns(dataset)



        metric_base_totals: dict[str, int] = {}

        for metric in sml.metrics:

            metric_base_alias = self.identifier_sanitizer.to_alias(metric.unique_name)

            metric_base_totals[metric_base_alias] = metric_base_totals.get(metric_base_alias, 0) + 1



        metric_namespace = self._duplicate_namespace_key(sml.unique_name or sml.label)

        metric_base_seen: dict[str, int] = {}

        metric_signature_seen: dict[str, int] = {}

        

        for metric in sml.metrics:

            metric_base_alias = self.identifier_sanitizer.to_alias(metric.unique_name)

            if metric_base_totals.get(metric_base_alias, 0) > 1:

                metric_seen_idx = metric_base_seen.get(metric_base_alias, 0) + 1

                metric_base_seen[metric_base_alias] = metric_seen_idx

                

                entity_name = metric.dataset or "UnknownEntity"

                field_name = metric.unique_name or "UnknownField"

                collision_hash = self._generate_deterministic_hash(entity_name, field_name)

                preferred_name = f"{metric_base_alias}_{collision_hash}".upper()



                metric_signature_seed = self._build_duplicate_signature_seed(

                    source_name=metric.unique_name,

                    source_expression=getattr(metric, "sql_expression", None) or metric.expression,

                    data_type=None,

                    aggregation=metric.aggregation.value if metric.aggregation else None,

                )

                sig_idx = metric_signature_seen.get(metric_signature_seed, 0) + 1

                metric_signature_seen[metric_signature_seed] = sig_idx

                metric_signature = f"{metric_signature_seed}::occ{sig_idx}"



                self._resolve_persistent_duplicate_name(

                    scope_type="metric",

                    namespace_key=metric_namespace,

                    dataset_key=self.identifier_sanitizer.to_alias(metric.dataset),

                    normalized_base=metric_base_alias,

                    source_name=metric.unique_name,

                    source_signature=metric_signature,

                    preferred_name=preferred_name,

                )



    def _precompute_duplicate_mappings_for_osi(self, osi: OSIModel) -> None:

        for dataset in osi.datasets:

            self._collect_physical_source_columns_osi(dataset)



        metric_base_totals: dict[str, int] = {}

        for metric in osi.metrics:

            base_alias = self.identifier_sanitizer.to_alias(metric.unique_name)

            metric_base_totals[base_alias] = metric_base_totals.get(base_alias, 0) + 1



        metric_namespace = self._duplicate_namespace_key(osi.unique_name or osi.label)

        metric_base_seen: dict[str, int] = {}

        metric_signature_seen: dict[str, int] = {}

        for metric in osi.metrics:

            metric_base_alias = self.identifier_sanitizer.to_alias(metric.unique_name)

            if metric_base_totals.get(metric_base_alias, 0) > 1:

                metric_seen_idx = metric_base_seen.get(metric_base_alias, 0) + 1

                metric_base_seen[metric_base_alias] = metric_seen_idx

                

                entity_name = metric.dataset or "UnknownEntity"

                field_name = metric.unique_name or "UnknownField"

                collision_hash = self._generate_deterministic_hash(entity_name, field_name)

                preferred_name = f"{metric_base_alias}_{collision_hash}".upper()



                metric_signature_seed = self._build_duplicate_signature_seed(

                    source_name=metric.unique_name,

                    source_expression=getattr(metric, "sql_expression", None) or metric.expression,

                    data_type=None,

                    aggregation=metric.aggregation.value if metric.aggregation else None,

                )

                sig_idx = metric_signature_seen.get(metric_signature_seed, 0) + 1

                metric_signature_seen[metric_signature_seed] = sig_idx

                metric_signature = f"{metric_signature_seed}::occ{sig_idx}"



                self._resolve_persistent_duplicate_name(

                    scope_type="metric",

                    namespace_key=metric_namespace,

                    dataset_key=self.identifier_sanitizer.to_alias(metric.dataset),

                    normalized_base=metric_base_alias,

                    source_name=metric.unique_name,

                    source_signature=metric_signature,

                    preferred_name=preferred_name,

                )



    def _collect_physical_source_columns(self, dataset: SMLDataset) -> None:

        valid_columns = []

        base_totals: dict[str, int] = {}

        for col in dataset.columns:

            if col.unique_name.startswith("RowNumber") or col.unique_name.startswith("_"):

                continue

            source_expr = getattr(col, 'source_expression', None)

            if source_expr and not IdentifierSanitizer.is_physical_source_column(source_expr):

                continue

            valid_columns.append(col)

            safe_base = self.identifier_sanitizer.sanitize_column(col.unique_name)

            base_totals[safe_base] = base_totals.get(safe_base, 0) + 1



        base_seen: dict[str, int] = {}

        signature_seen: dict[str, int] = {}

        namespace_key = self._duplicate_namespace_key()

        dataset_key = self.identifier_sanitizer.to_alias(dataset.source_table or dataset.unique_name)

        

        for col in valid_columns:

            safe_base = self.identifier_sanitizer.sanitize_column(col.unique_name)

            next_idx = base_seen.get(safe_base, 0) + 1

            base_seen[safe_base] = next_idx



            if base_totals.get(safe_base, 0) > 1:

                signature_seed = self._build_duplicate_signature_seed(

                    source_name=col.unique_name,

                    source_expression=getattr(col, "source_expression", None),

                    data_type=str(getattr(col, "data_type", "")),

                )

                sig_idx = signature_seen.get(signature_seed, 0) + 1

                signature_seen[signature_seed] = sig_idx

                source_signature = f"{signature_seed}::occ{sig_idx}"

                

                entity_name = dataset.source_table or dataset.unique_name or "UnknownEntity"

                field_name = col.unique_name or "UnknownField"

                collision_hash = self._generate_deterministic_hash(entity_name, field_name)

                preferred_name = f"{safe_base}_{collision_hash}".upper()

                self._resolve_persistent_duplicate_name(

                    scope_type="column",

                    namespace_key=namespace_key,

                    dataset_key=dataset_key,

                    normalized_base=safe_base,

                    source_name=col.unique_name,

                    source_signature=source_signature,

                    preferred_name=preferred_name,

                )



    def _collect_physical_source_columns_osi(self, dataset: OSIDataset) -> None:

        valid_columns = []

        base_totals: dict[str, int] = {}

        for col in dataset.columns:

            if col.unique_name.startswith("RowNumber") or col.unique_name.startswith("_"):

                continue

            source_expr = getattr(col, "source_expression", None)

            if source_expr and not IdentifierSanitizer.is_physical_source_column(source_expr):

                continue

            valid_columns.append(col)

            safe_base = self.identifier_sanitizer.sanitize_column(col.unique_name)

            base_totals[safe_base] = base_totals.get(safe_base, 0) + 1



        base_seen: dict[str, int] = {}

        signature_seen: dict[str, int] = {}

        namespace_key = self._duplicate_namespace_key()

        dataset_key = self.identifier_sanitizer.to_alias(dataset.source_table or dataset.unique_name)

        for col in valid_columns:

            safe_base = self.identifier_sanitizer.sanitize_column(col.unique_name)

            next_idx = base_seen.get(safe_base, 0) + 1

            base_seen[safe_base] = next_idx



            if base_totals.get(safe_base, 0) > 1:

                signature_seed = self._build_duplicate_signature_seed(

                    source_name=col.unique_name,

                    source_expression=getattr(col, "source_expression", None),

                    data_type=str(getattr(col, "data_type", "")),

                )

                sig_idx = signature_seen.get(signature_seed, 0) + 1

                signature_seen[signature_seed] = sig_idx

                source_signature = f"{signature_seed}::occ{sig_idx}"

                

                entity_name = dataset.source_table or dataset.unique_name or "UnknownEntity"

                field_name = col.unique_name or "UnknownField"

                collision_hash = self._generate_deterministic_hash(entity_name, field_name)

                preferred_name = f"{safe_base}_{collision_hash}".upper()

                self._resolve_persistent_duplicate_name(

                    scope_type="column",

                    namespace_key=namespace_key,

                    dataset_key=dataset_key,

                    normalized_base=safe_base,

                    source_name=col.unique_name,

                    source_signature=source_signature,

                    preferred_name=preferred_name,

                )



    @staticmethod

    def _generate_deterministic_hash(entity_name: str, field_name: str) -> str:

        """Generate a consistent 4-character uppercase hash for a given entity and field."""

        seed_str = f"{entity_name}{field_name}".encode('utf-8')

        full_hash = hashlib.sha256(seed_str).hexdigest()

        return full_hash[:4].upper()



    def _duplicate_namespace_key(self, model_name: Optional[str] = None) -> str:

        parts = [

            self.identifier_sanitizer.to_alias(self.config.database or "DB"),

            self.identifier_sanitizer.to_alias(self.config.schema_name or "SCHEMA"),

        ]

        if model_name:

            parts.append(self.identifier_sanitizer.to_alias(model_name))

        return ".".join(parts)



    def _build_duplicate_signature_seed(self, source_name: str, source_expression: Optional[str], data_type: Optional[str], aggregation: Optional[str] = None) -> str:

        return "|".join([source_name or "", source_expression or "", data_type or "", aggregation or ""])



    def _resolve_persistent_duplicate_name(self, scope_type: str, namespace_key: str, dataset_key: str, normalized_base: str, source_name: str, source_signature: str, preferred_name: str) -> str:

        if not self.dup_name_repo:

            return preferred_name

        try:
            assigned = self.dup_name_repo.get_or_create_assigned_name(
                scope_type=scope_type, namespace_key=namespace_key, dataset_key=dataset_key, 
                normalized_base=normalized_base, source_name=source_name, source_signature=source_signature, 
                preferred_name=preferred_name
            )
            return str(assigned) if assigned else preferred_name
        except Exception as exc:

            logger.warning("Duplicate mapping failed for %s: %s", source_name, exc)

            return preferred_name



    def _apply_proactive_suffixes(self, model: Any) -> None:

        """Proactively append structural suffixes for specific naming strategies.



        Only activates when naming_strategy is 'source_prefix' or 'entity_suffix'

        at the project level. For 'deterministic_hash' (the default), collision

        suffixes are applied reactively in the duplicate-mapping pipeline.

        """

        naming_strategy = str(getattr(self.config, "naming_strategy", "deterministic_hash")).strip().lower()

        if naming_strategy not in ("source_prefix", "entity_suffix"):

            return



        suffix = "_HK"

        for ds in getattr(model, "datasets", []):

            for col in getattr(ds, "columns", []):

                col_name = str(col.unique_name or "").upper()

                # Apply suffix to ID fields if not already suffixed

                if col_name.endswith("_ID") and not col_name.endswith(suffix):

                    col.unique_name = f"{col.unique_name}{suffix}"



    def _migrate_numeric_leading_identifiers(self, model: Any) -> None:

        """Snowflake semantic identifiers cannot reliably start with digits."""

        for ds in model.datasets:

            if ds.unique_name and ds.unique_name[0].isdigit():

                ds.unique_name = f"_{ds.unique_name}"

            for col in ds.columns:

                if col.unique_name and col.unique_name[0].isdigit():

                    col.unique_name = f"_{col.unique_name}"

        for metric in model.metrics:

            if metric.unique_name and metric.unique_name[0].isdigit():

                metric.unique_name = f"_{metric.unique_name}"

            if metric.dataset and metric.dataset[0].isdigit():

                metric.dataset = f"_{metric.dataset}"



    def _guard_relationship_clause(

        self,

        model_name: str,

        relationships: list[Any],

        semantic_ddl: str,

        *,

        fail_on_missing: bool,

    ) -> None:

        """Detect and block relationship loss between model and emitted DDL."""

        active_relationships = 0

        for rel in relationships or []:

            if not getattr(rel, "is_active", True):

                continue

            if (

                getattr(rel, "from_dataset", None)

                and getattr(rel, "to_dataset", None)

                and (getattr(rel, "from_columns", None) or [])

                and (getattr(rel, "to_columns", None) or [])

            ):

                active_relationships += 1



        if active_relationships == 0:

            return



        has_relationship_clause = bool(

            re.search(r"\bRELATIONSHIPS\s*\(", semantic_ddl or "", re.IGNORECASE)

        )

        if has_relationship_clause:

            return



        msg = (

            f"Model '{model_name}' has {active_relationships} active relationship(s), "

            "but generated semantic-view DDL has no RELATIONSHIPS clause. "

            "Aborting deploy to prevent relationship loss in Snowflake."

        )

        if fail_on_missing:

            logger.error(msg)

            raise ValueError(msg)

        logger.warning(msg)



    @staticmethod

    def _select_semantic_view_ddl(ddls: list[str]) -> str:

        """Pick the semantic-view statement from a list of DDLs."""

        for ddl in ddls:

            if re.search(r"\bCREATE\s+OR\s+REPLACE\s+SEMANTIC\s+VIEW\b", ddl, re.IGNORECASE):

                return ddl

        return ddls[0] if ddls else ""



    _UNREACHABLE_RE = re.compile(
        r"^Metric '([^.']+)\.([^']+)': aggregates columns from \[([^\]]*)\], not reachable"
    )

    def _isolate_unreachable_metrics(self, semantic_ddl: str, errors: list[str]) -> tuple[str, list[str]]:
        """Turn per-metric reachability errors (Snowflake 010219) into NULL
        placeholders with the reason, instead of failing the whole model.

        A metric that aggregates columns of a table it cannot reach through
        many-to-one relationships (e.g. across a many-to-many bridge) cannot
        be computed by a Snowflake semantic view -- a by-design limitation.
        Metrics derived from it are nulled too (isolate_item cascades).
        Returns (ddl, remaining errors); structural errors are left as is.
        """
        from semabridge.connectors.ddl_validator import validate_semantic_ddl
        from semabridge.connectors.snowflake_emitter_parts.semantic_view_items import (
            SemanticViewDDL,
            isolate_item,
        )

        ledger = getattr(self, "drop_ledger", None)
        for _ in range(5):  # cascades can expose new findings
            targets = [(m, e) for e in errors for m in [self._UNREACHABLE_RE.match(e)] if m]
            if not targets:
                return semantic_ddl, errors
            view = SemanticViewDDL(semantic_ddl)
            if not view.parsed:
                return semantic_ddl, errors
            seen: set = set()
            changed = False
            for match, _err in targets:
                alias, name, tables = match.group(1), match.group(2), match.group(3)
                item = view.find("METRICS", name, alias)
                if item is None:
                    continue
                tables_txt = ", ".join(t.strip().strip("'\"") for t in tables.split(",") if t.strip())
                reason = (
                    f"Not supported by Snowflake semantic views: aggregates columns of {tables_txt}, "
                    f"which {alias} cannot reach through many-to-one relationships (for example across "
                    f"a many-to-many/bridge relationship). Snowflake 010219."
                )
                for o in isolate_item(view, item, reason, None, seen):
                    changed = True
                    if ledger is not None:
                        label = o.name if o.entity_kind in ("metric", "relationship", "table") or not o.alias else f"{o.alias}.{o.name}"
                        ledger.record(
                            o.entity_kind, label, DropStage.DDL_EMISSION,
                            (f"placeholder: {o.reason}" if o.entity_kind == "metric" else o.reason)[:500],
                            dataset=o.alias,
                            detail="Emitted as CAST(NULL AS DOUBLE); the reason is in the metric's COMMENT.",
                            by_design=True,
                        )
                    logger.warning("Isolated %s '%s': %s", o.entity_kind, o.name, o.reason)
            if not changed:
                return semantic_ddl, errors
            semantic_ddl = view.render()
            errors = validate_semantic_ddl(semantic_ddl)
        return semantic_ddl, errors

    def _validate_pre_emit_integrity(

        self,

        declared_pk: dict[str, list[str]],

        rel_lines: list[str],

        relationships: Any,

        dataset_aliases: dict[str, str],

        ds_by_name: dict[str, Any],

    ) -> None:

        """Fails the dry run/emission if:

        1. A PRIMARY KEY is declared on a fact table, or

        2. Any relationship's columns differ from the model relationship's bound columns.



        Both from the model only; whether a key is unique in the data is a

        warning (schema_manager.warn_if_key_not_unique), never a failure.

        """

        # Fact detection from the model: a fact is on the many side of the

        # relationships and never on the one side.

        many_side = {rel.from_dataset for rel in relationships if getattr(rel, "from_dataset", None)}

        one_side = {rel.to_dataset for rel in relationships if getattr(rel, "to_dataset", None)}

        # One-to-one: BOTH tables are on the one side, so both legitimately carry
        # the key (Snowflake infers 1:1 from the keys on each side).
        for rel in relationships:
            card = str(getattr(getattr(rel, "cardinality", None), "value", getattr(rel, "cardinality", "")) or "").lower()
            if card in ("one-to-one", "one_to_one", "1:1") and getattr(rel, "from_dataset", None):
                one_side.add(rel.from_dataset)

        fact_datasets = {ds for ds in many_side if ds not in one_side}

        fact_aliases = {dataset_aliases.get(ds, ds).upper() for ds in fact_datasets}



        for alias, cols in declared_pk.items():

            if alias.upper() in fact_aliases and cols:

                raise ValueError(

                    f"Pre-emit check failed: Fact table '{alias}' declared PRIMARY KEY {cols}, "

                    f"but fact tables must have no primary key."

                )





        # 2. Validate relationships match model's bound columns

        active_rels = [r for r in relationships if getattr(r, "is_active", True)]

        for rel in active_rels:

            from_ds = getattr(rel, "from_dataset", "")

            to_ds = getattr(rel, "to_dataset", "")

            from_alias = dataset_aliases.get(from_ds, from_ds)

            to_alias = dataset_aliases.get(to_ds, to_ds)

            from_cols = [

                self.schema_manager._resolve_physical_column_name(ds_by_name.get(from_ds), c)

                if ds_by_name.get(from_ds) else self.identifier_sanitizer.sanitize_column(c)

                for c in rel.from_columns

            ]

            to_cols = [

                self.schema_manager._resolve_physical_column_name(ds_by_name.get(to_ds), c)

                if ds_by_name.get(to_ds) else self.identifier_sanitizer.sanitize_column(c)

                for c in (rel.to_columns or [])

            ]



            matched_line = None

            for rl in rel_lines:

                if f"AS {from_alias} " in rl and (f"REFERENCES {to_alias} " in rl or f"REFERENCES {to_alias}(" in rl or f"REFERENCES {to_alias}__BY_" in rl):

                    matched_line = rl

                    break



            if matched_line:

                for fc in from_cols:

                    if f'"{fc}"' not in matched_line and fc not in matched_line:

                        raise ValueError(

                            f"Pre-emit check failed: Relationship from '{from_ds}' to '{to_ds}' emitted columns "

                            f"differ from model bound from_column '{fc}'. Emitted: {matched_line.strip()}"

                        )

                for tc in to_cols:

                    if f'"{tc}"' not in matched_line and tc not in matched_line:

                        raise ValueError(

                            f"Pre-emit check failed: Relationship from '{from_ds}' to '{to_ds}' emitted columns "

                            f"differ from model bound to_column '{tc}'. Emitted: {matched_line.strip()}"

                        )



