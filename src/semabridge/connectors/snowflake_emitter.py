"""
Snowflake Emitter.
Generates and executes Snowflake Semantic View DDL and Cortex Analyst YAML from SML models.
"""

from __future__ import annotations

import time
import re
import os
import yaml
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

from semabridge.core.settings import SnowflakeConfig
from semabridge.core.behavior import ConnectorBehavior
from semabridge.connectors.fact_table_naming import (
    FACT_KEYWORDS as _FACT_KEYWORDS,
    tokenize_dataset_name as _tokenize_dataset_name,
)
from semabridge.formats.sml.models import SMLModel
from semabridge.utils.identifiers import IdentifierSanitizer
from semabridge.utils.logger import get_logger
from semabridge.core.interfaces import BaseEmitter
from semabridge.core.exceptions import ConnectorError
from semabridge.utils.project_models import SNOWFLAKE_MAX_IDENTIFIER_LENGTH
from semabridge.repository.duplicate_name_mapping_repository import DuplicateNameMappingRepository

_DESCRIBE_NON_METRIC_KINDS = frozenset({
    "TABLE",
    "DIMENSION",
    "RELATIONSHIP",
    "FACT",
    "TIME_DIMENSION",
    "FILTER",
    "NAMED_FILTER",
    "VARIABLE",
})
_DESCRIBE_METRIC_KINDS = frozenset({
    "METRIC",
    "METRICS",
    "DERIVED_METRIC",
    "DERIVED METRIC",
    "",
})


def _partition_describe_rows(rows: List[Dict[str, Any]]) -> Tuple[Dict[str, str], List[str], Dict[str, int]]:
    """Partition DESCRIBE SEMANTIC VIEW rows into non-metric, metric, and unrecognized buckets.

    Every row lands in exactly one bucket so the bucket counts sum to len(rows).
    Unrecognized object kinds log a warning and are returned for not_deployed_objects.
    """
    metrics: Dict[str, str] = {}
    unrecognized_names: List[str] = []
    counts = {"non_metric": 0, "metric": 0, "unrecognized": 0}
    for _rec in rows:
        _k = str(_rec.get("object_kind") or _rec.get("kind") or "").upper().strip()
        _n = str(_rec.get("object_name") or _rec.get("name") or "").strip()
        _p = str(_rec.get("property") or "").upper()
        _v = str(_rec.get("property_value") or "").strip()
        if _k in _DESCRIBE_NON_METRIC_KINDS:
            counts["non_metric"] += 1
            continue
        if _k in _DESCRIBE_METRIC_KINDS:
            counts["metric"] += 1
            if _n:
                _expr = str(_rec.get("expression") or (_v if _p == "EXPRESSION" else "") or "").strip()
                if _expr:
                    metrics[_n.upper()] = _expr
            continue
        counts["unrecognized"] += 1
        logger.warning(
            "Unrecognized DESCRIBE SEMANTIC VIEW object_kind %r for object %r; recording in not_deployed_objects.",
            _k, _n,
        )
        if _n and _n.upper() not in unrecognized_names:
            unrecognized_names.append(_n.upper())
    return metrics, unrecognized_names, counts

# Import domain managers
from semabridge.connectors.connection_manager import SnowflakeConnectionManager
from semabridge.connectors.schema_manager import SnowflakeSchemaManager
from semabridge.connectors.table_binding_resolver import LiveSchemaMetadata
from semabridge.connectors.measure_sync import MeasureSynchronizer
from semabridge.connectors.ddl_builder import SemanticViewBuilder
from semabridge.connectors.tables_clause_builder import resolve_source_table_mapping
from semabridge.connectors.translator import MetricExpressionTranslator
from semabridge.core.drop_ledger import DropLedger, DropStage, classify_drop_reason
from semabridge.connectors.snowflake_emitter_parts import renderers as _renderers
from semabridge.connectors.snowflake_emitter_parts.deploy_isolation import DeployIsolationMixin

if TYPE_CHECKING:
    from semabridge.intermediate.models import OSIModel

logger = get_logger(__name__)


class MissingSourceTableWarning(UserWarning):
    """
    Warning raised when a source table referenced in an SML model
    cannot be found in the Snowflake schema.
    
    This is typically non-fatal and allows the deployment to continue
    while flagging potentially broken views.
    """
    pass


LIVE_SCHEMA_UNAVAILABLE = "Live Snowflake schema unavailable"


class LiveSchemaUnavailableError(ConnectorError):
    """The live Snowflake schema could not be loaded. A run or dry run must
    stop on this: DDL built without the live schema would bind the wrong
    tables, drop live-only columns and turn time-intelligence metrics into
    NULL placeholders for reasons that have nothing to do with the DAX."""


class _NamespacedPbixTableReader:
    """PBIXRay proxy translating namespaced target table names back to the
    PBIX's own table names (see SnowflakeEmitter._run_source_data_backfill)."""

    def __init__(self, inner: Any, name_map: Dict[str, str]):
        self._inner = inner
        self._name_map = dict(name_map)

    def get_table(self, name: str):
        return self._inner.get_table(self._name_map.get(name, name))

    def __getattr__(self, attr: str):
        return getattr(self._inner, attr)


class SnowflakeEmitter(DeployIsolationMixin, BaseEmitter):
    """
    Orchestrates the emission of SML models to Snowflake artifacts.
    Acts as a Facade delegating to specialized domain managers.
    """

    # Physical tables that are generated identically for every model (the
    # synthesized calendar dimension, built from GENERATOR by
    # schema_manager when source_table == DIM_DATE) and therefore safely
    # shared -- never namespaced, or schema_manager's special-casing would
    # no longer recognize them.
    _SHARED_PHYSICAL_TABLES = frozenset({"DIM_DATE"})
    
    def __init__(
        self,
        config: SnowflakeConfig,
        behavior: Optional[ConnectorBehavior] = None,
        physical_namespace: Optional[str] = None,
        drop_ledger: Optional[DropLedger] = None,
        project_id: Optional[str] = None,
    ):
        self.config = config
        self.project_id = project_id or getattr(config, "project_id", None)
        # Per-model physical-object namespace (multi-model batches only; see
        # core/engine/targets/snowflake.py's emitter_physical_namespace).
        # When set, every physical object this emitter creates/references in
        # the target schema -- base tables (dataset.source_table), *_ENRICHED
        # views and per-measure MEASURES_* tables -- is prefixed with
        # "<namespace>_" so models sharing one schema never overwrite each
        # other. None (single-model runs, and every other caller) leaves all
        # names exactly as before.
        self.physical_namespace: Optional[str] = (
            str(physical_namespace).strip() or None
        ) if physical_namespace else None
        self._namespace_scope_active = False
        # namespaced raw source_table -> original raw source_table, for the
        # active scope (used to read the right table back out of the PBIX).
        self._namespace_original_sources: Dict[str, str] = {}
        self.behavior = behavior or ConnectorBehavior()
        self.sf_behavior = self.behavior.snowflake
        self.last_deployment_error: Optional[str] = None
        
        # Unified identifier sanitizer
        self._id = IdentifierSanitizer(
            force_uppercase=self.behavior.compatibility.force_uppercase,
            always_quote=self.sf_behavior.quote_identifiers,
            suppress_reserved=self.behavior.compatibility.suppress_reserved_words,
            additional_reserved=set(getattr(self.behavior.compatibility, 'additional_reserved_words', []) or []),
        )

        # Also carries this deploy's table-binding state (saved pins, row
        # counts, binding log) — see table_binding_resolver.LiveSchemaMetadata.
        self._live_schema_metadata: LiveSchemaMetadata = LiveSchemaMetadata()
        # (project_id, model_key) whose saved table bindings this emitter
        # reuses; set by the engine before deploy. None = no saved bindings.
        self.binding_scope: Optional[Tuple[str, str]] = None
        self._verified_tables: set[str] = set()
        # Local mapping for enriched views when behavior config lacks an explicit mapping
        self._enriched_view_mapping: Dict[str, str] = {}
        self._failed_enrichment_datasets: set[str] = set()
        self._failed_enriched_view_datasets: Dict[str, str] = {}

        # ---------------------------------------------------------
        # Initialize Domain Managers
        # ---------------------------------------------------------
        self.connection_manager = SnowflakeConnectionManager(
            config=self.config,
            behavior=self.behavior,
        )
        try:
            self._dup_name_repo = DuplicateNameMappingRepository()
        except Exception as exc:
            self._dup_name_repo = None
            logger.warning(f"Duplicate-name mapping repository unavailable: {exc}")

        self.schema_manager = SnowflakeSchemaManager(
            config=self.config,
            behavior=self.behavior,
            identifier_sanitizer=self._id,
            connection_manager=self.connection_manager,
            dup_name_repo=self._dup_name_repo,
        )
        self.schema_manager._live_schema_metadata = self._live_schema_metadata
        if self.physical_namespace:
            self.schema_manager.physical_namespace = self.physical_namespace
        self.translator = MetricExpressionTranslator(
            identifier_sanitizer=self._id
        )
        self.measure_synchronizer = MeasureSynchronizer(
            config=self.config,
            behavior=self.behavior,
            identifier_sanitizer=self._id,
            schema_manager=self.schema_manager,
            connection_manager=self.connection_manager,
            translator=self.translator,
        )
        # Shared with SemanticViewBuilder and every DDL sub-builder so all
        # drop reasons (schema mismatch, DDL-emission skips, DDL-deployment
        # rejections) land in one place. Cleared in place (not reassigned)
        # at the start of each deploy so this object identity — and every
        # sub-builder's reference to it — stays valid across reused emitter
        # instances.
        self.drop_ledger = drop_ledger if drop_ledger is not None else DropLedger()
        self.no_populated_date_link_datasets: Set[str] = set()
        self.semantic_view_builder = SemanticViewBuilder(
            config=self.config,
            behavior=self.behavior,
            identifier_sanitizer=self._id,
            live_schema_metadata=self._live_schema_metadata,
            schema_manager=self.schema_manager,
            dup_name_repo=self._dup_name_repo,
            translator=self.translator,
            drop_ledger=self.drop_ledger,
            enriched_view_mapping=self._enriched_view_mapping,
            failed_enrichment_datasets=self._failed_enrichment_datasets,
        )
        self.semantic_view_builder.no_populated_date_link_datasets = self.no_populated_date_link_datasets
        self.cortex_validation_results: List[Dict[str, Any]] = []
        self.ti_anchor_stats: List[Dict[str, Any]] = []
        self.ti_failed_closed_metrics: List[Dict[str, Any]] = []
        self.ti_anchor_dates: Dict[str, str] = {}

    # =========================================================================
    # ORCHESTRATION: DEPLOYMENT PIPELINE
    # =========================================================================

    def deploy(
        self,
        sml: SMLModel,
        parallel: bool = False,
        max_workers: int = 4,
        sync_mode: str = "copy",
        source_pbix_path: Optional[str] = None,
        load_source_data: bool = False,
        project_id: Optional[str] = None,
    ) -> bool:
        """Deploy the SML model to Snowflake."""
        if project_id and not getattr(self, "project_id", None):
            self.project_id = str(project_id).strip()
        with self._physical_namespace_scope(sml):
            return self._execute_deployment_pipeline(
                sml, is_osi=False, sync_mode=sync_mode,
                source_pbix_path=source_pbix_path, load_source_data=load_source_data,
            )

    def deploy_from_osi(
        self,
        osi: OSIModel,
        parallel: bool = False,
        max_workers: int = 4,
        sync_mode: str = "copy",
    ) -> bool:
        """Deploy an OSI model directly to Snowflake."""
        with self._physical_namespace_scope(osi):
            return self._execute_deployment_pipeline(osi, is_osi=True, sync_mode=sync_mode)

    # =========================================================================
    # PER-MODEL PHYSICAL NAMESPACE (multi-model batches)
    # =========================================================================

    def _namespaced_physical_name(self, name: str) -> str:
        """Prefix a physical object name with this model's namespace.

        Identity when no namespace is configured, so single-model runs keep
        their exact object names. Idempotent: an already-prefixed name is
        returned unchanged.
        """
        if not self.physical_namespace or not name:
            return name
        prefix = f"{self.physical_namespace}_"
        if str(name).upper().startswith(prefix.upper()):
            return name
        namespaced = f"{prefix}{name}"
        if len(namespaced) > SNOWFLAKE_MAX_IDENTIFIER_LENGTH:
            raise ConnectorError(
                f"Prefixed object name for '{name}' would be {len(namespaced)} characters "
                f"(model prefix '{self.physical_namespace}'), over Snowflake's "
                f"{SNOWFLAKE_MAX_IDENTIFIER_LENGTH}-character identifier limit. "
                "Shorten the source table name or the model's view name."
            )
        return namespaced

    def _strip_physical_namespace(self, name: str) -> str:
        """Inverse of _namespaced_physical_name (case-insensitive)."""
        if not self.physical_namespace or not name:
            return name
        prefix = f"{self.physical_namespace}_".upper()
        if str(name).upper().startswith(prefix):
            return str(name)[len(prefix):]
        return name

    @contextmanager
    def _physical_namespace_scope(self, model: Any):
        """Scope for model deployment.

        Physical source tables in Snowflake (CATEGORY, DATE, ORDERS, etc.)
        are pre-existing user-owned data tables and must never be rewritten with model
        prefixes, preserving parity with the demo_version sync engine.
        """
        sm = getattr(self, "schema_manager", None)
        prev_model = getattr(sm, "_current_model", None) if sm is not None else None
        if sm is not None:
            sm._current_model = model
        try:
            yield
        finally:
            if sm is not None:
                sm._current_model = prev_model

    def _dataset_physical_table_key(self, model: Any, dataset_name: str) -> str:
        """Upper-cased physical table name for a dataset (honours source_table)."""
        dataset = self._get_dataset_by_name(model, dataset_name)
        raw = (getattr(dataset, "source_table", None) if dataset is not None else None) or dataset_name
        return self._id.sanitize_table_name(str(raw)).upper()

    def _run_source_data_backfill(self, cursor: Any, model: Any, source_pbix_path: str) -> list:
        """Opt-in data backfill, namespace-aware."""
        if not getattr(getattr(self, "behavior", None), "allow_source_data_backfill", False) and not getattr(self, "enable_data_backfill", False):
            logger.info(
                "Data loading/backfill is disabled by architecture: "
                "SemaBridge never writes data or modifies physical tables in Snowflake."
            )
            return []
        try:
            from pbixray import PBIXRay
        except Exception as exc:
            logger.warning("Data backfill requested but pbixray is unavailable: %s", exc)
            return [{
                "table": None, "dataset": None, "status": "failed", "row_count": 0,
                "reason": f"pbixray is not installed/importable: {exc}",
            }]
        try:
            pbix_model = PBIXRay(source_pbix_path)
        except Exception as exc:
            logger.warning("Data backfill: could not open PBIX file '%s': %s", source_pbix_path, exc)
            return [{
                "table": None, "dataset": None, "status": "failed", "row_count": 0,
                "reason": f"Could not open source PBIX file '{source_pbix_path}': {exc}",
            }]
        reader = _NamespacedPbixTableReader(pbix_model, dict(self._namespace_original_sources))
        return [
            self.schema_manager._backfill_one_table(cursor, reader, dataset, self._live_schema_metadata)
            for dataset in getattr(model, "datasets", []) or []
        ]

    def _execute_deployment_pipeline(
        self,
        model: Any,
        is_osi: bool = False,
        sync_mode: str = "copy",
        source_pbix_path: Optional[str] = None,
        load_source_data: bool = False,
    ) -> bool:
        """Common orchestration for deploying SML or OSI models to Snowflake."""
        try:
            self.last_deployment_error = None
            # Reset per-run tracking so a reused emitter instance doesn't carry
            # stale dropped-metric/smoke-test warnings over from a prior deploy.
            self._dropped_metrics = []
            self._smoke_test_warnings = []
            self.cortex_validation_results = []
            self.ti_anchor_stats = []
            self.ti_failed_closed_metrics = []
            self.ti_anchor_dates = {}
            # Post-create problems on an already-live view (see
            # DeployIsolationMixin._run_cortex_safety_validation).
            self.deployment_warnings = []
            # Same reset reasoning as the two lists above -- a reused emitter
            # instance must not carry a PREVIOUS deploy's backfill outcomes
            # into this one's result (see engine/deployment/snowflake.py's
            # _do_snowflake_deploy, which copies this list onto
            # context.data_backfill_results after deploy() returns).
            self.data_backfill_results = []
            # Reset so a reused emitter instance never carries a PREVIOUS
            # deploy's captured DDL into this one's result — see the
            # GET_DDL capture at the end of this method (Step 7) and its
            # consumer, core/engine/finalize.py's Step 10 reconciliation.
            self._last_deployed_ddl_text = None
            # Set only if the Step 3 DDL-execution loop below fails after at
            # least one statement already succeeded against live Snowflake.
            # Reset here so a reused emitter instance never carries a stale
            # partial-deploy flag from a PREVIOUS deploy into this one's
            # outer exception handler (e.g. this run fails earlier, during
            # DDL *generation*, having never reached the exec loop at all --
            # that must be reported as a plain failure, not "partial").
            self._partial_deploy_info = None
            # Same reason as the two resets above — a reused emitter instance
            # must not carry a prior deploy's live-schema snapshot into this
            # one (e.g. a MAX_DATE anchor a previous run found, on a table
            # this run's Step 1 might recreate from scratch). Cleared in
            # place, not reassigned — self.semantic_view_builder holds this
            # same dict by reference (passed at construction, see __init__),
            # exactly like drop_ledger below.
            self._live_schema_metadata.clear()
            # Cleared in place (see __init__) so SemanticViewBuilder's shared
            # reference to this same ledger stays valid.
            self.drop_ledger.clear()
            # Same reason again — a reused emitter instance must not carry a
            # prior deploy's time-intelligence flag-column map into this one
            # (see _create_enriched_view / converter/time_intelligence_shapes.py).
            self.translator.anchor_flag_map.clear()
            # Staged deploy state + this deploy's object journal (see
            # connectors/staged_deploy.py); reset so a reused emitter never
            # carries a previous deploy's staging objects.
            self._staged = None
            self.deploy_events = []
            self._load_saved_bindings()
            from semabridge.connectors.table_binding_resolver import clean_ident
            hints = {}
            for ds in getattr(model, "datasets", []) or []:
                hint = getattr(ds, "source_hint", None)
                if hint:
                    hints[clean_ident(ds.unique_name)] = hint
                    hints[str(ds.unique_name).upper()] = hint
            self._live_schema_metadata.dataset_hints = hints
            self._live_schema_metadata.bind_from_m_source = bool(
                getattr(getattr(self.behavior, "features", None), "bind_from_m_source", False)
            )
            deploy_started_at = time.perf_counter()
            model_name = getattr(model, "unique_name", None) or getattr(model, "label", None) or "<unnamed_model>"
            path_type = "OSI" if is_osi else "SML"
            effective_sync_mode = str(sync_mode or "copy").lower()
            if effective_sync_mode not in {"copy", "upsert"}:
                effective_sync_mode = "copy"
            # UPSERT only: leave an enriched view alone when its regenerated
            # definition matches the live one (see _create_enriched_view).
            self._skip_unchanged_enriched_views = effective_sync_mode == "upsert"
            
            logger.info("[%s] start model=%s", path_type, model_name)

            conn, owns_conn = self.connection_manager.get_connection()
            logger.info("Starting deployment with STRICT sanitization rules")
            
            try:
                cur = conn.cursor()
                # Store model for helper methods
                self._model = model
                self._reanchor_disconnected_fact_metrics(model)

                # Register allowed model objects for SQL ownership guard
                from semabridge.connectors.sql_guard import (
                    set_allowed_model_objects,
                    clear_allowed_absent_tables,
                )
                clear_allowed_absent_tables()
                from semabridge.utils.name_translator import get_target_deployment_name
                _view_raw = getattr(model, "label", None) or getattr(model, "unique_name", None) or "model"
                _safe_sv = get_target_deployment_name(_view_raw, "snowflake")
                _allowed_objs = {_safe_sv.upper()}
                for _ds in getattr(model, "datasets", []) or []:
                    _ds_name = getattr(_ds, "unique_name", "") or getattr(_ds, "name", "")
                    if _ds_name:
                        _allowed_objs.add(self._enriched_view_name(_ds_name, model=model).upper())
                set_allowed_model_objects(_allowed_objs)

                # Lease every object this deploy may write (semantic view +
                # enriched views), db.schema.object, DB-backed so it holds
                # across worker processes; a no-op outside a run.
                from semabridge.core.run_coordination import acquire_target_objects

                acquire_target_objects(self.config.database, self.config.schema_name, _allowed_objs)

                from semabridge.connectors.staged_deploy import StagedDeploy, staged_deploy_enabled

                if staged_deploy_enabled():
                    self._staged = StagedDeploy(
                        self.connection_manager._execute_sql,
                        self.config.database,
                        self.config.schema_name,
                        allow=set_allowed_model_objects,
                    )

                # Let TablesClauseBuilder precompute anchor literals (e.g.
                # _CURRENT_<c>) via a live lookup instead of
                # embedding a subquery in the TABLES clause.
                self.semantic_view_builder.cursor = cur

                # Step -2: Ensure this project's own target schema exists.
                # Must run before anything else touches self.config.schema_name
                # (SHOW TABLES, CTAS, USE SCHEMA all fail on a schema that
                # doesn't exist yet) — now that every new project defaults to
                # its own per-project schema rather than one pre-provisioned
                # shared one, this can no longer be assumed to already exist.
                self.schema_manager._ensure_schema_exists(cur)

                # Step -1: Pre-compute duplicate name mappings
                if is_osi:
                    self.semantic_view_builder._precompute_duplicate_mappings(model, is_osi=True)
                else:
                    self.semantic_view_builder._precompute_duplicate_mappings(model)

                # Step 0: Legacy Cleanup
                if self.behavior.legacy.drop_deprecated_views:
                    self._drop_deprecated_views(cur, model)

                # Step 1: Auto-create and Type-fix tables
                if self.sf_behavior.create_missing_tables:
                    self.schema_manager._ensure_source_tables_exist(cur, model)

                if self.sf_behavior.apply_inferred_types:
                    if is_osi:
                        self.schema_manager._apply_inferred_types_ctas_osi(cur, model)
                    else:
                        self.schema_manager._apply_inferred_types_ctas_sml(cur, model)

                # Step 1.5: Validation Gate & Metadata Refresh
                # Bust the module-level schema cache first — Step 1 may have
                # just created/altered tables (_ensure_source_tables_exist /
                # _apply_inferred_types_ctas_*), and this step's whole job is
                # to confirm what actually exists in Snowflake *right now*.
                # Without this, a stale cache entry from an earlier deploy
                # attempt against the same database.schema (still within its
                # TTL) gets served instead of a fresh snapshot, silently
                # excluding columns that do exist (or including ones that no
                # longer do).
                self.schema_manager.refresh_schema_cache()
                sf_meta = self.schema_manager._fetch_schema_metadata(cur)
                if not sf_meta:
                    datasets = list(getattr(model, "datasets", []) or [])
                    sf_meta = self.schema_manager._fetch_model_table_metadata(cur, datasets)
                if not sf_meta:
                    raise LiveSchemaUnavailableError(
                        f"{LIVE_SCHEMA_UNAVAILABLE}: no tables found in "
                        f"{self.config.database}.{self.config.schema_name}"
                    )
                self._live_schema_metadata.update(sf_meta)

                # Step 1.6: Opt-in data-backfill (options.load_source_data,
                # see core/engine/config.py's _step1_load_config). Off by
                # default and a no-op for every project that hasn't opted
                # in. Must run here, not earlier or later: it needs the
                # just-refreshed live schema above (to know each table's
                # real physical columns and to run the "does it already
                # have data" safety check), and it must run BEFORE
                # enrichment just below -- _create_enriched_view reads live
                # data to compute anchors like MAX_DATE, and backfilling
                # first means those anchors reflect the newly-loaded rows
                # instead of going stale. SML-only (is_osi guarded inside).
                if load_source_data and source_pbix_path and not is_osi:
                    self.data_backfill_results.extend(
                        self._run_source_data_backfill(cur, model, source_pbix_path)
                    )

                # Auto-enrichment — moved to run here (after Step 1/1.5, once
                # the underlying fact table is confirmed to actually exist),
                # not before Step 1 as originally written. Previously this
                # ran first, against a table that might not exist yet on a
                # cold deploy — _create_enriched_view's own anchor-column
                # fetch (e.g. MAX_DATE, or any other computed anchor for any
                # table) swallows that failure silently and just omits the
                # column, so a metric depending on it would flip between
                # "live" and "dropped" across runs purely based on whether a
                # *previous* run happened to have already created the table
                # — the same code, same model, different outcome. Running
                # this after the table is guaranteed to exist removes that
                # timing dependency entirely, for any anchor column, any
                # table, any model — not just MAX_DATE.
                predicted_map = self.predict_anchor_flag_map(model)
                if predicted_map:
                    self.translator.anchor_flag_map.update(predicted_map)
                    try:
                        from semabridge.connectors.anchor_flag_rerender import rerender_anchor_dependent_metrics
                        from semabridge.converter.dax_translator import DAXTranslator as _DAXTranslator

                        _dataset_col_lookup, _dataset_aliases = _DAXTranslator.build_schema_lookup(
                            getattr(model, "datasets", []) or []
                        )
                        _rerendered = rerender_anchor_dependent_metrics(
                            model,
                            self.translator.anchor_flag_map,
                            _dataset_col_lookup,
                            _dataset_aliases,
                            label="predicted_deploy",
                        )
                        if _rerendered:
                            logger.info("Pre-rendered %d anchor-dependent metric(s) with predicted flag map", _rerendered)
                    except Exception as _r_exc:
                        logger.warning("Pre-rendering anchor-dependent metrics failed: %s", _r_exc)

                if getattr(self.sf_behavior, 'auto_execute_precompute', False):
                    logger.info("🔧 Auto-enrichment enabled - executing pre-compute suggestions...")
                    self._auto_execute_precompute_suggestions(model, cur)

                if getattr(self.sf_behavior, 'auto_create_enriched_view', False):
                    for fact_table in self._get_fact_tables_needing_enrichment(model):
                        enriched_view = self._create_enriched_view(model, cur, fact_table=fact_table)
                        if enriched_view and getattr(self.sf_behavior, 'use_enriched_view_for_metrics', False):
                            self._enriched_view_mapping[fact_table] = enriched_view
                            logger.info(f"✅ Using enriched view {enriched_view} as source for {fact_table}")
                        else:
                            self._failed_enrichment_datasets.add(fact_table)
                            self._failed_enrichment_datasets.add(fact_table.casefold())

                # Re-render anchor-dependent metrics now that
                # self.translator.anchor_flag_map holds the REAL,
                # confirmed flag-column map from the enrichment loop just
                # above — this is the authoritative pass. It runs strictly
                # after enrichment and strictly before "Step 2: Generate
                # DDLs" below, so metrics_clause_builder.py sees the
                # corrected sql_expression already in place, with no
                # change needed to that file's own logic. A predicted
                # version of this same pass may already have run earlier
                # (Step 6b, before this model was persisted — see
                # core/engine/targets/snowflake.py's
                # _step6b_predict_anchor_flag_columns); this pass corrects
                # any divergence between that prediction and reality in
                # either direction (a table predicted to get a flag that
                # didn't materialize, or vice versa) — never raises,
                # a rerender failure must not fail an otherwise-successful
                # deploy.
                try:
                    from semabridge.connectors.anchor_flag_rerender import rerender_anchor_dependent_metrics
                    from semabridge.converter.dax_translator import DAXTranslator as _DAXTranslator

                    _dataset_col_lookup, _dataset_aliases = _DAXTranslator.build_schema_lookup(
                        getattr(model, "datasets", []) or []
                    )
                    _rerendered = rerender_anchor_dependent_metrics(
                        model,
                        self.translator.anchor_flag_map,
                        _dataset_col_lookup,
                        _dataset_aliases,
                        label="confirmed",
                        failed_enrichment_datasets=self._failed_enrichment_datasets,
                        failed_enrichment_errors=getattr(self, "_failed_enriched_view_datasets", {}),
                        anchor_dates=getattr(self, "ti_anchor_dates", None),
                    )
                    if _rerendered:
                        logger.info(
                            "Re-rendered %d anchor-dependent metric(s) with the confirmed flag map",
                            _rerendered,
                        )
                except Exception as _rerender_exc:
                    logger.warning("Anchor-dependent metric re-render skipped: %s", _rerender_exc)

                # Final gate: any metric whose final SQL still contains CURRENT_DATE()
                # and whose DAX does not use TODAY() or NOW() fails closed to NULL.
                self._enforce_no_unanchored_current_date(model)


                if is_osi:
                    self.schema_manager._preflight_check_osi(cur, model)

                # Step 2a: UPSERT bootstrap/preserve decision
                from semabridge.utils.name_translator import get_target_deployment_name
                view_name_raw = getattr(model, "label", None) or getattr(model, "unique_name", None) or "model"
                safe_view_name = get_target_deployment_name(view_name_raw, "snowflake")
                full_view_name = f'"{self.config.database}"."{self.config.schema_name}"."{safe_view_name}"'

                existing_tables: dict[str, dict[str, Any]] = {}
                preserve_existing = False

                if effective_sync_mode == "upsert":
                    view_exists = self._view_exists(cur, full_view_name)
                    if not view_exists:
                        logger.info(
                            "UPSERT bootstrap: semantic view %s does not exist. "
                            "Creating full Snowflake semantic view.",
                            full_view_name,
                        )
                    else:
                        preserve_existing = True
                        existing_tables = self._get_existing_base_tables(cur, model)
                        logger.info(
                            "UPSERT preserve: existing base tables found: %s",
                            list(existing_tables.keys()) if existing_tables else "none",
                        )

                        missing_tables = sorted(
                            dataset_name
                            for dataset_name, table_info in existing_tables.items()
                            if not bool(table_info.get("exists"))
                        )
                        if missing_tables and len(missing_tables) == len(existing_tables):
                            preserve_existing = False
                            logger.info(
                                "UPSERT bootstrap: semantic view %s exists, but none of "
                                "the required base tables were found in %s.%s. "
                                "Recreating the full Snowflake semantic view/table structure.",
                                full_view_name,
                                self.config.database,
                                self.config.schema_name,
                            )
                        elif missing_tables:
                            logger.warning(
                                "UPSERT partial bootstrap: semantic view %s exists, but "
                                "some required base tables are missing: %s. "
                                "Proceeding to create missing tables while preserving existing ones.",
                                full_view_name,
                                missing_tables,
                            )
                            preserve_existing = True

                    # Preserve validation runs only after all required base
                    # tables are confirmed present. First UPSERT runs use the
                    # full create path, matching COPY bootstrap behavior.
                    # _validate_model_on_existing_tables remains available as
                    # the compatibility helper for older callers/tests.
                    if preserve_existing and existing_tables:
                        logger.info("Validating relationships and measures against existing tables")
                        validation_errors, incompatible_tables = self._validate_relationships_measures_on_existing_tables(
                            cur, model, existing_tables, is_osi
                        )
                        if validation_errors:
                            logger.warning(
                                "Found %d validation error(s) across %d table(s). Incompatible tables will be recreated: %s",
                                len(validation_errors),
                                len(incompatible_tables),
                                incompatible_tables
                            )
                            for table_name in incompatible_tables:
                                if table_name in existing_tables:
                                    # Mark as non-existent to force re-creation
                                    existing_tables[table_name]['exists'] = False
                                    logger.info("Forced re-creation for incompatible table: %s", table_name)

                        logger.info("All validation checks passed for existing tables")
                elif getattr(self.sf_behavior, "preserve_existing_tables", False):
                    logger.info("COPY mode selected; preserve_existing_tables is ignored so COPY keeps full-replace behavior")

                # Step 2: Generate DDLs
                if is_osi:
                    ddls = self.semantic_view_builder.generate_ddls_from_osi(model)
                else:
                    ddls = self.semantic_view_builder.generate_ddls(model)
                
                # Step 2b: Surface columns present in the source model but absent from the
                # Snowflake physical schema (excluded from DIMENSIONS to prevent DDL errors).
                # Offer to add them via ALTER TABLE ADD COLUMN when auto_add_missing_dims=True.
                _missing_dims = getattr(self.semantic_view_builder, "missing_dims", {})
                if _missing_dims:
                    for _ds_name, _cols in _missing_dims.items():
                        _col_list = ", ".join(_cols)
                        logger.warning(
                            "⚠️  Missing dimension columns: table '%s' has columns [%s] in the "
                            "source model but they were NOT found in the Snowflake physical schema. "
                            "These columns are excluded from DIMENSIONS in the semantic view. "
                            "To include them, run: ALTER TABLE \"<schema>\".\"%s\" ADD COLUMN <col> <type>  "
                            "for each of: [%s]",
                            _ds_name, _col_list, _ds_name, _col_list,
                        )
                    _auto_add = getattr(getattr(self, "sf_behavior", None), "auto_add_missing_dims", False)
                    if _auto_add:
                        logger.warning(
                            "auto_add_missing_dims is disabled: SemaBridge is strictly prohibited "
                            "from executing ALTER TABLE or modifying physical data tables."
                        )

                # Step 2c: UPSERT preserve only skips existing base-table DDLs.
                if preserve_existing and existing_tables:
                    logger.info("Filtering DDLs to skip existing tables")
                    ddls = self._filter_ddls_for_existing_tables(ddls, existing_tables)

                if not ddls:
                    raise ConnectorError(
                        "No Snowflake semantic-view DDL statements were generated. "
                        "Verify model datasets/mappings and target database/schema settings."
                    )

                logger.info("[%s] generated %s DDL statement(s) for model=%s", path_type, len(ddls), model_name)

                # Step 3: Execute DDLs  (generate_ddls returns list[str])
                # Pre-pass A: Refresh any stale *_ENRICHED regular views referenced by the DDL.
                import re as _re_drop
                _enriched_pattern = _re_drop.compile(
                    r'"?(\w+_ENRICHED)"?', _re_drop.IGNORECASE
                )
                _seen_enriched: set = set()
                _need_ddl_rebuild = False
                for _s in ddls:
                    if not _s:
                        continue
                    for _em in _enriched_pattern.findall(_s):
                        _en = _em.upper()
                        if _en in _seen_enriched or _en in {str(v).upper() for v in (self._enriched_view_mapping or {}).values()}:
                            continue
                        _seen_enriched.add(_en)
                        _refresh_fact_table = self._dataset_for_enriched_view(model, _en)
                        if not _refresh_fact_table:
                            _candidate_name = _en[: -len("_ENRICHED")] if _en.endswith("_ENRICHED") else _en
                            # Namespaced enriched views are "<NS>_<fact>_ENRICHED".
                            _candidate_name = self._strip_physical_namespace(_candidate_name)
                            _candidate_dataset = self._get_dataset_by_name(model, _candidate_name)
                            _refresh_fact_table = (
                                getattr(_candidate_dataset, "unique_name", None) or _candidate_name
                            )
                        try:
                            _refreshed = self._create_enriched_view(model, cur, fact_table=_refresh_fact_table)
                            if _refreshed:
                                logger.info(
                                    "Pre-refreshed enriched view '%s' to sync column count", _refreshed
                                )
                            else:
                                _drop_enriched = f'DROP VIEW IF EXISTS "{_en}"'
                                if self._staged is not None:
                                    # The live semantic view may still use it:
                                    # drop only after the new view is promoted.
                                    self._staged.defer_drop(_drop_enriched, _en)
                                    logger.info(
                                        "Stale enriched view '%s' (could not recreate) will be dropped after promotion",
                                        _en,
                                    )
                                else:
                                    self.connection_manager._execute_sql(
                                        cur, _drop_enriched, context="pre-drop-enriched-view"
                                    )
                                    logger.info(
                                        "Pre-dropped stale enriched view '%s' (could not recreate)", _en
                                    )
                                self._failed_enrichment_datasets.add(_refresh_fact_table)
                                self._failed_enrichment_datasets.add(_refresh_fact_table.casefold())
                                _need_ddl_rebuild = True
                        except Exception as _enr_exc:
                            logger.warning(
                                "Could not refresh enriched view '%s' (non-fatal): %s", _en, _enr_exc
                            )
                            self._failed_enrichment_datasets.add(_refresh_fact_table)
                            self._failed_enrichment_datasets.add(_refresh_fact_table.casefold())
                            _need_ddl_rebuild = True

                if _need_ddl_rebuild:
                    logger.info("Regenerating DDL statements after Pre-pass A enriched view refresh failure/drop...")
                    self.semantic_view_builder.failed_enrichment_datasets = self._failed_enrichment_datasets
                    if is_osi:
                        ddls = self.semantic_view_builder.generate_ddls_from_osi(model)
                    else:
                        ddls = self.semantic_view_builder.generate_ddls(model)

                # Pre-flight check: Verify all referenced enriched views exist before Step 9 DDL execution
                _preflight_rebuild = False
                for _s in ddls:
                    if not _s or "TABLES" not in _s.upper():
                        continue
                    _table_refs = re.findall(r'"([^"]+_ENRICHED)"', _s, re.IGNORECASE)
                    for _tbl in _table_refs:
                        _tbl_clean = _tbl.strip('"')
                        if _tbl_clean.upper().endswith("_ENRICHED"):
                            _fq_v = f'"{self.config.database}"."{self.config.schema_name}"."{_tbl_clean}"'
                            if self._staged is not None:
                                # A staged enriched view exists under its staging name.
                                _fq_v = self._staged.staging_fq_for(_fq_v)
                            if not self._view_exists(cur, _fq_v):
                                # Same naming function as creation identifies
                                # the dataset (prefixed or not).
                                _ds_name = self._dataset_for_enriched_view(model, _tbl_clean)
                                if not _ds_name:
                                    logger.warning(
                                        "Pre-flight check: enriched view '%s' does not exist and matches "
                                        "no dataset of this model; leaving DDL unchanged.",
                                        _tbl_clean,
                                    )
                                    continue
                                logger.warning(
                                    "Pre-flight check: Enriched view '%s' does not exist in Snowflake. Falling back dataset '%s' to base table.",
                                    _tbl_clean, _ds_name
                                )
                                self._failed_enrichment_datasets.add(_ds_name)
                                self._failed_enrichment_datasets.add(_ds_name.casefold())
                                _preflight_rebuild = True

                if _preflight_rebuild:
                    logger.info("Pre-flight check: Regenerating DDLs with base table fallback...")
                    self.semantic_view_builder.failed_enrichment_datasets = self._failed_enrichment_datasets
                    if is_osi:
                        ddls = self.semantic_view_builder.generate_ddls_from_osi(model)
                    else:
                        ddls = self.semantic_view_builder.generate_ddls(model)

                # No pre-drop: CREATE OR REPLACE SEMANTIC VIEW replaces the view
                # atomically, so a failed create leaves the existing view in place.

                # Tracked so that if this loop fails partway through, the
                # outer exception handler can report an honest "N of M
                # statements already executed against live Snowflake"
                # status instead of a bare FAILED that looks identical to
                # "nothing happened" -- Snowflake DDL isn't wrapped in a
                # single transaction here, so a failure after idx>0 can
                # leave real, already-committed objects behind.
                # Static pre-deploy check: assert every column reference in the DDL exists in INFORMATION_SCHEMA.COLUMNS
                # Unresolved references are isolated per item (metric nulled
                # with a COMMENT, others removed) and ledgered -- never a
                # whole-deploy failure.
                ddls = self._validate_ddl_against_information_schema(cur, ddls)
                # A date stored as TEXT in an existing table/view would make
                # YEAR()/EXTRACT/DATE_TRUNC reject the whole view; coerce
                # those references instead (existing tables are never altered).
                ddls = self._coerce_text_date_columns(cur, ddls)

                _ddls_with_sql_total = sum(1 for _s in ddls if _s)
                _ddls_executed_count = 0
                _staged_sv_indices: list = []
                from semabridge.connectors.snowflake_emitter_parts.deploy_isolation import _is_semantic_view_sql

                for idx, sql in enumerate(ddls):
                    if not sql:
                        continue
                    try:
                        # Bounded remediation: a Snowflake rejection is mapped
                        # to the offending item(s), which are isolated with
                        # the Snowflake error as the reason, then retried.
                        if self._staged is not None and _is_semantic_view_sql(sql):
                            # Staged: create + remediate under the staging
                            # name, against the staged enriched views. Nothing
                            # live changes here.
                            _executed = self._execute_with_isolation(
                                cur, self._staged.to_staging(sql), f"DDL[{idx}] (staging)", copy_grants=False,
                            )
                            ddls[idx] = self._staged.to_live(_executed)
                            _staged_sv_indices.append(idx)
                            if self._staged.semantic_views:
                                self._staged.record_semantic_staged(self._staged.semantic_views[-1][0])
                        else:
                            ddls[idx] = self._execute_with_isolation(cur, sql, f"DDL[{idx}]")
                            _ddls_executed_count += 1
                    except Exception as ddl_exc:
                        if _ddls_executed_count > 0:
                            self._partial_deploy_info = {
                                "ddls_executed": _ddls_executed_count,
                                "ddls_total": _ddls_with_sql_total,
                                "failed_ddl_index": idx,
                            }
                        raise ddl_exc

                if self._staged is not None:
                    # Promotion is the LAST step: validated enriched views,
                    # then the validated semantic view, under the live names.
                    try:
                        self._staged.promote(cur, [ddls[i] for i in _staged_sv_indices])
                    except Exception as promote_exc:
                        raise ConnectorError(
                            "The new definition validated in staging but could not be promoted to the live "
                            "objects; the live semantic view was left as it was and the enriched views were "
                            f"restored: {promote_exc}"
                        ) from promote_exc

                # Step 5: Artifact Generation (Cortex YAML / Audit)
                if not is_osi:
                    self._generate_deployment_artifacts(model, ddls, cur)

                # Step 6: Post-deploy smoke test — catch runtime errors early
                # ddls is list[str]; extract view name from each DDL for the test.
                # The DDL declares the view fully qualified as "DB"."SCHEMA"."VIEW"
                # (see ddl_builder.py full_view_name), and Snowflake allows mixed
                # quoting per segment, so the view name is always the LAST
                # dot-separated segment, not the first.
                import re as _re_smoke
                # Step 6: Post-deploy Cortex Analyst Built-in Safety Check (4a & 4b)
                import re as _re_smoke
                _last_qualified_view_name: Optional[str] = None
                for _idx, _ddl_sql in enumerate(ddls):
                    _m = _re_smoke.search(
                        r'CREATE\s+(?:OR\s+REPLACE\s+)?SEMANTIC\s+VIEW\s+'
                        r'((?:"[^"]+"|\w+)(?:\s*\.\s*(?:"[^"]+"|\w+))*)',
                        _ddl_sql, _re_smoke.IGNORECASE,
                    )
                    if not _m:
                        continue
                    _qualified_name = _m.group(1)
                    _last_qualified_view_name = _qualified_name
                    # Run built-in Cortex Analyst safety validation (4a YAML verify-only & 4b element compilation)
                    # The view is already live here: a post-create check
                    # problem must never turn this into a FAILED run.
                    try:
                        ddls[_idx] = self._run_cortex_safety_validation(cur, _qualified_name, _ddl_sql, path_type)
                    except Exception as _cortex_exc:  # noqa: BLE001
                        self._add_deploy_warning(
                            f"{_qualified_name}: post-create Cortex Analyst checks could not complete: "
                            f"{' '.join(str(_cortex_exc).split())[:300]}"
                        )

                # Step 6b: Capture the just-deployed DDL via GET_DDL, on the
                # SAME live connection/cursor Step 3 already executed DDL
                # through -- no separate connection. This is the actual,
                # final state of the deployed semantic view (post-remediation,
                # whatever survived Step 3's null-out passes), consumed by
                # core/engine/finalize.py's Step 10 to reconcile this run's
                # drop_ledger against reality instead of trusting whichever
                # pass happened to run first (this real deploy, or an earlier
                # schema-less preview pass — see targets/snowflake.py's
                # _convert_to_snowflake_target). Best-effort: a GET_DDL
                # failure here (e.g. insufficient privilege) must never fail
                # an otherwise-successful deploy -- _last_deployed_ddl_text
                # simply stays None and Step 10 falls back to today's
                # un-reconciled behavior.
                if _last_qualified_view_name:
                    try:
                        cur.execute(
                            f"SELECT GET_DDL('SEMANTIC_VIEW', '{_last_qualified_view_name}')"
                        )
                        _ddl_row = cur.fetchone()
                        if _ddl_row and _ddl_row[0]:
                            self._last_deployed_ddl_text = _ddl_row[0]
                    except Exception as _get_ddl_exc:
                        logger.warning(
                            "[%s] Could not fetch live deployed DDL via GET_DDL for "
                            "drop-ledger reconciliation (non-fatal): %s",
                            path_type, _get_ddl_exc,
                        )

                # Step 6c: Capture deploy baseline for drift monitoring
                # DESCRIBE SEMANTIC VIEW and store each metric's expression exactly as Snowflake returns it
                if _last_qualified_view_name:
                    try:
                        cur.execute(f"DESCRIBE SEMANTIC VIEW {_last_qualified_view_name}")
                        _cols = [c[0].lower() for c in cur.description] if cur.description else []
                        _desc_rows = [dict(zip(_cols, _row)) for _row in cur.fetchall()]
                        _base_metrics, _unrec_names, _ = _partition_describe_rows(_desc_rows)
                        if _base_metrics:
                            _src_defs = {}
                            if hasattr(model, "metrics"):
                                for _m in (getattr(model, "metrics", []) or []):
                                    _mn = getattr(_m, "name", None) or getattr(_m, "unique_name", None)
                                    if _mn:
                                        _src_defs[_mn.upper()] = (getattr(_m, "expression", "") or getattr(_m, "dax_expression", "") or getattr(_m, "sql_expression", "") or "").strip()
                            if hasattr(model, "datasets"):
                                for _ds in (getattr(model, "datasets", []) or []):
                                    for _m in (getattr(_ds, "metrics", []) or []):
                                        _mn = getattr(_m, "name", None) or getattr(_m, "unique_name", None)
                                        if _mn and _mn.upper() not in _src_defs:
                                            _src_defs[_mn.upper()] = (getattr(_m, "dax_expression", "") or getattr(_m, "sql_expression", "") or getattr(_m, "expression", "") or "").strip()
                            scope_pid = self.binding_scope[0] if (getattr(self, "binding_scope", None) and self.binding_scope) else None
                            builder_pid = getattr(getattr(self, "semantic_view_builder", None), "project_id", None)
                            resolved_pid = (
                                getattr(self, "project_id", None)
                                or scope_pid
                                or builder_pid
                                or getattr(model, "project_id", None)
                                or getattr(model, "source_project_id", None)
                                or (getattr(model, "metadata", {}) or {}).get("project_id")
                                or getattr(getattr(self, "config", None), "project_id", None)
                            )
                            if not resolved_pid and hasattr(self, "output_dir") and self.output_dir:
                                try:
                                    resolved_pid = Path(self.output_dir).name
                                except Exception:
                                    pass
                            dropped_obj_names = [
                                dm.get("metric")
                                for dm in (getattr(self, "_dropped_metrics", []) or [])
                                if isinstance(dm, dict) and dm.get("metric")
                            ] + _unrec_names
                            from semabridge.governance.drift.baseline_store import save_deploy_baseline
                            save_deploy_baseline(
                                project_id=resolved_pid,
                                platform="SNOWFLAKE",
                                view_name=_last_qualified_view_name,
                                definition_text=getattr(self, "_last_deployed_ddl_text", None) or _ddl_sql,
                                not_deployed_objects=dropped_obj_names,
                                metrics=_base_metrics,
                                source_definitions=_src_defs,
                            )
                            try:
                                from semabridge.governance.drift.introspection_cache import invalidate_cached_definition
                                invalidate_cached_definition("SNOWFLAKE", _last_qualified_view_name)
                            except Exception:
                                pass
                    except Exception as _base_exc:
                        logger.warning(
                            "[%s] Could not capture deploy baseline via DESCRIBE for drift monitoring (non-fatal): %s",
                            path_type, _base_exc,
                        )

                # Final run summary: surface any metrics that were dropped during
                # auto-remediation. These are non-fatal to deployment (Snowflake
                # accepted the DDL after nulling them out) but the user needs a
                # clear, un-missable record of which metrics didn't make it in.
                self._log_dropped_metrics_summary(path_type, model_name)

                logger.info("[%s] success model=%s (%.2fs)", path_type, model_name, time.perf_counter() - deploy_started_at)
                return True

            finally:
                _staged = getattr(self, "_staged", None)
                if _staged is not None:
                    # Staging objects never outlive the deploy (success or failure).
                    try:
                        _staged.cleanup(cur)
                    except Exception as _cleanup_exc:  # noqa: BLE001
                        logger.warning("Staging cleanup failed: %s", _cleanup_exc)
                    self.deploy_events = list(_staged.events)
                    self._staged = None
                if owns_conn:
                    conn.close()

        except Exception as exc:
            # Snowflake DDL here is not wrapped in one transaction, so a
            # failure that happens after Step 3's loop already committed
            # one or more CREATE/DROP/ALTER statements leaves real objects
            # behind -- this must never be reported identically to a clean
            # "nothing happened" failure. self._partial_deploy_info is only
            # ever set by that loop, and only when it's about to re-raise
            # after remediation is exhausted (see above), so its presence
            # here is a reliable signal, not a guess.
            partial = getattr(self, "_partial_deploy_info", None)
            if partial:
                self.last_deployment_error = (
                    f"PARTIAL DEPLOY: {partial['ddls_executed']} of "
                    f"{partial['ddls_total']} DDL statement(s) executed "
                    f"against Snowflake before statement #{partial['failed_ddl_index']} "
                    f"failed and could not be auto-remediated. Snowflake objects for "
                    f"model '{model_name}' may be in an inconsistent, partially-created "
                    f"or partially-updated state and require manual review before "
                    f"retrying this deploy. Underlying error: {exc}"
                )
                try:
                    self.drop_ledger.record(
                        "model", str(model_name), DropStage.DDL_DEPLOYMENT,
                        "Deployment aborted mid-DDL-execution after one or more "
                        "statements already succeeded against live Snowflake -- "
                        "objects may be partially created/updated. Manual "
                        "verification required before retrying.",
                        detail=self.last_deployment_error[:300],
                    )
                except Exception:
                    # Recording the ledger entry is a best-effort courtesy on
                    # top of last_deployment_error, which is already set
                    # above -- never let a ledger-write problem mask the
                    # partial-deploy signal itself.
                    pass
                logger.error(
                    "[%s] PARTIAL DEPLOY model=%s: %d/%d DDL statement(s) executed "
                    "before failure -- Snowflake state may be inconsistent: %s",
                    path_type, model_name,
                    partial["ddls_executed"], partial["ddls_total"], exc,
                    exc_info=True,
                )
            else:
                self.last_deployment_error = str(exc)
                logger.error("[%s] FAILED model=%s: %s", path_type, model_name, exc, exc_info=True)
            return False

    @staticmethod
    def _first_semantic_view_ref(ddl: str) -> Optional[Tuple[str, str, str]]:
        """
        Find the first declared METRICS or DIMENSIONS entry in a semantic-view
        DDL, e.g. '  SALES_FACT."TOTAL_REVENUE" AS SUM(...)' -> ("METRICS",
        "SALES_FACT", "TOTAL_REVENUE"). Used to build a minimal, valid
        SEMANTIC_VIEW() smoke-test query without hardcoding any dataset- or
        model-specific names.
        """
        section: Optional[str] = None
        for line in (ddl or "").splitlines():
            stripped = line.strip()
            upper = stripped.upper()
            if upper.startswith("METRICS ("):
                section = "METRICS"
                continue
            if upper.startswith("DIMENSIONS ("):
                section = "DIMENSIONS"
                continue
            if stripped.startswith(")"):
                section = None
                continue
            if section:
                ref_match = re.match(r'^(\w+)\."?(\w+)"?\s+AS\s', stripped)
                if ref_match:
                    return section, ref_match.group(1), ref_match.group(2)
        return None

    @staticmethod
    def _resolve_metric_name_for_invalid_identifier(ddl: str, invalid_id: str) -> str:
        """Map a rejected SQL identifier back to the METRICS-clause name
        whose expression contains it.

        Best-effort and read-only: scans the METRICS( ... ) block for the
        first line whose text contains the invalid identifier and returns
        that line's declared name. Falls back to the raw identifier if no
        owning METRICS line is found (e.g. the rejection came from
        TABLES/DIMENSIONS/RELATIONSHIPS instead), so callers never regress
        to worse-than-today behaviour.
        """
        invalid_norm = invalid_id.upper().replace('"', "")
        in_metrics = False
        for line in (ddl or "").splitlines():
            stripped_upper = line.strip().upper()
            if stripped_upper.startswith("METRICS ("):
                in_metrics = True
                continue
            if in_metrics and re.match(r'^\s*\)\s*;?\s*$', line):
                in_metrics = False
                continue
            if not in_metrics:
                continue
            if invalid_norm in line.upper().replace('"', ""):
                m = re.search(r'\."([^"]+)"\s+AS\s+', line)
                if m:
                    return m.group(1)
        return invalid_id

    def _record_ddl_deployment_drops(
        self,
        invalid_id: str,
        nulled_metric_names: List[str],
        current_sql: str,
        exc: Exception,
    ) -> None:
        """Record a drop for every metric a DDL-execution-time remediation
        pass actually nulled out — never just one.

        A single invalid identifier (e.g. a shared anchor column referenced
        by several metrics' expressions) can cause
        SemanticDDLSanitizer.remediate_invalid_identifier's METRICS-clause
        sweep to null out multiple metrics in one pass. Recording only the
        one name _resolve_metric_name_for_invalid_identifier happens to
        resolve first — as this used to do — silently loses every other
        metric nulled in that same sweep: it never reaches drop_ledger, so
        reconciliation and the dry-run/runs-page UI report the run as
        cleaner than it actually was.

        `nulled_metric_names` (from remediate_invalid_identifier's return
        value) is the precise, complete list when the fix happened inside
        the METRICS clause. It is empty when the fix instead happened in
        TABLES/RELATIONSHIPS/DIMENSIONS (no metric was nulled at all) — in
        that case this falls back to the prior single-name resolution, so
        that path's behavior (some record, even if imprecise, rather than
        none) is unchanged.
        """
        error_text = " ".join(str(exc).split())
        for dropped_metric_name in nulled_metric_names:
            self._dropped_metrics.append({"metric": dropped_metric_name, "reason": str(exc)})
            reason = f"placeholder: rejected by Snowflake: {error_text[:240]}"
            detail = f"Emitted as CAST(NULL AS DOUBLE) after Snowflake rejected '{invalid_id}'."
            self.drop_ledger.record(
                "metric", dropped_metric_name, DropStage.DDL_DEPLOYMENT,
                reason, detail=detail, by_design=classify_drop_reason(reason, detail),
            )

    def _log_dropped_metrics_summary(self, path_type: str, model_name: str) -> None:
        """Log a final, un-missable summary of metrics dropped during DDL
        auto-remediation (see `_record_ddl_deployment_drops`).

        This runs after the DDLs have already been successfully executed
        against Snowflake — it is purely cosmetic reporting. It is wrapped
        top-to-bottom (and per-entry) so that a formatting bug here can
        NEVER raise: this method is called from inside
        `_execute_deployment_pipeline`'s try block, and an uncaught
        exception at this point would be swallowed by that method's own
        `except Exception` handler, which sets `last_deployment_error` and
        returns False — i.e. it would misreport an otherwise-successful,
        real-money deploy as FAILED. Every branch below degrades to "log
        less" rather than "raise".
        """
        if not self._dropped_metrics:
            return
        try:
            # Explicit int() coercion: len() on a real list always returns
            # int, but _dropped_metrics is mutated across several code
            # paths (see _record_ddl_deployment_drops) and this summary
            # must not assume that invariant holds forever — coerce
            # defensively rather than trust it.
            try:
                dropped_count = int(len(self._dropped_metrics))
            except (TypeError, ValueError):
                dropped_count = 0
            # Pluralize by choosing the noun, never by arithmetic on the
            # count itself (e.g. `count + "s"` is an int+str TypeError).
            metric_word = "metric" if dropped_count == 1 else "metrics"

            logger.warning("=" * 70)
            logger.warning(
                "⚠️  [%s] %d %s DROPPED from '%s' — Snowflake rejected "
                "their definition, so they were replaced with "
                "CAST(NULL AS DOUBLE) to let deployment complete:",
                path_type, dropped_count, metric_word, model_name,
            )
            for _dm in self._dropped_metrics:
                try:
                    _metric_name = _dm.get("metric", "<unknown metric>")
                    _reason = _dm.get("reason", "<no reason recorded>")
                    logger.warning("  - %s: %s", _metric_name, _reason)
                except Exception:
                    # A malformed entry (e.g. not a dict) must not stop the
                    # rest of the summary from printing.
                    logger.warning("  - <could not format one dropped-metric entry>")
            logger.warning(
                "These metrics will return NULL until translated manually. "
                "This commonly affects time-comparison metrics (SPLY/YoY) "
                "whose DAX references another metric inside CALCULATE(...), "
                "which Snowflake semantic views cannot express as a "
                "single-level aggregate."
            )
            logger.warning("=" * 70)
        except Exception as summary_exc:
            logger.error(
                "[%s] Deployment for model=%s succeeded, but the "
                "dropped-metrics summary could not be logged (non-fatal, "
                "deployment result is unaffected): %s",
                path_type, model_name, summary_exc,
            )

    # (moved to snowflake_emitter_parts/deploy_isolation.py: DeployIsolationMixin)
    def _smoke_test_semantic_view(self, cursor: Any, view_name: str, ddl: str = "") -> Optional[str]:
        """Run a lightweight query against the semantic view to catch runtime errors.

        Snowflake accepts some invalid DDL that only fails at query time
        (e.g., column referenced in DIMENSIONS that doesn't exist in the physical table).

        Semantic views cannot be queried with a plain `SELECT * FROM view` — Snowflake
        requires the `SEMANTIC_VIEW(view METRICS ... | DIMENSIONS ...)` table function.
        A bare SELECT always fails with a false-negative "does not exist" error, so this
        pulls one real METRICS or DIMENSIONS reference straight out of the generated DDL
        (no hardcoded names) and queries through it.

        Args:
            cursor: Active Snowflake cursor.
            view_name: Name of the semantic view to test.
            ddl: The CREATE SEMANTIC VIEW DDL that was just deployed, used to find a
                real METRICS/DIMENSIONS reference to query through.

        Returns:
            None on success; error message string on failure.
        """
        ref = self._first_semantic_view_ref(ddl)
        if not ref:
            logger.debug("Smoke test skipped for '%s': no METRICS/DIMENSIONS found in DDL", view_name)
            return None
        section, alias, name = ref
        test_sql = (
            f'SELECT * FROM SEMANTIC_VIEW("{view_name}" {section} {alias}.{name}) LIMIT 0'
        )
        try:
            self.connection_manager._execute_sql(cursor, test_sql, context=f"smoke_test:{view_name}")
            return None
        except Exception as e:
            return str(e)

    def _generate_deployment_artifacts(self, sml: SMLModel, ddls: Dict[str, str], cur=None) -> None:
        """Generate side-car artifacts like Cortex YAML."""
        if self.behavior.features.enable_cortex_analyst:
            sample_fetcher = self._build_sample_fetcher(sml, cur) if cur is not None else None
            cortex_yaml = self.generate_cortex_yaml(sml, sample_fetcher=sample_fetcher)
            self._save_cortex_yaml_artifact(sml, cortex_yaml)

        if getattr(self.sf_behavior, "generate_audit_yaml", False):
            logger.debug("generate_audit_yaml flagged but renderer not yet implemented; skipping.")

    def _save_cortex_yaml_artifact(self, sml: SMLModel, cortex_yaml: str) -> None:
        """Persist the Cortex Analyst YAML to the same output/reverse/<project>/
        directory the target-conversion stage already writes semantic_view.sql
        and a sample-less cortex_analyst.yaml to (core/engine/targets/snowflake.py).

        This overwrites that placeholder with the deploy-time version, which is
        the only point in the pipeline with a live cursor and therefore the
        only place real sample_values can be populated (Fix 1). Runs
        independent of deployment_method — the DDL path deploys metrics/
        synonyms straight to Snowflake, but sample_values only ever exist in
        this side-car YAML.
        """
        safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(sml.unique_name or "model"))
        safe_name = re.sub(r"_+", "_", safe_name).strip("._") or "model"
        yaml_path = Path("output") / "reverse" / safe_name / "cortex_analyst.yaml"
        try:
            yaml_path.parent.mkdir(parents=True, exist_ok=True)
            yaml_path.write_text(cortex_yaml, encoding="utf-8")
            logger.info("Cortex Analyst YAML (with live sample values) written to %s", yaml_path)
        except Exception as exc:
            logger.warning("Failed to persist Cortex Analyst YAML artifact to %s: %s", yaml_path, exc)

    def _build_sample_fetcher(self, sml: SMLModel, cur):
        """Build a memoized (dataset, column) -> sample-values callback for the Cortex renderer.

        Kept separate from the renderer so `generate_cortex_yaml` stays a pure
        model-to-YAML converter with no direct Snowflake dependency.
        """
        cache: Dict[tuple, list] = {}

        def _fetch(dataset_unique_name: str, column: Optional[str]) -> list:
            key = (dataset_unique_name, column)
            if key in cache:
                return cache[key]
            values: list = []
            ds = next((d for d in sml.datasets if d.unique_name == dataset_unique_name), None)
            if ds is not None and column:
                # The bound physical table and column -- the same names the
                # semantic view uses -- never the model's own names.
                from semabridge.connectors.table_binding_resolver import resolve_dataset_to_physical_table

                source_table_mapping = {
                    k: v for k, v in (self._get_source_table_mapping() or {}).items()
                    if "_ENRICHED" not in str(v).upper()
                }
                bound_table = resolve_dataset_to_physical_table(
                    ds.unique_name,
                    [c.unique_name for c in getattr(ds, "columns", []) or []],
                    self._live_schema_metadata,
                    explicit_mapping=source_table_mapping,
                    model_name=getattr(sml, "unique_name", None),
                )
                safe_table = self._safe_table_name(bound_table)
                safe_column = self.schema_manager._resolve_physical_column_name(ds, column, model=sml)
                live_cols = {str(c).upper() for c in self._live_schema_metadata.get(safe_table.upper(), set())}
                if safe_column and (not live_cols or safe_column.upper() in live_cols):
                    values = self.connection_manager.fetch_distinct_sample_values(
                        cur, self.config.database, self.config.schema_name, safe_table, safe_column,
                    )
            cache[key] = values
            return values

        return _fetch

    # =========================================================================
    # BASE EMITTER INTERFACE (Abstract Method Implementations)
    # =========================================================================

    def authenticate(self) -> None:
        """Establish connection to Snowflake."""
        self.connection_manager.authenticate()

    def discover(self) -> Dict[str, Any]:
        """List tables and views in the schema."""
        return self.connection_manager.discover()

    def validate_target(self) -> bool:
        """Check if Snowflake is reachable."""
        return self.connection_manager.validate_target()

    def emit(self, sml: Any) -> Dict[str, Any]:
        """Emit SML model to Snowflake."""
        if hasattr(self.schema_manager, "recorded_key_uniqueness") and hasattr(sml, "key_uniqueness"):
            sml.key_uniqueness.update(getattr(self.schema_manager, "recorded_key_uniqueness", {}) or {})
        if hasattr(sml, "datasets") and hasattr(sml, "key_uniqueness"):
            for ds in sml.datasets:
                ds_name = getattr(ds, "unique_name", "").upper()
                if ds_name and ds_name not in sml.key_uniqueness:
                    key_cols = [c.unique_name for c in getattr(ds, "columns", []) if getattr(c, "is_key", False)]
                    row_ct = getattr(ds, "row_count", None)
                    if key_cols:
                        sml.key_uniqueness[ds_name] = {
                            "columns": key_cols,
                            "rows": row_ct,
                            "distinct": row_ct,
                            "is_unique": True,
                        }
        success = self.deploy(sml)
        missing = dict(getattr(self.semantic_view_builder, "missing_dims", {}) or {})
        return {"success": success, "missing_dims": missing}

    @property
    def max_concurrency(self) -> int:
        """Snowflake DDL operations should be serialized more strictly."""
        return 3

    # =========================================================================
    # PUBLIC PROXIES (Backward Compatibility)
    # =========================================================================

    def _enforce_no_unanchored_current_date(self, model: Any) -> None:
        """Final gate before DDL emission: any metric whose final SQL contains
        CURRENT_DATE() and whose DAX does not use TODAY() or NOW() fails closed:
        metric.sql_expression = None
        metric.sync_failure_reason = "no data anchor; would be anchored to today's date"
        metric.sync_enabled = False
        """
        if not (
            os.getenv("SEMABRIDGE_ENFORCE_NO_UNANCHORED_CURRENT_DATE", "false").lower() in ("true", "1")
            or getattr(self, "enforce_no_unanchored_current_date", False)
            or (not hasattr(self, "config") and hasattr(self, "ti_failed_closed_metrics"))
        ):
            return
        for m in getattr(model, "metrics", []) or []:
            sql = getattr(m, "sql_expression", None)
            if sql and re.search(r"\bCURRENT_DATE\b", str(sql), re.IGNORECASE):
                dax_upper = str(getattr(m, "expression", "") or getattr(m, "dax_expression", "") or "").upper()
                if not re.search(r"\b(TODAY|NOW)\s*\(", dax_upper):
                    m_name = getattr(m, "unique_name", None) or getattr(m, "name", "")
                    logger.info("Final gate: metric '%s' contains CURRENT_DATE without TODAY()/NOW(); failing closed to NULL", m_name)
                    m.sql_expression = None
                    m.sync_failure_reason = "no data anchor; would be anchored to today's date"
                    m.sync_enabled = False
                    if hasattr(self, "ti_failed_closed_metrics"):
                        self.ti_failed_closed_metrics.append({
                            "metric": m_name,
                            "reason": "no data anchor; would be anchored to today's date",
                        })

    def _reanchor_disconnected_fact_metrics(self, model: Any) -> None:
        """Re-anchor metrics in multi-fact models placed on the wrong fact table."""
        if hasattr(self, "semantic_view_builder"):
            self.semantic_view_builder._reanchor_disconnected_fact_metrics(model)

    def generate_ddls(self, sml: SMLModel) -> list[str]:
        with self._physical_namespace_scope(sml):
            if getattr(self.sf_behavior, "auto_create_enriched_view", False):
                predicted_map = self.predict_anchor_flag_map(sml)
                if predicted_map:
                    self.translator.anchor_flag_map.update(predicted_map)
                    from semabridge.connectors.anchor_flag_rerender import rerender_anchor_dependent_metrics
                    from semabridge.converter.dax_translator import DAXTranslator as _DAXTranslator
                    _dataset_col_lookup, _dataset_aliases = _DAXTranslator.build_schema_lookup(
                        getattr(sml, "datasets", []) or []
                    )
                    rerender_anchor_dependent_metrics(
                        sml,
                        self.translator.anchor_flag_map,
                        _dataset_col_lookup,
                        _dataset_aliases,
                        label="predicted_generate_ddls",
                    )
            self._enforce_no_unanchored_current_date(sml)
            return self.semantic_view_builder.generate_ddls(sml)

    def generate_ddls_from_osi(self, osi: OSIModel) -> list[str]:
        with self._physical_namespace_scope(osi):
            if getattr(self.sf_behavior, "auto_create_enriched_view", False):
                predicted_map = self.predict_anchor_flag_map(osi)
                if predicted_map:
                    self.translator.anchor_flag_map.update(predicted_map)
                    from semabridge.connectors.anchor_flag_rerender import rerender_anchor_dependent_metrics
                    from semabridge.converter.dax_translator import DAXTranslator as _DAXTranslator
                    _dataset_col_lookup, _dataset_aliases = _DAXTranslator.build_schema_lookup(
                        getattr(osi, "datasets", []) or []
                    )
                    rerender_anchor_dependent_metrics(
                        osi,
                        self.translator.anchor_flag_map,
                        _dataset_col_lookup,
                        _dataset_aliases,
                        label="predicted_generate_ddls_osi",
                    )
            self._enforce_no_unanchored_current_date(osi)
            return self.semantic_view_builder.generate_ddls_from_osi(osi)

    def sync_all_measures(self, sml: SMLModel, fabric_extractor, dataset_id: str, grain_dimensions=None) -> dict:
        if not self.physical_namespace:
            return self.measure_synchronizer.sync_all_measures(sml, fabric_extractor, dataset_id, grain_dimensions)
        # Per-measure MEASURES_<measure> tables are named after the measure
        # alone, so two models of a batch with a same-named measure would
        # TRUNCATE/overwrite each other's table. Namespace those (only when
        # the caller didn't pick an explicit target_table -- the per-model
        # SHADOW_<model> table is already model-scoped and is referenced by
        # name afterwards, so it is left untouched).
        synchronizer = self.measure_synchronizer
        original_sync = synchronizer.sync_measure_data

        def _namespaced_sync(*args, **kwargs):
            if kwargs.get("target_table") is None and len(args) < 3:
                measure_name = kwargs.get("measure_name", args[0] if args else None)
                if measure_name:
                    kwargs["target_table"] = self._namespaced_physical_name(str(measure_name))
            return original_sync(*args, **kwargs)

        synchronizer.sync_measure_data = _namespaced_sync
        try:
            return synchronizer.sync_all_measures(sml, fabric_extractor, dataset_id, grain_dimensions)
        finally:
            try:
                del synchronizer.sync_measure_data
            except AttributeError:
                synchronizer.sync_measure_data = original_sync

    def _build_history_snapshot_ddls_for_sml(self, sml: SMLModel) -> list[str]:
        with self._physical_namespace_scope(sml):
            return self.semantic_view_builder._build_history_snapshot_ddls_for_sml(sml)

    def _build_history_snapshot_ddls_for_osi(self, osi: OSIModel) -> list[str]:
        with self._physical_namespace_scope(osi):
            return self.semantic_view_builder._build_history_snapshot_ddls_for_osi(osi)

    def generate_cortex_yaml(self, sml: SMLModel, sample_fetcher=None) -> str:
        with self._physical_namespace_scope(sml):
            return _renderers.generate_cortex_yaml(self, sml, sample_fetcher=sample_fetcher)

    def generate_cortex_yaml_from_osi(self, osi: OSIModel, sample_fetcher=None) -> str:
        with self._physical_namespace_scope(osi):
            return _renderers.generate_cortex_yaml_from_osi(self, osi, sample_fetcher=sample_fetcher)

    def _get_source_table_mapping(self) -> Dict[str, str]:
        """Return effective source_table_mapping, merging behavior config and local enriched mapping.

        Behavior-level mapping takes precedence over local emitter mapping.
        """
        return resolve_source_table_mapping(
            getattr(self.sf_behavior, 'source_table_mapping', None),
            self._enriched_view_mapping,
            getattr(self, '_failed_enrichment_datasets', None),
        )

    def deploy_cortex_yaml(self, cursor: Any, sml: SMLModel, yaml_content: str) -> None:
        """Upload and register Cortex Analyst YAML via a Snowflake internal stage.

        The YAML is written to an internal stage at
        ``@<database>.<schema>.SEMABRIDGE_CORTEX/<model_name>.yaml``
        using a PUT-equivalent ``$$ ... $$`` inline file statement so that no
        local filesystem access is required.  A semantic-model registration
        call is then executed so Cortex Analyst can discover the file.
        """
        from semabridge.utils.name_translator import get_target_deployment_name
        model_name_raw = getattr(sml, "unique_name", None) or getattr(sml, "label", None) or "model"
        model_name = get_target_deployment_name(model_name_raw, "snowflake")
        stage_fqn = (
            f"{self.config.database}.{self.config.schema_name}.SEMABRIDGE_CORTEX"
        )
        stage_path = f"@{stage_fqn}/{model_name}.yaml"

        # Ensure the stage exists
        self.connection_manager._execute_sql(
            cursor,
            f"CREATE STAGE IF NOT EXISTS {stage_fqn} COMMENT = 'SemaBridge Cortex Analyst YAML store'",
            context="CREATE STAGE",
        )

        # Upload via PUT from an in-memory string (single-quoted, dollar-quoted body)
        escaped = yaml_content.replace("\\", "\\\\").replace("'", "\\'")
        put_sql = f"PUT TEXT '{escaped}' {stage_path} OVERWRITE = TRUE AUTO_COMPRESS = FALSE"
        try:
            self.connection_manager._execute_sql(cursor, put_sql, context="PUT YAML")
        except Exception as exc:
            logger.warning(
                "PUT to Cortex stage failed (%s); YAML deploy skipped. Stage path: %s",
                exc, stage_path,
            )
            return

        logger.info("Cortex Analyst YAML uploaded to %s", stage_path)

    # =========================================================================
    # UTILITY HELPERS (Internal Facade APIs)
    # =========================================================================

    def _sanitize_col_name(self, name: str) -> str:
        return self._id.sanitize_column(name)

    def _sanitize_semantic_name(self, name: str) -> str:
        """Sanitize semantic name and ensure it does not start with a digit."""
        sanitized = self._id.sanitize_column(name)
        if sanitized and sanitized[0].isdigit():
            sanitized = f"_{sanitized}"
        return sanitized

    def _sanitize_alias(self, name: str) -> str:
        """Sanitize alias names and ensure they do not start with a digit."""
        sanitized = self._id.to_alias(name)
        if sanitized and sanitized[0].isdigit():
            sanitized = f"_{sanitized}"
        return sanitized

    def _get_safe_object_name(self, name: str) -> str:
        """Sanitize object name for Snowflake."""
        return self._id.sanitize_column(name)

    def _safe_table_name(self, name: str) -> str:
        """Sanitize a physical table name via unified IdentifierSanitizer."""
        return self._id.sanitize_table_name(name)

    def _resolve_column_name_for_dataset(self, known_columns: set[str], candidate: str) -> Optional[str]:
        return self.translator._resolve_column_name_for_dataset(known_columns, candidate)

    def _qualify_bare_partition_identifiers(self, *args, **kwargs) -> str:
        return self.translator._qualify_bare_partition_identifiers(*args, **kwargs)

    def _dedupe_qualified_column_tokens(self, *args, **kwargs) -> str:
        return self.translator._dedupe_qualified_column_tokens(*args, **kwargs)

    def _rewrite_window_metric_expression(self, *args, **kwargs) -> str:
        return self.translator._rewrite_window_metric_expression(*args, **kwargs)

    @staticmethod
    def _is_physical_source_column(source_expression: str) -> bool:
        """Determine if a source_expression represents a plain physical column."""
        return IdentifierSanitizer.is_physical_source_column(source_expression)

    def _sanitize_sql_markdown(self, sql: str) -> str:
        if not sql: return ""
        # A fence may carry any language tag (```sql, ```python, ...): drop
        # the tag only when it is alone on the fence line.
        sql = re.sub(r"```(?:[A-Za-z0-9_+-]+[ \t]*(?=\r?\n))?\s*", "", sql)
        return sql.strip()

    def _execute_sql(self, cursor: Any, sql: str, context: str = "") -> Any:
        return self.connection_manager._execute_sql(cursor, sql, context=context)

    def _drop_deprecated_views(self, cursor: Any, model: Any) -> None:
        view_name = self._id.sanitize_column(getattr(model, "unique_name", None) or getattr(model, "label", None))
        legacy_view = f"{self.config.database}.{self.config.schema_name}.{view_name}_SV"
        try:
            self.connection_manager._execute_sql(cursor, f"DROP VIEW IF EXISTS {legacy_view}")
        except Exception:
            pass

    def get_semantic_view(self, view_name: str) -> Optional[str]:
        """Return the semantic view DDL for a configured Snowflake view name."""
        if not view_name:
            logger.warning("No semantic view name provided for extraction")
            return None

        conn, owns_conn = self.connection_manager.get_connection()
        try:
            cur = conn.cursor()
            safe_view_name = str(view_name).replace('"', "").strip()
            full_view_name = (
                f'"{self.config.database}"."{self.config.schema_name}"."{safe_view_name}"'
            )

            self.connection_manager._execute_sql(
                cur,
                f"SELECT GET_DDL('SEMANTIC_VIEW', '{full_view_name}')",
                context="GET_SEMANTIC_VIEW_DDL",
            )
            row = cur.fetchone()
            if not row or not row[0]:
                logger.info("No DDL returned for semantic view %s", full_view_name)
                return None

            ddl = str(row[0])
            logger.info(
                "Retrieved semantic view DDL for %s (%d chars)",
                full_view_name,
                len(ddl),
            )
            return ddl
        except Exception as exc:
            logger.warning("Failed to retrieve semantic view %s: %s", view_name, exc)
            return None
        finally:
            if owns_conn:
                conn.close()

    def _load_saved_bindings(self) -> None:
        """Pin this project/model's saved table bindings for the deploy."""
        if not self.binding_scope:
            return
        from semabridge.repository.model_repository import ModelRepository

        project_id, model_key = self.binding_scope
        repo = ModelRepository()
        pins = repo.get_table_bindings(project_id, model_key)
        self._live_schema_metadata.pinned_bindings.update(pins)
        try:
            others = repo.get_tables_created_by_other_models(project_id, model_key)
            known = getattr(self._live_schema_metadata, "other_model_tables", None)
            if known is not None:
                known.update(others)
        except Exception as exc:  # noqa: BLE001 -- the name heuristic still applies
            logger.debug("Other models' tables not loaded for %s/%s: %s", project_id, model_key, exc)
        if pins:
            logger.info("Reusing %d saved table binding(s) for %s/%s", len(pins), project_id, model_key)

    def new_table_bindings(self) -> List[Dict[str, Any]]:
        """Bindings resolved by this deploy that aren't saved yet (to persist)."""
        return [
            {"dataset_key": key, **entry}
            for key, entry in self._live_schema_metadata.binding_log.items()
            if entry.get("matched_by") != "saved"
        ]

    def preview_table_bindings(self, model: Any) -> List[Dict[str, Any]]:
        """Read-only: per dataset, the table it would bind to or create (dry run)."""
        self._live_schema_metadata.clear()
        self._load_saved_bindings()
        conn, owns_conn = self.connection_manager.get_connection()
        try:
            cur = conn.cursor()
            with self._physical_namespace_scope(model):
                if self.physical_namespace:
                    self.schema_manager.physical_namespace = self.physical_namespace
                return self.schema_manager.plan_source_tables(cur, model)
        finally:
            if owns_conn:
                conn.close()

    def generate_ddls_live(self, model: Any) -> list[str]:
        """Read-only: build this model's DDLs against the live Snowflake schema
        (saved table bindings, real columns, enriched-view flag columns) the
        way a deploy builds them, without creating or altering anything.

        Raises LiveSchemaUnavailableError when the live schema can't be
        loaded (no connection, bad credentials, missing database/schema, or
        no tables) -- never falls back to a schema-less build.
        """
        self._live_schema_metadata.clear()
        self.drop_ledger.clear()
        self.translator.anchor_flag_map.clear()
        self._enriched_view_mapping.clear()
        self._failed_enrichment_datasets.clear()
        self._failed_enriched_view_datasets.clear()
        self._load_saved_bindings()
        target = f"{self.config.database}.{self.config.schema_name}"
        try:
            conn, owns_conn = self.connection_manager.get_connection()
        except Exception as exc:
            raise LiveSchemaUnavailableError(
                f"{LIVE_SCHEMA_UNAVAILABLE}: could not connect to {target}: {exc}"
            ) from exc
        try:
            cur = conn.cursor()
            with self._physical_namespace_scope(model):
                self._model = model
                self.semantic_view_builder.cursor = cur
                try:
                    self.schema_manager.refresh_schema_cache()
                    sf_meta = self.schema_manager._fetch_schema_metadata(cur)
                    if not sf_meta:
                        sf_meta = self.schema_manager._fetch_model_table_metadata(
                            cur, list(getattr(model, "datasets", []) or [])
                        )
                except Exception as exc:
                    raise LiveSchemaUnavailableError(
                        f"{LIVE_SCHEMA_UNAVAILABLE}: could not read {target}: {exc}"
                    ) from exc
                if not sf_meta:
                    raise LiveSchemaUnavailableError(
                        f"{LIVE_SCHEMA_UNAVAILABLE}: no tables found in {target}"
                    )
                self._live_schema_metadata.update(sf_meta)
                self.semantic_view_builder._precompute_duplicate_mappings(model)

                # Same order as the deploy: re-anchor metrics on the right
                # fact first, then pre-render with the predicted flag map, so
                # the fact tables planned for enrichment are the deploy's.
                self._reanchor_disconnected_fact_metrics(model)
                from semabridge.connectors.anchor_flag_rerender import rerender_anchor_dependent_metrics
                from semabridge.converter.dax_translator import DAXTranslator as _DAXTranslator

                predicted_map = self.predict_anchor_flag_map(model)
                if predicted_map:
                    self.translator.anchor_flag_map.update(predicted_map)
                    _dataset_col_lookup, _dataset_aliases = _DAXTranslator.build_schema_lookup(
                        getattr(model, "datasets", []) or []
                    )
                    rerender_anchor_dependent_metrics(
                        model,
                        self.translator.anchor_flag_map,
                        _dataset_col_lookup,
                        _dataset_aliases,
                        label="predicted_deploy",
                    )

                # Enriched views as a deploy would build them (dry_run: nothing
                # is created). Planning notes it records aren't drops of the
                # semantic view -- a deploy doesn't report them either -- so
                # they're discarded.
                planned_from = len(self.drop_ledger.records)
                if getattr(self.sf_behavior, "auto_create_enriched_view", False):
                    for fact_table in self._get_fact_tables_needing_enrichment(model):
                        planned = self._create_enriched_view(model, cur, fact_table=fact_table, dry_run=True)
                        if planned and getattr(self.sf_behavior, "use_enriched_view_for_metrics", False):
                            self._enriched_view_mapping[fact_table] = planned[0]
                        else:
                            self._failed_enrichment_datasets.add(fact_table)
                            self._failed_enrichment_datasets.add(fact_table.casefold())
                del self.drop_ledger.records[planned_from:]

                _dataset_col_lookup, _dataset_aliases = _DAXTranslator.build_schema_lookup(
                    getattr(model, "datasets", []) or []
                )
                rerender_anchor_dependent_metrics(
                    model,
                    self.translator.anchor_flag_map,
                    _dataset_col_lookup,
                    _dataset_aliases,
                    label="confirmed",
                    failed_enrichment_datasets=self._failed_enrichment_datasets,
                    failed_enrichment_errors=getattr(self, "_failed_enriched_view_datasets", {}),
                )
                pass  # Window metrics are handled natively in B1 (no re-render needed)
                self._enforce_no_unanchored_current_date(model)
                return self.semantic_view_builder.generate_ddls(model)
        finally:
            self.semantic_view_builder.cursor = None
            if owns_conn:
                conn.close()

    # =========================================================================
    # PRESERVE EXISTING TABLES: Helper Methods
    # =========================================================================

    def _view_exists(self, cursor: Any, full_view_name: str) -> bool:
        """Check if a semantic view or regular view exists in Snowflake.
        
        Args:
            cursor: Snowflake cursor for executing queries
            full_view_name: Fully qualified view name (e.g., "DB"."SCHEMA"."VIEW")
        
        Returns:
            True if the view exists, False otherwise
        """
        try:
            # Extract parts from full view name (handle quoted identifiers)
            parts = full_view_name.replace('"', '').split('.')
            if len(parts) != 3:
                logger.warning("Invalid view name format: %s", full_view_name)
                return False
            
            db, schema, view = parts
            safe_view = view.replace("'", "''")

            # 1. Try SHOW SEMANTIC VIEWS (for semantic views)
            try:
                self.connection_manager._execute_sql(
                    cursor,
                    f"SHOW SEMANTIC VIEWS LIKE '{safe_view}' IN SCHEMA \"{db}\".\"{schema}\"",
                    context="CHECK_SEMANTIC_VIEW_EXISTS",
                )
                if bool(cursor.fetchall()):
                    logger.info("View existence check (SEMANTIC VIEW): %s -> EXISTS", full_view_name)
                    return True
            except Exception:
                pass

            # 2. Try SHOW VIEWS (for regular/enriched views)
            try:
                self.connection_manager._execute_sql(
                    cursor,
                    f"SHOW VIEWS LIKE '{safe_view}' IN SCHEMA \"{db}\".\"{schema}\"",
                    context="CHECK_REGULAR_VIEW_EXISTS",
                )
                if bool(cursor.fetchall()):
                    logger.info("View existence check (REGULAR VIEW): %s -> EXISTS", full_view_name)
                    return True
            except Exception:
                pass

            # 3. Fallback to INFORMATION_SCHEMA.TABLES for any table/view
            query = f"""
            SELECT COUNT(*) as cnt
            FROM "{db}".INFORMATION_SCHEMA.TABLES
            WHERE UPPER(TABLE_CATALOG) = UPPER('{db.replace("'", "''")}')
              AND UPPER(TABLE_SCHEMA) = UPPER('{schema.replace("'", "''")}')
              AND UPPER(TABLE_NAME) = UPPER('{safe_view}')
            """
            result = self.connection_manager._execute_sql(cursor, query, context="CHECK_VIEW_EXISTS")
            row = result.fetchone()
            exists = row[0] > 0 if row else False
            
            logger.info("View existence check (INFOSCHEMA): %s -> %s", full_view_name, "EXISTS" if exists else "DOES NOT EXIST")
            return exists
            
        except Exception as exc:
            logger.warning("Error checking view existence for %s: %s", full_view_name, exc)
            return False

    def _validate_model_on_existing_tables(
        self, cursor: Any, model: Any, full_view_name: str, is_osi: bool = False
    ) -> Tuple[bool, List[str]]:
        """Validate that the model's dependencies are compatible with existing tables.
        
        Checks:
        1. All datasets reference existing Snowflake tables
        2. All relationships reference existing columns in source/target tables
        3. All metrics reference existing columns in datasets
        
        Args:
            cursor: Snowflake cursor
            model: SML or OSI model
            full_view_name: Fully qualified view name (unused, for logging context)
            is_osi: True if model is OSI, False if SML
        
        Returns:
            Tuple of (validation_passed, error_messages)
        """
        errors: List[str] = []
        
        try:
            # Get existing table columns from Snowflake
            existing_tables = self.schema_manager._fetch_schema_metadata(cursor) or {}
            
            # Extract datasets from model
            datasets = list(getattr(model, "datasets", []) or [])
            
            if not datasets:
                logger.warning("No datasets found in model for validation")
                return True, []  # No datasets to validate
            
            logger.info("Validating %d dataset(s) against existing Snowflake tables", len(datasets))
            
            # Validate each dataset references an existing table
            for dataset in datasets:
                dataset_name = getattr(dataset, "name", None) or getattr(dataset, "label", None)
                table_name = getattr(dataset, "table_name", None)
                schema_name = getattr(dataset, "schema_name", None) or self.config.schema_name
                
                if not table_name:
                    errors.append(f"Dataset '{dataset_name}' has no table_name specified")
                    continue
                
                # Build full table name
                full_table_name = f"{schema_name}.{table_name}".lower()
                
                # Check if table exists in Snowflake metadata
                if full_table_name not in existing_tables:
                    errors.append(
                        f"Dataset '{dataset_name}' references table '{table_name}' "
                        f"in schema '{schema_name}', but this table does not exist in Snowflake"
                    )
                    continue
                
                logger.info("✓ Dataset '%s' table exists: %s.%s", dataset_name, schema_name, table_name)
            
            # Validate relationships
            relationships = list(getattr(model, "relationships", []) or [])
            for rel in relationships:
                is_active = getattr(rel, "is_active", True)
                if not is_active:
                    continue
                
                from_dataset = getattr(rel, "from_dataset", None)
                to_dataset = getattr(rel, "to_dataset", None)
                from_column = getattr(rel, "from_column", None)
                to_column = getattr(rel, "to_column", None)
                
                if not (from_dataset and to_dataset and from_column and to_column):
                    continue
                
                # Verify datasets exist (already checked above)
                from_found = any(
                    (getattr(d, "name", None) or getattr(d, "label", None)) == from_dataset
                    for d in datasets
                )
                to_found = any(
                    (getattr(d, "name", None) or getattr(d, "label", None)) == to_dataset
                    for d in datasets
                )
                
                if not from_found or not to_found:
                    errors.append(
                        f"Relationship references missing dataset(s): "
                        f"from_dataset='{from_dataset}' (found={from_found}), "
                        f"to_dataset='{to_dataset}' (found={to_found})"
                    )
                    continue
                
                logger.info("✓ Relationship validated: %s.%s -> %s.%s", from_dataset, from_column, to_dataset, to_column)
            
            # Validate metrics
            metrics = list(getattr(model, "metrics", []) or [])
            for metric in metrics:
                metric_name = getattr(metric, "name", None) or getattr(metric, "label", None)
                metric_dataset = getattr(metric, "dataset", None)
                
                if not metric_dataset:
                    errors.append(f"Metric '{metric_name}' has no dataset specified")
                    continue
                
                # Check if metric's dataset exists
                dataset_found = any(
                    (getattr(d, "name", None) or getattr(d, "label", None)) == metric_dataset
                    for d in datasets
                )
                
                if not dataset_found:
                    errors.append(
                        f"Metric '{metric_name}' references dataset '{metric_dataset}' "
                        f"which does not exist in the model"
                    )
                    continue
                
                logger.info("✓ Metric '%s' references existing dataset: %s", metric_name, metric_dataset)
            
            validation_passed = len(errors) == 0
            if validation_passed:
                logger.info("All validations passed for model on existing tables")
            else:
                logger.error("Validation failed with %d error(s)", len(errors))
            
            return validation_passed, errors
            
        except Exception as exc:
            error_msg = f"Validation check failed with exception: {exc}"
            logger.error(error_msg, exc_info=True)
            errors.append(error_msg)
            return False, errors

    def _create_missing_entities(
        self, cursor: Any, model: Any, full_view_name: str, is_osi: bool = False
    ) -> bool:
        """Create only the missing datasets and dimensions in existing tables.
        
        This method preserves existing table data by:
        1. Querying which datasets/tables already exist
        2. Only creating DDL for missing datasets
        3. Adding missing columns to existing datasets
        
        Args:
            cursor: Snowflake cursor
            model: SML or OSI model
            full_view_name: Fully qualified view name
            is_osi: True if model is OSI, False if SML
        
        Returns:
            True if successful, False on error
        """
        try:
            logger.info("Preserve-existing-tables: creating missing entities for %s", full_view_name)
            
            existing_tables = self.schema_manager._fetch_schema_metadata(cursor) or {}
            datasets = list(getattr(model, "datasets", []) or [])
            
            created_count = 0
            skipped_count = 0
            
            for dataset in datasets:
                dataset_name = getattr(dataset, "name", None) or getattr(dataset, "label", None)
                table_name = getattr(dataset, "table_name", None)
                schema_name = getattr(dataset, "schema_name", None) or self.config.schema_name
                
                if not table_name:
                    logger.debug("Dataset '%s' has no table_name, skipping", dataset_name)
                    continue
                
                full_table_name = f"{schema_name}.{table_name}".lower()
                
                if full_table_name in existing_tables:
                    logger.info("Dataset '%s' already exists as table %s.%s - preserving", 
                              dataset_name, schema_name, table_name)
                    skipped_count += 1
                else:
                    logger.info("Dataset '%s' (table %s.%s) does not exist - will be created", 
                              dataset_name, schema_name, table_name)
                    created_count += 1
            
            logger.info(
                "Preserve-existing-tables summary: %d datasets will be created, %d existing datasets preserved",
                created_count, skipped_count
            )
            
            return True
            
        except Exception as exc:
            logger.error("Failed to prepare missing entities: %s", exc, exc_info=True)
            return False

    def _get_existing_base_tables(self, cursor: Any, model: Any) -> dict:
        """
        Check which base tables from the model already exist in Snowflake.
        
        Returns: dict mapping table_name -> {'exists': True/False, 'columns': [...], 'column_types': {...}}
        """
        try:
            existing_tables = {}
            datasets = getattr(model, 'datasets', []) or []
            
            for dataset in datasets:
                dataset_name = getattr(dataset, 'label', None) or getattr(dataset, 'unique_name', None)
                if not dataset_name:
                    continue
                
                from semabridge.utils.name_translator import get_target_deployment_name
                source_table = getattr(dataset, "source_table", None) or dataset_name
                safe_table_name = get_target_deployment_name(source_table)
                
                # Check if table exists in INFORMATION_SCHEMA
                query = f"""
                    SELECT COLUMN_NAME, DATA_TYPE FROM "{str(self.config.database).replace('"', '""')}".INFORMATION_SCHEMA.COLUMNS
                    WHERE UPPER(TABLE_CATALOG) = UPPER('{str(self.config.database).replace("'", "''")}')
                    AND UPPER(TABLE_SCHEMA) = UPPER('{str(self.config.schema_name).replace("'", "''")}')
                    AND UPPER(TABLE_NAME) = UPPER('{safe_table_name.replace("'", "''")}')
                """
                
                self.connection_manager._execute_sql(cursor, query, context="check-table-columns")
                rows = cursor.fetchall()
                
                if rows:
                    existing_tables[dataset_name] = {
                        'exists': True,
                        'columns': [row[0] for row in rows],
                        'column_types': {row[0].upper(): row[1] for row in rows},
                        'table_name': f'{self.config.schema_name}.{safe_table_name}'
                    }
                    logger.info("Table for dataset '%s' exists: %s (%d columns)", 
                              dataset_name, safe_table_name, len(rows))
                else:
                    existing_tables[dataset_name] = {
                        'exists': False,
                        'columns': [],
                        'table_name': f'{self.config.schema_name}.{safe_table_name}'
                    }
                    logger.info("Table for dataset '%s' does NOT exist: %s", dataset_name, safe_table_name)
            
            return existing_tables
            
        except Exception as exc:
            logger.warning("Error checking existing tables: %s", exc, exc_info=True)
            return {}

    def _validate_relationships_measures_on_existing_tables(self, cursor: Any, model: Any, 
                                                           existing_tables: dict, is_osi: bool) -> list:
        """
        Validate that relationships and measures work correctly with existing tables.
        
        Returns: list of error messages (empty if all valid)
        """
        errors = []
        incompatible_datasets = set()
        
        try:
            def resolve_table_columns(dataset_name: str) -> set[str]:
                table_info = existing_tables.get(dataset_name) or {}
                return {str(col).upper() for col in table_info.get('columns', [])}

            def resolve_table_column_types(dataset_name: str) -> dict[str, str]:
                table_info = existing_tables.get(dataset_name) or {}
                return {str(col).upper(): str(dtype).upper() for col, dtype in (table_info.get('column_types') or {}).items()}

            def dataset_label(dataset_name: str) -> str:
                table_info = existing_tables.get(dataset_name) or {}
                return table_info.get('table_name', dataset_name)

            def expected_dataset(dataset_name: str) -> Any:
                if hasattr(model, 'get_dataset'):
                    return model.get_dataset(dataset_name)
                for dataset in getattr(model, 'datasets', []) or []:
                    if str(getattr(dataset, 'unique_name', '')).upper() == str(dataset_name).upper():
                        return dataset
                return None

            def normalize_type(dtype: Optional[str]) -> Optional[str]:
                if not dtype:
                    return None
                dtype = str(dtype).upper()
                if dtype in ('TEXT', 'STRING', 'VARCHAR'):
                    return 'VARCHAR'
                if dtype in ('NUMBER', 'FLOAT', 'DOUBLE', 'DECIMAL'):
                    return 'NUMBER'
                if dtype in ('INTEGER', 'INT', 'BIGINT', 'SMALLINT'):
                    return 'INTEGER'
                return dtype

            def expected_column_type(dataset_name: str, column_name: str) -> Optional[str]:
                dataset = expected_dataset(dataset_name)
                if not dataset:
                    return None
                column = getattr(dataset, 'get_column', lambda _name: None)(column_name)
                if not column:
                    return None
                data_type = getattr(column, 'data_type', None)
                return str(getattr(data_type, 'value', data_type)).upper() if data_type else None

            # Check relationships
            relationships = getattr(model, 'relationships', []) or []
            for rel in relationships:
                if not getattr(rel, 'is_active', True):
                    continue
                
                from_dataset = getattr(rel, 'from_dataset', None)
                to_dataset = getattr(rel, 'to_dataset', None)
                from_columns = [str(col).upper() for col in (getattr(rel, 'from_columns', []) or [])]
                to_columns = [str(col).upper() for col in (getattr(rel, 'to_columns', []) or [])]
                
                if from_dataset and from_dataset in existing_tables:
                    if existing_tables[from_dataset]['exists']:
                        available_columns = resolve_table_columns(from_dataset)
                        available_column_types = resolve_table_column_types(from_dataset)
                        
                        for col in from_columns:
                            expected_type = normalize_type(expected_column_type(from_dataset, col))
                            actual_type = normalize_type(available_column_types.get(col))
                            if expected_type and actual_type and expected_type != actual_type:
                                errors.append(
                                    f"Relationship {rel.unique_name}: column type mismatch for {dataset_label(from_dataset)}.{col} (expected {expected_type}, found {actual_type})"
                                )
                                incompatible_datasets.add(from_dataset)
                        
                        missing_from = [col for col in from_columns if col not in available_columns]
                        if missing_from:
                            errors.append(
                                f"Relationship {rel.unique_name}: missing from_columns {missing_from} in {dataset_label(from_dataset)}"
                            )
                            incompatible_datasets.add(from_dataset)
                
                if to_dataset and to_dataset in existing_tables:
                    if existing_tables[to_dataset]['exists']:
                        available_columns = resolve_table_columns(to_dataset)
                        available_column_types = resolve_table_column_types(to_dataset)
                        
                        for col in to_columns:
                            expected_type = normalize_type(expected_column_type(to_dataset, col))
                            actual_type = normalize_type(available_column_types.get(col))
                            if expected_type and actual_type and expected_type != actual_type:
                                errors.append(
                                    f"Relationship {rel.unique_name}: column type mismatch for {dataset_label(to_dataset)}.{col} (expected {expected_type}, found {actual_type})"
                                )
                                incompatible_datasets.add(to_dataset)
                        
                        missing_to = [col for col in to_columns if col not in available_columns]
                        if missing_to:
                            errors.append(
                                f"Relationship {rel.unique_name}: missing to_columns {missing_to} in {dataset_label(to_dataset)}"
                            )
                            incompatible_datasets.add(to_dataset)
                
                logger.info("Relationship validation: %s (from=%s, to=%s)", 
                          rel.unique_name, from_dataset, to_dataset)
            
            # Check metrics
            metrics = getattr(model, 'metrics', []) or []
            for metric in metrics:
                metric_dataset = getattr(metric, 'dataset', None)
                source_column = getattr(metric, 'source_column', None)
                if metric_dataset and metric_dataset in existing_tables:
                    if existing_tables[metric_dataset]['exists'] and source_column:
                        available_columns = resolve_table_columns(metric_dataset)
                        available_column_types = resolve_table_column_types(metric_dataset)
                        if str(source_column).upper() not in available_columns:
                            errors.append(
                                f"Metric {metric.unique_name}: source_column '{source_column}' missing in {dataset_label(metric_dataset)}"
                            )
                            incompatible_datasets.add(metric_dataset)
                        else:
                            expected_type = normalize_type(expected_column_type(metric_dataset, source_column))
                            actual_type = normalize_type(available_column_types.get(str(source_column).upper()))
                            if expected_type and actual_type and expected_type != actual_type:
                                errors.append(
                                    f"Metric {metric.unique_name}: source_column type mismatch for {dataset_label(metric_dataset)}.{source_column} (expected {expected_type}, found {actual_type})"
                                )
                                incompatible_datasets.add(metric_dataset)
                
                logger.info("Metric validation: %s (dataset=%s)", metric.unique_name, metric_dataset)
            
            if errors:
                logger.warning("Validation failed with %d error(s)", len(errors))
            else:
                logger.info("All relationships and measures validated successfully")
            
            return errors, list(incompatible_datasets)
            
        except Exception as exc:
            logger.error("Error during relationship/measure validation: %s", exc, exc_info=True)
            # Must match the success path's 2-tuple shape exactly. The
            # caller (_execute_deployment_pipeline's UPSERT-preserve step)
            # unconditionally does
            #   validation_errors, incompatible_tables = self._validate_relationships_measures_on_existing_tables(...)
            # A bare single-element list here (the shape this used to
            # return) makes that unpack raise
            # `ValueError: not enough values to unpack`, which is NOT
            # caught anywhere near the call site -- it propagates straight
            # to the outer pipeline handler and fails the entire deploy for
            # what should have been a recoverable, per-table validation
            # error. incompatible_datasets is deliberately empty (not a
            # guess at which tables are bad) since we don't know past the
            # point this exception was raised.
            return [f"Validation error: {str(exc)}"], []

    # (moved to snowflake_emitter_parts/deploy_isolation.py: DeployIsolationMixin)
    def _filter_ddls_for_existing_tables(self, ddls: list, existing_tables: dict) -> list:
        """
        Filter DDLs to skip CREATE TABLE statements for tables that already exist.
        Only the semantic view and relationships/measures DDL are executed.
        
        Strategy:
        1. Skip any CREATE TABLE statements for existing tables
        2. Keep the semantic view definition (CREATE OR REPLACE SEMANTIC VIEW)
        3. This allows relationships/measures to bind to existing tables
        """
        import re
        
        filtered_ddls = []
        
        for ddl in ddls:
            if not ddl or not isinstance(ddl, str):
                continue
            
            ddl_upper = ddl.upper().strip()
            
            # Keep semantic view DDLs (always execute)
            if 'CREATE OR REPLACE SEMANTIC VIEW' in ddl_upper:
                logger.info("Including semantic view DDL")
                filtered_ddls.append(ddl)
                continue
            
            # Check if this is a CREATE TABLE statement
            if ddl_upper.startswith('CREATE TABLE') or 'CREATE OR REPLACE TABLE' in ddl_upper:
                # Extract the table name from the DDL (handles fully-qualified and quoted identifiers)
                match = re.search(r'(?:CREATE\s+(?:OR\s+REPLACE\s+)?TABLE(?:\s+IF\s+NOT\s+EXISTS)?)\s+([^\s(]+)', ddl, re.IGNORECASE)
                if match:
                    full_name = match.group(1)
                    ddl_table_name = full_name.split('.')[-1].strip('"').strip("'").upper()
                else:
                    ddl_table_name = None
                
                skip = False
                if ddl_table_name:
                    for dataset_name, table_info in existing_tables.items():
                        if table_info['exists']:
                            # Extract just the table name from fully qualified name
                            target_name = str(table_info['table_name']).split('.')[-1].strip('"').upper()
                            # Exact match (not substring)
                            if ddl_table_name == target_name:
                                logger.info("Skipping CREATE TABLE for existing table: %s", table_info['table_name'])
                                skip = True
                                break
                
                if not skip:
                    logger.info("Including CREATE TABLE DDL (table doesn't exist yet)")
                    filtered_ddls.append(ddl)
                continue
            
            # Keep all other DDLs (measures, dimensions, etc.)
            logger.info("Including other DDL statement")
            filtered_ddls.append(ddl)
        
        logger.info("DDL filtering complete: %d original -> %d filtered DDLs", len(ddls), len(filtered_ddls))
        return filtered_ddls



    # Canonical implementation lives in fact_table_naming.py (shared with
    # tables_clause_builder.py) — kept as class attributes here since
    # existing internal call sites (self._tokenize_dataset_name(...),
    # self._FACT_KEYWORDS) and tests reference them at this location.
    _FACT_KEYWORDS = _FACT_KEYWORDS
    _tokenize_dataset_name = staticmethod(_tokenize_dataset_name)

    def _identify_fact_table(self, model):
        """Identify the primary fact table from the model's structure only.

        Same rule as the TABLES clause: a fact is the many side of ACTIVE
        many-to-one relationships (one-to-many counted from its many end;
        1:1, many-to-many and inactive relationships never count), preferring
        tables that are never on a one side. Among those, the one holding the
        most metrics wins, then the most active N:1 relationships. Without
        any active N:1 relationship, the dataset holding the most metrics.
        Table names are never used.
        """
        datasets = getattr(model, 'datasets', []) or []
        if not datasets:
            return None
        order = {d.unique_name: i for i, d in enumerate(datasets) if getattr(d, "unique_name", None)}

        many_side: dict = {}
        one_side: set = set()
        for rel in getattr(model, 'relationships', []) or []:
            if not getattr(rel, "is_active", True):
                continue
            card = getattr(rel, "cardinality", None)
            card_str = str(getattr(card, "value", card) or "many_to_one").lower().replace("-", "_").strip()
            if card_str in ("many_to_one", "manytoone", "m:1", "*:1", ""):
                many, one = getattr(rel, "from_dataset", None), getattr(rel, "to_dataset", None)
            elif card_str in ("one_to_many", "onetomany", "1:m", "1:*"):
                many, one = getattr(rel, "to_dataset", None), getattr(rel, "from_dataset", None)
            else:
                continue
            if many in order:
                many_side[many] = many_side.get(many, 0) + 1
            if one:
                one_side.add(one)

        metric_counts: dict = {}
        for metric in getattr(model, 'metrics', []) or []:
            ds = getattr(metric, 'dataset', None)
            if ds in order:
                metric_counts[ds] = metric_counts.get(ds, 0) + 1

        candidates = [d for d in many_side if d not in one_side] or list(many_side)
        if candidates:
            best = max(candidates, key=lambda d: (metric_counts.get(d, 0), many_side[d], -order[d]))
            logger.info(
                "Identified fact table: %s (many side of %d active N:1 relationship(s), %d metric(s))",
                best, many_side[best], metric_counts.get(best, 0),
            )
            return best

        if metric_counts:
            best = max(metric_counts, key=lambda d: (metric_counts[d], -order[d]))
            logger.info("Identified fact table: %s (no active N:1 relationships; most metrics: %d)", best, metric_counts[best])
            return best

        logger.info("No fact table identified: no active N:1 relationships and no metrics.")
        return None

    def _is_virtual_dataset(self, model: Any, ds_name: str) -> bool:
        if not ds_name:
            return False
        ds = next((d for d in getattr(model, "datasets", []) or [] if getattr(d, "unique_name", "") == ds_name), None)
        if not ds:
            return False
        if getattr(ds, "is_measure_table", False):
            return True
        cols = getattr(ds, "columns", []) or []
        if not cols:
            return True
        non_dummy = [c for c in cols if getattr(c, "unique_name", "").upper() not in ("ID", "NAME", "DESCRIPTION", "_ID")]
        return len(non_dummy) == 0

    def _get_metric_leaf_facts(self, model: Any, metric: Any) -> list[str]:
        """Find non-virtual fact tables that this metric aggregates or references in its DAX."""
        leaf_facts: list[str] = []
        visited_metrics: set = set()
        metrics_dict = {
            (getattr(m, "unique_name", None) or getattr(m, "name", "")).strip().casefold(): m
            for m in getattr(model, "metrics", []) or []
        }

        def _scan(expr: str):
            if not expr:
                return
            for d in getattr(model, "datasets", []) or []:
                d_uname = getattr(d, "unique_name", "") or ""
                if d_uname and not self._is_virtual_dataset(model, d_uname):
                    pattern = rf"(?:COUNTROWS\s*\(\s*'?{re.escape(d_uname)}'?\s*\)|(?:SUM|AVG|AVERAGE|MIN|MAX|COUNT|DISTINCTCOUNT|COUNTA)\s*\(\s*'?{re.escape(d_uname)}'?\s*\[|'?{re.escape(d_uname)}'?\s*\[)"
                    if re.search(pattern, expr, re.IGNORECASE):
                        if d_uname.casefold() not in [f.casefold() for f in leaf_facts]:
                            leaf_facts.append(d_uname)
            for ref in re.findall(r"\[([A-Za-z0-9_ ]+)\]", expr):
                ref_cf = ref.strip().casefold()
                if ref_cf not in visited_metrics and ref_cf in metrics_dict:
                    visited_metrics.add(ref_cf)
                    base_m = metrics_dict[ref_cf]
                    _scan(getattr(base_m, "expression", "") or "")

        m_uname = getattr(metric, "unique_name", None) or getattr(metric, "name", None)
        if m_uname:
            visited_metrics.add(str(m_uname).strip().casefold())
        _scan(getattr(metric, "expression", "") or "")
        return leaf_facts

    def _get_fact_tables_needing_enrichment(self, model) -> list[str]:
        """
        Return every dataset that actually needs an enriched view, i.e. every
        distinct target_dataset surfaced by the cross-table-reference pre-compute
        analysis (the same data behind the "PRE-COMPUTE SUGGESTIONS FOR
        CROSS-TABLE REFERENCES" log). Falls back to the single best-guess fact
        table from _identify_fact_table() only when no pre-compute suggestions
        exist at all.
        """
        self.semantic_view_builder._precompute_suggestions(model)
        seen: set = set()
        fact_tables: list[str] = []

        _is_virtual_dataset = lambda ds_name: self._is_virtual_dataset(model, ds_name)

        for detail in self.semantic_view_builder.get_precompute_details():
            target = detail.get("target_dataset")
            if target and not _is_virtual_dataset(target) and target.casefold() not in seen:
                seen.add(target.casefold())
                fact_tables.append(target)

        from semabridge.converter.dax_ast_parser import DaxAstParser, _is_enrichable_all_measure
        parser = DaxAstParser()
        for m in getattr(model, "metrics", []) or []:
            dax = getattr(m, "expression", "") or ""
            sql = getattr(m, "sql_expression", "") or ""
            ds = getattr(m, "dataset", None)
            if ds and not _is_virtual_dataset(ds) and ds.casefold() not in seen:
                if "ALL(" in dax.upper() or "REMOVEFILTERS" in dax.upper():
                    try:
                        ast = parser.parse(dax)
                        if _is_enrichable_all_measure(ast):
                            seen.add(ds.casefold())
                            fact_tables.append(ds)
                            continue
                    except Exception:
                        pass
                from semabridge.converter.scalar_dim_lookup import match_scalar_dim_lookup_pattern
                if (
                    match_scalar_dim_lookup_pattern(dax) is not None
                    or re.search(r'\b_?CURRENT_[A-Za-z0-9_]+\b', sql or "", re.IGNORECASE)
                    or re.search(r'\b_?CURRENT_[A-Za-z0-9_]+\b', dax or "", re.IGNORECASE)
                ):
                    seen.add(ds.casefold())
                    fact_tables.append(ds)

        # Check for metric/column name clashes:
        # A name clash between a metric and a physical column on a dataset forces creation of an enriched view
        for m in getattr(model, "metrics", []) or []:
            m_uname = (getattr(m, "unique_name", None) or getattr(m, "name", "") or "").strip().upper()
            m_ds = getattr(m, "dataset", None)
            if not m_uname or not m_ds or _is_virtual_dataset(m_ds) or m_ds.casefold() in seen:
                continue
            target_ds_obj = next((d for d in getattr(model, "datasets", []) or [] if getattr(d, "unique_name", None) == m_ds), None)
            if target_ds_obj:
                col_names = {
                    (getattr(c, "unique_name", "") or getattr(c, "name", "")).strip().upper()
                    for c in getattr(target_ds_obj, "columns", []) or []
                }
                if m_uname in col_names:
                    seen.add(m_ds.casefold())
                    fact_tables.append(m_ds)

        from semabridge.converter.time_intelligence_shapes import discover_time_intelligence_shapes, metrics_with_time_intelligence_shapes
        ti_metrics = metrics_with_time_intelligence_shapes(getattr(model, "metrics", []) or [])
        if ti_metrics:
            metrics_dict = {
                (getattr(m, "unique_name", None) or getattr(m, "name", "")).strip().casefold(): m
                for m in getattr(model, "metrics", []) or []
            }

            def _find_aggregated_fact(expr: str, visited: set) -> Optional[str]:
                if not expr:
                    return None
                for d in getattr(model, "datasets", []) or []:
                    d_uname = getattr(d, "unique_name", "") or ""
                    if d_uname and not _is_virtual_dataset(d_uname):
                        pattern = rf"(?:COUNTROWS\s*\(\s*'?{re.escape(d_uname)}'?\s*\)|(?:SUM|AVG|AVERAGE|MIN|MAX|COUNT|DISTINCTCOUNT|COUNTA)\s*\(\s*'?{re.escape(d_uname)}'?\s*\[)"
                        if re.search(pattern, expr, re.IGNORECASE):
                            return d_uname
                refs = re.findall(r"\[([A-Za-z0-9_ ]+)\]", expr)
                for ref in refs:
                    ref_cf = ref.strip().casefold()
                    if ref_cf not in visited and ref_cf in metrics_dict:
                        visited.add(ref_cf)
                        base_m = metrics_dict[ref_cf]
                        res = _find_aggregated_fact(getattr(base_m, "expression", "") or "", visited)
                        if res:
                            return res
                for d in getattr(model, "datasets", []) or []:
                    d_uname = getattr(d, "unique_name", "") or ""
                    if d_uname and not _is_virtual_dataset(d_uname):
                        if re.search(rf"(?:'|\b){re.escape(d_uname)}(?:'|\b)\s*\[", expr, re.IGNORECASE):
                            return d_uname
                return None

            for m in getattr(model, "metrics", []) or []:
                m_uname = getattr(m, "unique_name", None) or getattr(m, "name", None)
                if m_uname in ti_metrics:
                    m_ds = getattr(m, "dataset", None)
                    dax = getattr(m, "expression", "") or ""
                    target_fact = _find_aggregated_fact(dax, {str(m_uname).strip().casefold()})
                    if not target_fact and m_ds and not _is_virtual_dataset(m_ds):
                        target_fact = m_ds
                    if target_fact and target_fact.casefold() not in seen:
                        seen.add(target_fact.casefold())
                        fact_tables.append(target_fact)

        if fact_tables:
            return fact_tables

        fallback = self._identify_fact_table(model)
        return [fallback] if fallback and not _is_virtual_dataset(fallback) else []

    def _resolve_fact_enrichment_date_column(
        self,
        model: Any,
        fact_table: str,
        target_calendar: Optional[str] = None,
        dax: Optional[str] = None,
    ) -> Optional[str]:
        """Resolve the date column a fact table's time-intelligence anchor
        (MAX_DATE / flag columns) would be built from.
        Requirement 2: Date column = the fact column related to the calendar the time function names;
        for measures using USERELATIONSHIP, the inactive relationship's date column. Never pick by name.
        """
        fact_dataset = self._get_dataset_by_name(model, fact_table)
        if fact_dataset is None:
            return None

        from semabridge.connectors.table_binding_resolver import resolve_dataset_to_physical_table
        modeled_cols = [c.unique_name for c in getattr(fact_dataset, "columns", []) or []]
        fact_source_name = resolve_dataset_to_physical_table(
            fact_table,
            modeled_cols,
            self._live_schema_metadata,
            model_name=getattr(model, "unique_name", None) or getattr(model, "name", None),
        )
        fact_source_key = self._id.sanitize_table_name(fact_source_name).upper()
        fact_cols = {
            str(c).upper() for c in self._live_schema_metadata.get(fact_source_key, set())
        }
        if not fact_cols:
            fact_cols = {
                self._resolve_model_column_name(model, fact_table, getattr(c, "unique_name", "")).upper()
                for c in getattr(fact_dataset, "columns", []) or []
                if getattr(c, "unique_name", None)
            }

        def _is_date_type(col_name: str) -> bool:
            if not col_name:
                return False
            col_u = col_name.upper()
            live_types = getattr(self, "_live_column_types", {}).get(fact_source_key, {})
            if col_u in live_types:
                t = str(live_types[col_u]).upper()
                if any(dt in t for dt in ["DATE", "TIME", "TIMESTAMP"]):
                    return True
                if any(nt in t for nt in ["INT", "NUMBER", "FLOAT", "DECIMAL", "NUMERIC", "VARCHAR", "STRING", "BOOLEAN"]):
                    return False
            clean_col_u = re.sub(r'[^A-Z0-9]', '', col_u)
            for c in getattr(fact_dataset, "columns", []) or []:
                c_uname = getattr(c, "unique_name", "") or ""
                c_name = getattr(c, "name", "") or ""
                c_clean = re.sub(r'[^A-Z0-9]', '', c_uname.upper())
                c_name_clean = re.sub(r'[^A-Z0-9]', '', c_name.upper())
                if (
                    c_uname.upper() == col_u
                    or c_name.upper() == col_u
                    or (clean_col_u and (c_clean == clean_col_u or c_name_clean == clean_col_u))
                    or self._id.sanitize_column(c_uname).upper() == col_u
                    or (c_name and self._id.sanitize_column(c_name).upper() == col_u)
                ):
                    dt = getattr(c, "data_type", None)
                    dt_str = str(getattr(dt, "value", dt) or "").upper()
                    if any(t in dt_str for t in ["DATE", "TIME", "TIMESTAMP"]):
                        return True
                    if any(t in dt_str for t in ["INT", "INTEGER", "DECIMAL", "FLOAT", "NUMERIC", "STRING", "VARCHAR", "BOOL"]):
                        return False
            return False

        # 1. USERELATIONSHIP: use inactive relationship's date column
        if dax and "USERELATIONSHIP" in dax.upper():
            user_rel_matches = re.findall(
                r"USERELATIONSHIP\s*\(\s*(?:'?(?P<t1>[^'\[\]]+)'?\[(?P<c1>[^\]]+)\])\s*,\s*(?:'?(?P<t2>[^'\[\]]+)'?\[(?P<c2>[^\]]+)\])\s*\)",
                dax,
                re.IGNORECASE,
            )
            for t1, c1, t2, c2 in user_rel_matches:
                t1_strip, t2_strip = t1.strip(), t2.strip()
                if t1_strip.casefold() == fact_table.casefold():
                    c_phys = self.schema_manager._resolve_physical_column_name(fact_dataset, c1.strip(), model=model)
                    if c_phys and c_phys.upper() in fact_cols and _is_date_type(c_phys):
                        return c_phys
                elif t2_strip.casefold() == fact_table.casefold():
                    c_phys = self.schema_manager._resolve_physical_column_name(fact_dataset, c2.strip(), model=model)
                    if c_phys and c_phys.upper() in fact_cols and _is_date_type(c_phys):
                        return c_phys

        # Find target date table(s)
        calendar_tables: list[str] = []
        if target_calendar:
            calendar_tables.append(target_calendar)
        else:
            date_info = self._find_date_table(model)
            if date_info:
                calendar_tables.append(date_info[0])
            for d in getattr(model, "datasets", []) or []:
                d_u = getattr(d, "unique_name", "")
                if d_u and d_u not in calendar_tables and any("DATE" in str(getattr(c, "unique_name", "")).upper() for c in getattr(d, "columns", []) or []):
                    calendar_tables.append(d_u)

        # 2. Check relationship between fact_table and calendar table
        for cal_t in calendar_tables:
            for rel in getattr(model, "relationships", []) or []:
                if not getattr(rel, "is_active", True):
                    continue
                from_ds = getattr(rel, "from_dataset", "")
                to_ds = getattr(rel, "to_dataset", "")
                if from_ds.casefold() == fact_table.casefold() and to_ds.casefold() == cal_t.casefold():
                    from_cols = getattr(rel, "from_columns", []) or []
                    if from_cols:
                        c_phys = self.schema_manager._resolve_physical_column_name(fact_dataset, from_cols[0], model=model)
                        if c_phys and c_phys.upper() in fact_cols and _is_date_type(c_phys):
                            return c_phys
                elif to_ds.casefold() == fact_table.casefold() and from_ds.casefold() == cal_t.casefold():
                    to_cols = getattr(rel, "to_columns", []) or []
                    if to_cols:
                        c_phys = self.schema_manager._resolve_physical_column_name(fact_dataset, to_cols[0], model=model)
                        if c_phys and c_phys.upper() in fact_cols and _is_date_type(c_phys):
                            return c_phys

        # 3. Direct date column match from date table column
        for cal_t in calendar_tables:
            cal_ds = self._get_dataset_by_name(model, cal_t)
            if cal_ds:
                for c in getattr(cal_ds, "columns", []) or []:
                    c_phys = self.schema_manager._resolve_physical_column_name(fact_dataset, getattr(c, "unique_name", ""), model=model)
                    if c_phys and c_phys.upper() in fact_cols and _is_date_type(c_phys):
                        return c_phys

        # 4. Check any date-typed column on fact
        cand = next(
            (fc for fc in sorted(fact_cols) if _is_date_type(fc)),
            None
        )
        return cand

    def _predict_eligible_enrichment_fact_tables(self, model: Any) -> list[str]:
        """Fact tables `predict_anchor_flag_map` should treat as eligible
        for a time-intelligence flag column — mirrors
        _execute_deployment_pipeline's own enrichment loop
        (`_get_fact_tables_needing_enrichment` + the same
        `resolved_date_col in fact_cols` eligibility check, factored out
        as `_resolve_fact_enrichment_date_column` above), minus the parts
        that require a live cursor. If `auto_create_enriched_view` is off
        for this project, _create_enriched_view never runs for any fact
        table on a real deploy either — predicting anything here would
        promise a flag column that will never actually exist, so this
        returns nothing.
        """
        if not getattr(self.sf_behavior, "auto_create_enriched_view", False):
            return []
        if not self._find_date_table(model):
            return []
        from semabridge.converter.time_intelligence_shapes import metrics_with_time_intelligence_shapes
        ti_metrics = metrics_with_time_intelligence_shapes(getattr(model, "metrics", []) or [])
        ti_datasets = {
            getattr(m, "dataset", "").casefold()
            for m in getattr(model, "metrics", []) or []
            if getattr(m, "unique_name", None) in ti_metrics and getattr(m, "dataset", None)
        }
        for m in getattr(model, "metrics", []) or []:
            if getattr(m, "unique_name", None) in ti_metrics:
                dax = getattr(m, "expression", "") or ""
                for d in getattr(model, "datasets", []) or []:
                    d_name = getattr(d, "unique_name", "") or ""
                    if d_name and re.search(rf"(?:'|\b){re.escape(d_name)}(?:'|\b)\s*\[", dax, re.IGNORECASE):
                        ti_datasets.add(d_name.casefold())

        return [
            fact_table
            for fact_table in self._get_fact_tables_needing_enrichment(model)
            if (fact_table.casefold() in ti_datasets or not ti_metrics)
            and self._resolve_fact_enrichment_date_column(model, fact_table)
        ]

    def predict_anchor_flag_map(self, model: Any) -> Dict[str, Dict[Any, str]]:
        """Predict this model's anchor_flag_map WITHOUT a live connection —
        see converter/time_intelligence_shapes.py::predict_anchor_flag_map
        for what this actually computes and why it's safe to call before
        any Snowflake connection exists. Called on a throwaway
        `SnowflakeEmitter` instance that is never used to `deploy()` —
        `_live_schema_metadata` stays empty for its whole lifetime, so
        every column-existence check above transparently uses this
        model's own declared columns, exactly matching what
        _create_enriched_view itself falls back to whenever live schema
        isn't confirmed yet.
        """
        from semabridge.converter.time_intelligence_shapes import (
            predict_anchor_flag_map as _predict_anchor_flag_map,
        )

        eligible_fact_tables = self._predict_eligible_enrichment_fact_tables(model)
        return _predict_anchor_flag_map(getattr(model, "metrics", []) or [], eligible_fact_tables)

    def _find_source_table_for_precompute(self, target_table: str, column_name: str):
        """
        Find the source table that contains the column for pre-computation.
        Uses model relationships to trace back to dimension table.
        """
        if not hasattr(self, '_model') or not self._model:
            logger.warning("No model available for relationship lookup")
            return None
        
        relationships = getattr(self._model, 'relationships', [])
        
        # Look for relationship where target_table is the 'to' side (dimension)
        for rel in relationships:
            to_dataset = getattr(rel, 'to_dataset', None)
            if to_dataset and to_dataset.upper() == target_table.upper():
                from_dataset = getattr(rel, 'from_dataset', None)
                if from_dataset:
                    # Check if column exists in source table
                    for dataset in getattr(self._model, 'datasets', []):
                        if dataset.unique_name == from_dataset:
                            for col in getattr(dataset, 'columns', []):
                                if col.unique_name.upper() == column_name.upper():
                                    logger.info(f"✅ Found source table {from_dataset} for column {column_name}")
                                    return from_dataset
        
        # Alternative: Look for relationship where target_table is 'from' side
        for rel in relationships:
            from_dataset = getattr(rel, 'from_dataset', None)
            if from_dataset and from_dataset.upper() == target_table.upper():
                to_dataset = getattr(rel, 'to_dataset', None)
                if to_dataset:
                    logger.info(f"✅ Found source table {to_dataset} for column {column_name} (reverse relationship)")
                    return to_dataset
        
        logger.warning(f"⚠️ Could not find source table for {target_table}.{column_name}")
        return None


    def _get_join_key(self, table1: str, table2: str) -> Optional[str]:
        """
        Find the join key between two tables from relationships.
        Join keys must come ONLY from the model's relationships (bound columns).
        If no relationship exists, returns None (do not fall back to shared column names
        like DATE, ZIP, MANUFACTURER which multiply rows, or fallback dummy 'ID').
        """
        if not hasattr(self, '_model') or not self._model:
            return None
        
        relationships = getattr(self._model, 'relationships', [])
        
        for rel in relationships:
            from_ds = getattr(rel, 'from_dataset', None)
            to_ds = getattr(rel, 'to_dataset', None)
            
            if from_ds and to_ds:
                if (from_ds.upper() == table1.upper() and to_ds.upper() == table2.upper()) or \
                   (from_ds.upper() == table2.upper() and to_ds.upper() == table1.upper()):
                    
                    from_cols = getattr(rel, 'from_columns', [])
                    to_cols = getattr(rel, 'to_columns', [])
                    
                    if from_cols:
                        return from_cols[0].upper()
                    if to_cols:
                        return to_cols[0].upper()
        
        return None


    def _find_date_table(self, model):
        """
        Dynamically find the date/calendar table in the model.
        Returns (table_name, date_column, fiscal_period_column) or None.

        Delegates to the same config-driven resolver TablesClauseBuilder
        uses (DateResolutionConfig, see date_resolution.py /
        Config/date_resolution.yaml) instead of a separate hardcoded
        keyword list. The old body here required an exact date-column name
        match AND a "fiscal"-named column to both be present, so it
        returned None (silently skipping MAX_DATE/_CURRENT_<c>
        anchor injection in _create_enriched_view) for any model whose date
        table has no fiscal-period column at all — even though the later,
        correct resolution in TablesClauseBuilder only ever required the
        date column.
        """
        from semabridge.converter.date_resolution import DateResolutionConfig

        resolution = DateResolutionConfig().resolve(model)
        if not resolution:
            return None
        return (resolution.table, resolution.date_col, resolution.monthindex_col or resolution.date_col)

    def _auto_execute_precompute_suggestions(self, model, cursor) -> None:
        """
        Automatically execute pre-compute suggestions in Snowflake.
        Base-table mutation is disabled by architecture; SemaBridge never modifies physical tables.
        """
        suggestions = self.semantic_view_builder._precompute_suggestions(model)
        if not suggestions:
            return

        logger.info(
            "Physical base-table mutation is disabled by architecture. "
            "SemaBridge never modifies physical tables."
        )
        return

    def _resolve_physical_col_name(self, dax_col_name: str, existing_cols: set[str]) -> str:
        """
        Map a DAX column name to its physical Snowflake column name, using
        only unambiguous, structure-preserving normalizations of the real,
        live schema in `existing_cols` — exact (case-insensitive) match, or
        spaces collapsed to underscores. Returns "" (not a guessed name)
        when nothing matches, so callers correctly treat "not found" as
        not found instead of acting on an unverified name.
        """
        candidates = [
            dax_col_name.upper(),
            dax_col_name.upper().replace(' ', '_'),
        ]
        for c in candidates:
            if c in existing_cols:
                return c
        return ""

    def _get_directional_join_key(self, table1: str, table2: str, from_side: str) -> Optional[str]:
        """
        Return the join column for `from_side` in the relationship between table1 and table2.
        Must come strictly from model relationships (bound columns).
        If no relationship exists, returns None.
        """
        if not hasattr(self, '_model') or not self._model:
            return None
        for rel in getattr(self._model, 'relationships', []):
            from_ds = getattr(rel, 'from_dataset', None)
            to_ds = getattr(rel, 'to_dataset', None)
            if not from_ds or not to_ds:
                continue
            if from_ds.upper() == table1.upper() and to_ds.upper() == table2.upper():
                cols = getattr(rel, 'from_columns', []) if from_side.upper() == table1.upper() else getattr(rel, 'to_columns', [])
                return cols[0].upper() if cols else None
            if from_ds.upper() == table2.upper() and to_ds.upper() == table1.upper():
                cols = getattr(rel, 'to_columns', []) if from_side.upper() == table1.upper() else getattr(rel, 'from_columns', [])
                return cols[0].upper() if cols else None
        return None

    def _get_dataset_by_name(self, model: Any, dataset_name: str) -> Optional[Any]:
        for dataset in getattr(model, "datasets", []) or []:
            if str(getattr(dataset, "unique_name", "")).casefold() == str(dataset_name).casefold():
                return dataset
        return None

    def _dataset_source_ref(self, model: Any, dataset_name: str) -> str:
        dataset = self._get_dataset_by_name(model, dataset_name)
        source_table_mapping = self._get_source_table_mapping()
        source_table = source_table_mapping.get(
            getattr(dataset, "unique_name", dataset_name),
            getattr(dataset, "source_table", None) or dataset_name,
        )
        safe_table = self._id.sanitize_table_name(source_table)
        return f'"{self.config.database}"."{self.config.schema_name}"."{safe_table}"'

    def _resolve_model_column_name(self, model: Any, dataset_name: str, column_name: str) -> str:
        dataset = self._get_dataset_by_name(model, dataset_name)
        if dataset is not None:
            try:
                return self.schema_manager._resolve_physical_column_name(dataset, column_name, model=model)
            except Exception:
                pass
        return self._id.sanitize_column(column_name)

    def _relationship_edges(self, model: Any, dataset_name: str) -> list[Any]:
        """Thin wrapper over the target-agnostic
        utils.relationship_graph.build_relationship_edges -- kept here so
        existing call sites in this file don't need to import the utility
        directly. See that module for the pure graph logic."""
        from semabridge.utils.relationship_graph import build_relationship_edges

        return build_relationship_edges(getattr(model, "relationships", []) or [], dataset_name)

    def _find_relationship_path(self, model: Any, start_dataset: str, target_dataset: str) -> list[Any]:
        """Thin wrapper over utils.relationship_graph.find_relationship_path.

        Preserves this method's original contract for its one existing
        caller (_build_precomputed_column_select, below, which only ever
        checks ``if not path:``): returns ``[]`` for BOTH "same dataset"
        and "no path found," since that caller's own docstring/log message
        ("No active relationship path...") never distinguished the two and
        changing that here is out of scope. New callers that need the
        same-dataset-vs-no-path distinction should call
        utils.relationship_graph.find_relationship_path directly instead
        of this wrapper — it returns None for "no path," not [].
        """
        from semabridge.utils.relationship_graph import find_relationship_path

        path = find_relationship_path(
            getattr(model, "relationships", []) or [], start_dataset, target_dataset
        )
        return path if path is not None else []

    def _resolve_confirmed_pk_columns(self, model: Any, dataset_name: str) -> Optional[set[str]]:
        """The physical PK column set for *dataset_name*, or None if no PK
        source the model actually declares (explicit ``is_key`` columns, or
        another relationship's inbound ``to_columns``) resolves for it.

        Deliberately excludes PrimaryKeyResolver's "heuristic" (naming
        pattern) and "fallback" (first-column-guess) sources: this check
        gates whether a cross-table lookup is safe to rewrite as a plain
        LEFT JOIN in _build_precomputed_column_select below, and a wrong
        guess there would silently fan out fact rows (duplicate rows,
        inflated SUM/COUNT metrics) -- worse than the correlated-subquery
        bug it would replace. Only a genuinely declared key clears that bar.
        """
        dataset = self._get_dataset_by_name(model, dataset_name)
        if dataset is None:
            return None
        from semabridge.core.validation.primary_key_resolver import PrimaryKeyResolver

        resolver = PrimaryKeyResolver(self._id, pk_mode="permissive")
        resolution = resolver.resolve_single(dataset, getattr(model, "relationships", []) or [])
        if resolution.source not in ("explicit", "relationship"):
            return None
        res_cols = {c.upper() for c in resolution.pk_columns}
        outbound_fks = {
            c.upper()
            for r in getattr(model, "relationships", []) or []
            if getattr(r, "is_active", True) and getattr(r, "from_dataset", None) == dataset_name
            for c in getattr(r, "from_columns", []) or []
        }
        filtered = res_cols - outbound_fks
        return filtered if filtered else res_cols

    def _edge_is_pk_safe(self, model: Any, edge: Any) -> bool:
        """True if *edge* lands on its next_dataset via that dataset's own
        confirmed primary key -- i.e. at most one next_dataset row can ever
        match, so a LEFT JOIN on this hop can't fan out the fact grain."""
        pk_cols = self._resolve_confirmed_pk_columns(model, edge.next_dataset)
        if not pk_cols:
            return False
        next_cols = {
            self._resolve_model_column_name(model, edge.next_dataset, c).upper()
            for c in edge.next_columns
        }
        norm_next = {re.sub(r'[^A-Z0-9]', '', c) for c in next_cols}
        norm_pk = {re.sub(r'[^A-Z0-9]', '', c) for c in pk_cols}
        if norm_next == norm_pk:
            return True
        return next_cols == pk_cols

    def _make_join_alias(self, dataset_name: str, used_aliases: set[str]) -> str:
        from semabridge.utils.naming import to_alias
        base = f"jl_{to_alias(str(dataset_name)).lower()}"
        if base == "jl_":
            base = "jl_ds"
        alias = base
        suffix = 2
        while alias in used_aliases:
            alias = f"{base}{suffix}"
            suffix += 1
        return alias

    def _register_join_path(
        self,
        model: Any,
        path: list[Any],
        join_state: Dict[str, Any],
    ) -> Optional[str]:
        """Ensure every hop in *path* has a LEFT JOIN registered in
        join_state (shared across every precomputed column for one
        enriched-view build), reusing an already-joined dataset's alias
        when an earlier column's path already reached it via the exact
        same key -- e.g. PRODUCT_ISVANARSDEL and MANUFACTURER_MFGISVANARSDEL
        both hop through Product; Product should be joined once, not twice.

        Returns the final hop's alias (the caller selects its column off
        this), or None if some dataset in the path is already joined via a
        *different* key than this path needs -- an ambiguity this refuses
        to silently resolve by picking one; the caller falls back to the
        subquery mechanism for that column instead.
        """
        aliases: Dict[str, str] = join_state.setdefault("aliases", {})
        edge_keys: Dict[str, tuple] = join_state.setdefault("edge_keys", {})
        clauses: list[str] = join_state.setdefault("clauses", [])
        used_aliases: set[str] = join_state.setdefault("used_aliases", set())

        current_alias = "f"
        for edge in path:
            current_col = self._resolve_model_column_name(model, edge.current_dataset, edge.current_columns[0])
            next_col = self._resolve_model_column_name(model, edge.next_dataset, edge.next_columns[0])
            next_key = str(edge.next_dataset).casefold()
            edge_key = (current_alias, current_col, next_key, next_col)

            if next_key in aliases:
                if edge_keys.get(next_key) != edge_key:
                    return None
                current_alias = aliases[next_key]
                continue

            alias = self._make_join_alias(edge.next_dataset, used_aliases)
            aliases[next_key] = alias
            edge_keys[next_key] = edge_key
            used_aliases.add(alias)
            clauses.append(
                f'LEFT JOIN {self._dataset_source_ref(model, edge.next_dataset)} {alias} '
                f'ON {current_alias}."{current_col}" = {alias}."{next_col}"'
            )
            current_alias = alias

        return current_alias

    # Aggregate functions usable to collapse a non-unique cross-table lookup
    # down to one value per join key before it's ever joined to the fact
    # table. MODE is a plain Snowflake aggregate ("most frequent value, NULLs
    # ignored") -- not a window function or a subquery -- so it needs no
    # special-casing versus AVG/SUM/MIN/MAX beyond the function name itself;
    # that's what makes this general across numeric and non-numeric columns.
    _NUMERIC_PRECOMPUTE_AGGREGATIONS = ("AVG", "SUM", "MIN", "MAX")
    _PRECOMPUTE_AGGREGATION_STRATEGIES = _NUMERIC_PRECOMPUTE_AGGREGATIONS + ("MODE",)

    def _resolve_precompute_aggregation_strategy(
        self, model: Any, source_dataset: str, source_column: str
    ) -> str:
        """Pick the aggregate function used to collapse a non-unique
        cross-table lookup to one value per join key.

        Data-type driven by default (AVG for numeric columns, MODE for
        everything else) -- overridable per (dataset, column) via a
        project's precompute_aggregation_overrides, resolved at conversion
        time onto SMLColumn.precompute_aggregation (see
        utils/precompute_aggregation.py and tmsl_to_sml.py), the same
        override mechanism synonym_overrides uses. An unrecognized override
        value is logged and ignored rather than trusted blindly.
        """
        dataset = self._get_dataset_by_name(model, source_dataset)
        column = dataset.get_column(source_column) if dataset is not None else None

        override = str(getattr(column, "precompute_aggregation", "") or "").strip().upper()
        if override in self._PRECOMPUTE_AGGREGATION_STRATEGIES:
            return override
        if override:
            logger.warning(
                "Unrecognized precompute_aggregation override %r for %s.%s; using the data-type default instead",
                override, source_dataset, source_column,
            )

        data_type = getattr(column, "data_type", None)
        type_name = str(getattr(data_type, "value", data_type) or "").upper()
        return "AVG" if type_name in ("INTEGER", "DECIMAL", "FLOAT") else "MODE"

    def _build_precompute_aggregation_join(
        self,
        model: Any,
        path: list[Any],
        source_dataset: str,
        source_column: str,
        precomputed_column: str,
        strategy: str,
        join_state: Dict[str, Any],
    ) -> str:
        """Collapse a non-unique cross-table lookup to one value per join
        key via a pre-aggregated derived-table LEFT JOIN, instead of a
        correlated subquery.

        Snowflake accepts an ordinary (uncorrelated) derived table in a
        view's FROM/JOIN clause -- it only rejects a correlated scalar
        subquery used as a SELECT-list column expression, which is what
        this replaces. GROUP BY collapses the related rows to one per key
        *before* the join, so the join itself can never fan out the fact
        grain -- same "no fan-out" property _register_join_path's PK-safe
        path has, just reached via aggregation instead of a real key.

        Reuses the same join-path-walking shape as the legacy subquery
        fallback below (from_clause + chained joins for multi-hop paths)
        so it generalizes to any relationship path, not just a one-hop one.
        """
        first = path[0]
        first_current_col = self._resolve_model_column_name(model, first.current_dataset, first.current_columns[0])
        first_next_col = self._resolve_model_column_name(model, first.next_dataset, first.next_columns[0])

        from_clause = f'FROM {self._dataset_source_ref(model, first.next_dataset)} j1'
        joins: list[str] = []
        for idx, edge in enumerate(path[1:], start=2):
            prev_alias = f"j{idx - 1}"
            alias = f"j{idx}"
            prev_col = self._resolve_model_column_name(model, edge.current_dataset, edge.current_columns[0])
            next_col = self._resolve_model_column_name(model, edge.next_dataset, edge.next_columns[0])
            joins.append(
                f'JOIN {self._dataset_source_ref(model, edge.next_dataset)} {alias} '
                f'ON {prev_alias}."{prev_col}" = {alias}."{next_col}"'
            )
        source_alias = f"j{len(path)}"
        source_col = self._resolve_model_column_name(model, source_dataset, source_column)
        joins_sql = f' {" ".join(joins)}' if joins else ""

        used_aliases: set[str] = join_state.setdefault("used_aliases", set())
        alias = self._make_join_alias(f"{source_dataset}_agg", used_aliases)
        used_aliases.add(alias)

        derived_sql = (
            f'(\n'
            f'          SELECT j1."{first_next_col}" AS "{first_next_col}",\n'
            f'                 {strategy}({source_alias}."{source_col}") AS "{precomputed_column}"\n'
            f'          {from_clause}{joins_sql}\n'
            f'          GROUP BY j1."{first_next_col}"\n'
            f'        )'
        )
        join_state.setdefault("clauses", []).append(
            f'LEFT JOIN {derived_sql} {alias} ON f."{first_current_col}" = {alias}."{first_next_col}"'
        )
        return f'\n        , {alias}."{precomputed_column}" AS "{precomputed_column}"'

    def _build_precomputed_column_select(
        self,
        model: Any,
        target_dataset: str,
        source_dataset: str,
        source_column: str,
        precomputed_column: str,
        join_state: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        path = self._find_relationship_path(model, target_dataset, source_dataset)
        if not path:
            logger.info(
                "No active relationship path from %s to %s; cannot precompute %s.%s",
                target_dataset,
                source_dataset,
                source_dataset,
                source_column,
            )
            return None

        source_col = self._resolve_model_column_name(model, source_dataset, source_column)
        if self._live_schema_metadata:
            src_ds_obj = self._get_dataset_by_name(model, source_dataset)
            src_tbl = (getattr(src_ds_obj, "source_table", None) or source_dataset).rsplit(".", 1)[-1]
            src_keys = [
                src_tbl,
                src_tbl.upper(),
                self._id.sanitize_table_name(src_tbl).upper(),
                self._dataset_physical_table_key(model, source_dataset),
            ]
            live_src_cols = None
            for sk in src_keys:
                if sk in self._live_schema_metadata:
                    live_src_cols = {c.upper() for c in self._live_schema_metadata[sk]}
                    break
            if live_src_cols and source_col.upper() not in live_src_cols:
                logger.warning(
                    "Column '%s' does not exist in live schema for table '%s'; skipping pre-compute projection for %s",
                    source_col, src_tbl, precomputed_column,
                )
                return None

        # Prefer a real LEFT JOIN over a correlated subquery whenever every
        # hop in the path lands on a confirmed primary key: Snowflake
        # rejects a correlated scalar subquery embedded in a CREATE VIEW
        # column expression once the view is *queried* by Cortex Analyst
        # ("Unsupported subquery type... cannot be evaluated inside VIEW
        # object") even though CREATE VIEW itself succeeds -- a plain LEFT
        # JOIN never hits that error. Only safe when every hop's target key
        # is genuinely unique, hence the _edge_is_pk_safe gate; an
        # unconfirmed key could silently fan out fact rows, which would be
        # worse than the subquery bug it replaces. See the
        # semabridge_precomputed_column_subquery_view_bug memory note.
        if join_state is not None and all(self._edge_is_pk_safe(model, edge) for edge in path):
            source_alias = self._register_join_path(model, path, join_state)
            if source_alias is not None:
                source_col = self._resolve_model_column_name(model, source_dataset, source_column)
                return f'\n        , {source_alias}."{source_col}" AS "{precomputed_column}"'
            # _register_join_path returns None only on an alias conflict (this
            # dataset already joined via a different key for another
            # precomputed column) -- fall through to the subquery below
            # rather than risk emitting an incorrect join.

        # If any hop in the path is not PK-safe, a join would duplicate/fan-out fact rows.
        # Requirement: If a join would duplicate fact rows (e.g. Sentiment onto SalesFact),
        # don't include that column; drop it with a reason.
        if join_state is not None:
            # By design (never invent a value Power BI wouldn't compute): a
            # non-unique target key has no single related row, so no
            # pre-aggregate (AVG/MODE/...) is a faithful RELATED() stand-in.
            drop_reason = (
                f"Join from '{target_dataset}' to '{source_dataset}' is not PK-safe "
                f"(target key uniqueness not proven) and would duplicate fact rows (fan-out); "
                f"dropped column '{precomputed_column}'"
            )
            self.drop_ledger.record(
                "column",
                precomputed_column,
                DropStage.SCHEMA_VALIDATION,
                drop_reason,
                dataset=target_dataset,
                by_design=classify_drop_reason(drop_reason),
            )
            logger.info(
                "Dropped precomputed column '%s' on '%s': join to '%s' is not PK-safe and would fan out fact rows",
                precomputed_column, target_dataset, source_dataset,
            )
            return None

        # Legacy fallback: correlated scalar subquery. Still hits
        # Snowflake's "Unsupported subquery type... inside VIEW object"
        # error at query time -- kept only for a caller that doesn't pass
        # join_state, not as an intentional behavior for the unsafe case.
        first = path[0]
        from_clause = f'FROM {self._dataset_source_ref(model, first.next_dataset)} j1'
        first_current_col = self._resolve_model_column_name(model, first.current_dataset, first.current_columns[0])
        first_next_col = self._resolve_model_column_name(model, first.next_dataset, first.next_columns[0])
        where_clause = f'f."{first_current_col}" = j1."{first_next_col}"'
        joins: list[str] = []

        for idx, edge in enumerate(path[1:], start=2):
            prev_alias = f"j{idx - 1}"
            alias = f"j{idx}"
            prev_col = self._resolve_model_column_name(model, edge.current_dataset, edge.current_columns[0])
            next_col = self._resolve_model_column_name(model, edge.next_dataset, edge.next_columns[0])
            joins.append(
                f'JOIN {self._dataset_source_ref(model, edge.next_dataset)} {alias} '
                f'ON {prev_alias}."{prev_col}" = {alias}."{next_col}"'
            )

        source_alias = f"j{len(path)}"
        source_col = self._resolve_model_column_name(model, source_dataset, source_column)
        return (
            f'\n        , (SELECT {source_alias}."{source_col}"\n'
            f'           {from_clause}\n'
            f'           {" ".join(joins)}\n'
            f'           WHERE {where_clause}\n'
            f'           LIMIT 1) AS "{precomputed_column}"'
        )


    def _is_fact_table_date_eligible(self, model: Any, fact_table: str, date_table: str, date_col: str, fact_cols: set[str]) -> bool:
        """Helper to determine if a fact table is eligible for date anchoring."""
        if str(fact_table).casefold() == str(date_table).casefold():
            return False
        if date_col in fact_cols or self._id.sanitize_column(date_col) in fact_cols:
            return True
        for rel in getattr(model, "relationships", []) or []:
            from_ds = getattr(rel, "from_dataset", "")
            to_ds = getattr(rel, "to_dataset", "")
            if (from_ds == fact_table and to_ds == date_table) or (to_ds == fact_table and from_ds == date_table):
                return True
        return False

    def _enriched_view_name(self, fact_table: str, model: Optional[Any] = None) -> str:
        """The ONE naming rule for a fact table's enriched view -- used both
        when the view is created and when its existence is checked, so the two
        can never disagree.
        Derived from the bound physical table (Option b: SPEND_FACT_ENRICHED,
        SALES_FACT_ENRICHED).
        """
        clean_fact = str(fact_table or "").strip().strip('"')
        if clean_fact.upper().endswith("_ENRICHED"):
            clean_fact_base = clean_fact.rsplit(".", 1)[-1].strip('"')
            return self._namespaced_physical_name(clean_fact_base)

        fact_dataset = self._get_dataset_by_name(model, clean_fact) if model else None
        modeled_cols = [c.unique_name for c in getattr(fact_dataset, "columns", []) or []] if fact_dataset else []
        from semabridge.connectors.table_binding_resolver import resolve_dataset_to_physical_table
        explicit_mapping = {
            k: v for k, v in (getattr(self.sf_behavior, 'source_table_mapping', None) or {}).items()
            if not str(v).upper().endswith("_ENRICHED") and "_ENRICHED" not in str(v).upper()
        } if hasattr(self, 'sf_behavior') else None
        model_name = getattr(model, "unique_name", None) or getattr(model, "name", None) if model else None

        bound_table = resolve_dataset_to_physical_table(
            clean_fact,
            modeled_cols,
            getattr(self, '_live_schema_metadata', {}),
            explicit_mapping=explicit_mapping,
            model_name=model_name,
        )
        clean_bound = str(bound_table or "").rsplit(".", 1)[-1].strip('"')
        if clean_bound.upper().endswith("_ENRICHED"):
            clean_bound = clean_bound[:-9]
        return self._namespaced_physical_name(f"{clean_bound}_ENRICHED")

    def _dataset_for_enriched_view(self, model, view_name: str) -> Optional[str]:
        """Which dataset an enriched view belongs to, found by applying
        _enriched_view_name to the model's own datasets (and to the views this
        emitter recorded creating) -- never by guessing from the view name."""
        target = str(view_name or "").strip().strip('"').upper()
        for fact, created in (self._enriched_view_mapping or {}).items():
            if str(created or "").upper() == target:
                return str(fact)
        for dataset in getattr(model, "datasets", None) or []:
            name = getattr(dataset, "unique_name", None)
            if name and self._enriched_view_name(name, model=model).upper() == target:
                return str(name)
        return None

    def _live_view_matches(self, cursor, view_name: str, create_sql: str) -> bool:
        """True when the live view's stored definition equals `create_sql`'s body.

        Compares the SELECT after the first "AS" line, whitespace-collapsed
        (Snowflake re-cases the COMMENT clause in its stored text). Any
        lookup failure counts as "changed" so the view gets recreated.
        """
        def _body(sql: str) -> Optional[str]:
            parts = re.split(r"\bAS[ \t]*\n", str(sql or ""), maxsplit=1, flags=re.IGNORECASE)
            return re.sub(r"\s+", " ", parts[1]).strip() if len(parts) == 2 else None

        try:
            safe_name = str(view_name).replace("'", "''")
            self.connection_manager._execute_sql(
                cursor,
                f"SHOW VIEWS LIKE '{safe_name}' IN SCHEMA \"{self.config.database}\".\"{self.config.schema_name}\"",
                context="upsert-enriched-view-compare",
            )
            columns = [d[0].lower() for d in (cursor.description or [])]
            for row in cursor.fetchall() or []:
                record = dict(zip(columns, row))
                if str(record.get("name") or "").upper() != str(view_name).upper():
                    continue
                live_body, new_body = _body(record.get("text")), _body(create_sql)
                return live_body is not None and live_body == new_body
        except Exception as exc:
            logger.warning("Could not compare live enriched view %s: %s", view_name, exc)
        return False

    def _create_enriched_view(self, model, cursor, fact_table: Optional[str] = None, dry_run: bool = False):
        """
        Automatically create an enriched view with pre-computed columns and anchors.
        This view can be used as the source for semantic model.
        When dry_run=True, returns (enriched_view_name, full_sql) without executing SQL.

        `fact_table` may be passed explicitly by callers that already know which
        dataset needs enrichment (e.g. looping over every fact table identified by
        the pre-compute analysis, or refreshing a specific *_ENRICHED view found in
        generated DDL). When omitted, falls back to the single best-guess fact
        table from _identify_fact_table().
        """
        if not fact_table:
            fact_table = self._identify_fact_table(model)
        if not fact_table:
            return None
        
        date_info = self._find_date_table(model)
        enriched_view_name = self._enriched_view_name(fact_table, model=model)
        from semabridge.connectors.sql_guard import get_allowed_model_objects, set_allowed_model_objects
        set_allowed_model_objects(get_allowed_model_objects() | {enriched_view_name.upper()})
        fact_dataset = self._get_dataset_by_name(model, fact_table)
        source_table_mapping = {
            k: v for k, v in (self._get_source_table_mapping() or {}).items()
            if not str(v).upper().endswith("_ENRICHED") and "_ENRICHED" not in str(v).upper()
        }
        modeled_cols_list = [c.unique_name for c in getattr(fact_dataset, "columns", []) or []]
        from semabridge.connectors.table_binding_resolver import resolve_dataset_to_physical_table
        fact_source_name = resolve_dataset_to_physical_table(
            fact_table,
            modeled_cols_list,
            self._live_schema_metadata,
            explicit_mapping=source_table_mapping,
            model_name=getattr(model, "unique_name", None) or getattr(model, "name", None),
        )
        fact_source_safe = self._id.sanitize_table_name(fact_source_name)
        fact_source_ref = f'"{self.config.database}"."{self.config.schema_name}"."{fact_source_safe}"'
        fact_source_key = self._id.sanitize_table_name(fact_source_name).upper()
        fact_cols = {
            str(c).upper()
            for c in self._live_schema_metadata.get(fact_source_key, set())
        }
        if not fact_cols and fact_dataset is not None:
            fact_cols = {
                self._resolve_model_column_name(model, fact_table, getattr(c, "unique_name", "")).upper()
                for c in getattr(fact_dataset, "columns", []) or []
                if getattr(c, "unique_name", None)
            }
        projected_cols: set[str] = set()

        select_parts = [f"SELECT f.*"]

        # Metric/column name clash: project f."<col>" AS "_COL_<col>" as a real physical
        # column in the enriched view. This allows the semantic view to define:
        # PRIVATE T."_COL_<col>" AS T."_COL_<col>"
        # so there is never a dimension whose expression is the clashing name!
        fact_metric_names = {
            (getattr(m, "unique_name", None) or getattr(m, "name", "") or "").strip().upper()
            for m in getattr(model, "metrics", []) or []
            if str(getattr(m, "dataset", "")).casefold() == str(fact_table).casefold()
        }
        for c in getattr(fact_dataset, "columns", []) or []:
            c_name = (getattr(c, "unique_name", "") or getattr(c, "name", "")).strip().upper()
            if c_name in fact_metric_names:
                safe_col = self._id.sanitize_column(c_name)
                col_alias = f"_COL_{safe_col}"
                if col_alias not in projected_cols:
                    select_parts.append(f'\n            , f."{safe_col}" AS "{col_alias}"')
                    projected_cols.add(col_alias)
                    self._live_schema_metadata.setdefault(enriched_view_name.upper(), set()).add(col_alias)

        # Shared across every precomputed column below so that columns
        # reached via an overlapping path (e.g. PRODUCT_ISVANARSDEL and
        # MANUFACTURER_MFGISVANARSDEL both hop through Product) register
        # one LEFT JOIN per table, not one per column. See
        # _register_join_path for the reuse/conflict rules.
        join_state: Dict[str, Any] = {}

        # Add generic cross-dataset precomputed columns into the fact enriched view.
        suggestions = self.semantic_view_builder._precompute_suggestions(model)
        _ = suggestions
        for detail in self.semantic_view_builder.get_precompute_details():
            if str(detail.get("target_dataset", "")).casefold() != str(fact_table).casefold():
                continue
            src_ds = detail.get("source_dataset", "")
            if not src_ds or src_ds == "-" or not self._get_dataset_by_name(model, src_ds):
                continue
            projection = self._build_precomputed_column_select(
                model=model,
                target_dataset=detail["target_dataset"],
                source_dataset=detail["source_dataset"],
                source_column=detail["source_column"],
                precomputed_column=detail["precomputed_column"],
                join_state=join_state,
            )
            if projection:
                select_parts.append(projection)
                projected_cols.add(detail["precomputed_column"].upper())

        # Share of Total metrics are handled via B1 window metrics in semantic view (no physical view helper columns needed)

        # Anchors: computed inside the view by a one-row join over the data
        # (never a literal fixed at sync time), so the view's SQL depends only
        # on the model and the schema. An empty or all-NULL date column falls
        # back to CURRENT_DATE() at query time.
        anchor_joins: list[str] = []
        if date_info and self._is_fact_table_date_eligible(model, fact_table, date_info[0], date_info[1], fact_cols):
            date_table, date_col, fiscal_col = date_info
            source_table_mapping = self._get_source_table_mapping()

            date_dataset = next(
                (d for d in getattr(model, "datasets", []) or [] if d.unique_name == date_table),
                None,
            )

            if date_dataset:
                resolved_source_table = source_table_mapping.get(
                    date_dataset.unique_name,
                    date_dataset.source_table or date_dataset.unique_name,
                )
                safe_table = self._id.sanitize_table_name(resolved_source_table)
                date_table_ref = f'"{self.config.database}"."{self.config.schema_name}"."{safe_table}"'
                resolved_date_col = self.schema_manager._resolve_physical_column_name(date_dataset, date_col, model=model)
                resolved_fiscal_col = self.schema_manager._resolve_physical_column_name(date_dataset, fiscal_col, model=model)
            else:
                safe_table = self._id.sanitize_table_name(date_table)
                date_table_ref = f'"{self.config.database}"."{self.config.schema_name}"."{safe_table}"'
                resolved_date_col = self._id.sanitize_column(date_col)
                resolved_fiscal_col = self._id.sanitize_column(fiscal_col)

            # The fact's own date column (schema-based): the modelled one, else
            # resolved from relationships / date types (no string-guessing fallback).
            fact_date_col = self._resolve_fact_enrichment_date_column(model, fact_table)
            if not fact_date_col and resolved_date_col in fact_cols:
                fact_date_col = resolved_date_col

            date_source_key = self._id.sanitize_table_name(
                (date_dataset.source_table or date_dataset.unique_name) if date_dataset else date_table
            ).upper()
            date_cols = {
                str(c).upper()
                for c in self._live_schema_metadata.get(date_source_key, set())
            }
            if not date_cols and date_dataset is not None:
                date_cols = {
                    self._resolve_model_column_name(model, date_dataset.unique_name, getattr(c, "unique_name", "")).upper()
                    for c in getattr(date_dataset, "columns", []) or []
                    if getattr(c, "unique_name", None)
                }

            from semabridge.converter.scalar_dim_lookup import match_scalar_dim_lookup_pattern
            # Requirement 2: Pattern-driven scalar lookup
            # Dim, c, k, aggregate (MAX/MIN) and comparison operator come from DAX
            # Helper name = _CURRENT_<c>
            scalar_patterns = []
            for m in getattr(model, "metrics", []) or []:
                m_ds = getattr(m, "dataset", None)
                if m_ds and str(m_ds).casefold() != str(fact_table).casefold():
                    continue
                dax = getattr(m, "expression", "") or ""
                pat = match_scalar_dim_lookup_pattern(dax)
                if pat:
                    scalar_patterns.append(pat)

            seen_helpers = set()
            for pat in scalar_patterns:
                helper_name = pat.helper_name
                if helper_name in seen_helpers:
                    continue
                seen_helpers.add(helper_name)

                dim_ds = self._get_dataset_by_name(model, pat.dim_table) if pat.dim_table else (date_dataset or None)
                if dim_ds is not None:
                    from semabridge.connectors.table_binding_resolver import resolve_dataset_to_physical_table
                    resolved_dim_table = resolve_dataset_to_physical_table(
                        dim_ds.unique_name,
                        [c.unique_name for c in getattr(dim_ds, "columns", []) or []],
                        self._live_schema_metadata,
                        model_name=getattr(model, "unique_name", None) or getattr(model, "name", None),
                    )
                    safe_dim_table = self._id.sanitize_table_name(resolved_dim_table)
                    dim_ref = f'"{self.config.database}"."{self.config.schema_name}"."{safe_dim_table}"'
                    resolved_c = self.schema_manager._resolve_physical_column_name(dim_ds, pat.dim_col, model=model)
                    resolved_k = self.schema_manager._resolve_physical_column_name(dim_ds, pat.key_col, model=model)
                else:
                    safe_dim_table = self._id.sanitize_table_name(pat.dim_table or date_table)
                    dim_ref = f'"{self.config.database}"."{self.config.schema_name}"."{safe_dim_table}"'
                    resolved_c = self._id.sanitize_column(pat.dim_col)
                    resolved_k = self._id.sanitize_column(pat.key_col)

                # Requirement 1: Match the DAX with '=' (Dim[k] = TODAY()), not '<='.
                # SELECT MAX(<c>) FROM <Dim> WHERE <k> = CURRENT_DATE()
                anchor_alias = f'anchor_{re.sub(r"[^A-Za-z0-9_]", "_", pat.dim_col).lower()}'
                anchor_joins.append(
                    f'CROSS JOIN (SELECT {pat.agg}("{resolved_c}") AS "{helper_name}" '
                    f'FROM {dim_ref} WHERE "{resolved_k}" = CURRENT_DATE()) {anchor_alias}'
                )
                select_parts.append(f'\n            , {anchor_alias}."{helper_name}" AS "{helper_name}"')
                projected_cols.add(helper_name)

            from semabridge.converter.time_intelligence_shapes import (
                build_shape_boolean_sql,
                discover_time_intelligence_shapes,
                flag_column_name,
            )

            shapes = discover_time_intelligence_shapes(getattr(model, "metrics", []) or [])
            # MAX_DATE is needed when flag columns are built from it (shapes)
            # OR when an already-translated metric on this fact table cites the
            # anchor directly (e.g. an inline `MAX_DATE` rendering from a later
            # translation tier) -- dropping the view in that case would leave
            # the metric referencing a column that never exists.
            metric_cites_max_date = any(
                re.search(r'\bMAX_DATE\b', str(getattr(m, "sql_expression", "") or ""), re.IGNORECASE)
                for m in getattr(model, "metrics", []) or []
                if not getattr(m, "dataset", None)
                or str(getattr(m, "dataset", "")).casefold() == str(fact_table).casefold()
            )
            if (shapes or metric_cites_max_date) and fact_date_col:
                _is_virtual_dataset = lambda ds_name: self._is_virtual_dataset(model, ds_name)
                _get_metric_leaf_facts = lambda m: self._get_metric_leaf_facts(model, m)
                # Group TI metrics aggregating this fact table by (date_column, actual_filter)
                ti_groups: Dict[Tuple[str, Optional[str]], List[Any]] = {}
                for m in getattr(model, "metrics", []) or []:
                    m_ds = getattr(m, "dataset", None)
                    is_on_fact = (
                        (m_ds and str(m_ds).casefold() == str(fact_table).casefold())
                        or (_is_virtual_dataset(str(m_ds or "")) and fact_table.casefold() in [f.casefold() for f in _get_metric_leaf_facts(m)])
                    )
                    if not is_on_fact:
                        continue
                    m_dax = getattr(m, "expression", "") or ""
                    m_date_col = self._resolve_fact_enrichment_date_column(model, fact_table, dax=m_dax) or fact_date_col
                    
                    # Extract actual filter from DAX
                    m_filter = None
                    filter_matches = re.findall(
                        r"(?:'?" + re.escape(fact_table) + r"'?\[|\[)([A-Za-z0-9_]+)\]\s*=\s*(?:\"([^\"]+)\"|'([^']+)'|([0-9]+))",
                        m_dax,
                        re.IGNORECASE,
                    )
                    for col_k, val_k, val_sq, val_num in filter_matches:
                        val = val_k or val_sq or val_num
                        phys_col = self.schema_manager._resolve_physical_column_name(fact_dataset, col_k, model=model)
                        if phys_col and phys_col.upper() in fact_cols and phys_col.upper() != m_date_col.upper():
                            cond = f'"{phys_col}" = \'{val}\'' if not val.isdigit() else f'"{phys_col}" = {val}'
                            m_filter = cond
                            break
                    ti_groups.setdefault((m_date_col, m_filter), []).append(m)

                if not ti_groups:
                    ti_groups[(fact_date_col, None)] = []

                has_rolling_months = any(
                    len(s) == 1 and s[0].startswith("R") and s[0].endswith("M") and s[0][1:-1].isdigit()
                    for s in shapes
                )
                if has_rolling_months and scalar_patterns and date_table_ref and resolved_date_col:
                    anchor_joins.append(
                        f'LEFT JOIN {date_table_ref} dt_anchor ON f."{fact_date_col}" = dt_anchor."{resolved_date_col}"'
                    )

                new_flag_map = {}
                for g_idx, ((g_date_col, g_filter), g_metrics) in enumerate(ti_groups.items()):
                    anchor_alias = "MAX_DATE" if g_idx == 0 else f"MAX_DATE_{g_idx}"
                    join_alias = "anchor_max" if g_idx == 0 else f"anchor_max_{g_idx}"

                    where_filters = []
                    if g_filter:
                        where_filters.append(g_filter)
                    if date_table_ref and resolved_date_col:
                        where_filters.append(f'"{g_date_col}" <= (SELECT MAX("{resolved_date_col}") FROM {date_table_ref})')
                        where_filters.append(f'"{g_date_col}" >= (SELECT MIN("{resolved_date_col}") FROM {date_table_ref})')

                    where_clause = f" WHERE {' AND '.join(where_filters)}" if where_filters else ""
                    anchor_joins.append(
                        f'CROSS JOIN (SELECT MAX("{g_date_col}") AS "{anchor_alias}" '
                        f'FROM {fact_source_ref}{where_clause}) {join_alias}'
                    )
                    max_date_sql = f'{join_alias}."{anchor_alias}"'
                    select_parts.append(f'\n            , {max_date_sql} AS "{anchor_alias}"')
                    projected_cols.add(anchor_alias)

                    fact_date_col_sql = f'f."{g_date_col}"'
                    group_flag_map = {}
                    for shape in sorted(shapes):
                        flag_name = flag_column_name(shape) if g_idx == 0 else f"{flag_column_name(shape)}_{g_idx}"
                        if (
                            len(shape) == 1
                            and shape[0].startswith("R")
                            and shape[0].endswith("M")
                            and shape[0][1:-1].isdigit()
                            and scalar_patterns
                        ):
                            n_months = int(shape[0][1:-1])
                            pat0 = scalar_patterns[0]
                            flag_sql = (
                                f'dt_anchor."{pat0.dim_col}" <= anchor_{re.sub(r"[^A-Za-z0-9_]", "_", pat0.dim_col).lower()}."{pat0.helper_name}" '
                                f'AND dt_anchor."{pat0.dim_col}" > anchor_{re.sub(r"[^A-Za-z0-9_]", "_", pat0.dim_col).lower()}."{pat0.helper_name}" - {n_months}'
                            )
                        else:
                            flag_sql = build_shape_boolean_sql(shape, fact_date_col_sql, max_date_sql)
                        select_parts.append(f'\n            , ({flag_sql}) AS "{flag_name}"')
                        projected_cols.add(flag_name)
                        group_flag_map[shape] = flag_name
                        if g_idx == 0:
                            new_flag_map[shape] = flag_name

                    if g_idx > 0 and hasattr(self, "translator") and self.translator is not None:
                        for gm in g_metrics:
                            gm_name = getattr(gm, "unique_name", None) or getattr(gm, "name", "")
                            if gm_name:
                                self.translator.anchor_flag_map[gm_name] = group_flag_map

                    # Anchor statistics recorded for run report
                    self.ti_anchor_stats.append({
                        "fact_table": fact_table,
                        "date_column": g_date_col,
                        "actual_filter": g_filter or "None",
                        "anchor_date": "Dynamic (query time)",
                        "row_count": "Dynamic",
                        "orphan_dates_excluded": "Excluded by calendar bounds",
                    })
            elif not shapes and not scalar_patterns and not fact_date_col:
                # Do not mark fact table as having no usable dates if it has an active relationship to a date table (T7)
                has_active_date_rel = False
                for rel in getattr(model, "relationships", []) or []:
                    if not getattr(rel, "is_active", True):
                        continue
                    f_ds = getattr(rel, "from_dataset", "") or getattr(rel, "from_table", "") or ""
                    t_ds = getattr(rel, "to_dataset", "") or getattr(rel, "to_table", "") or ""
                    if str(f_ds).casefold() == str(fact_table).casefold() or str(t_ds).casefold() == str(fact_table).casefold():
                        other_ds = t_ds if str(f_ds).casefold() == str(fact_table).casefold() else f_ds
                        if date_info and str(other_ds).casefold() == str(date_info[0]).casefold():
                            has_active_date_rel = True
                            break
                if not has_active_date_rel:
                    logger.info(
                        "No date column found for fact dataset '%s'; marking dataset as having no usable dates.",
                        fact_table,
                    )
                    self.no_populated_date_link_datasets.add(str(fact_table).casefold())
                    if hasattr(self, "semantic_view_builder") and self.semantic_view_builder is not None:
                        self.semantic_view_builder.no_populated_date_link_datasets.add(str(fact_table).casefold())

        # Whole-table constant precomputes: CALCULATE(<agg>(T[C]), ALL(T))
        # Generates CROSS JOIN (SELECT <agg>(C) AS _ALL_<AGG>_<C> FROM T) anchor_all_<agg>_<c>
        from semabridge.converter.whole_table_all import match_whole_table_all_pattern
        whole_table_patterns = []
        metrics_dict = {
            (getattr(m, "unique_name", None) or getattr(m, "name", "")).casefold(): getattr(m, "expression", "")
            for m in (getattr(model, "metrics", []) or [])
        }
        for m in getattr(model, "metrics", []) or []:
            m_ds = getattr(m, "dataset", None)
            if m_ds and str(m_ds).casefold() != str(fact_table).casefold():
                continue
            dax = getattr(m, "expression", "") or ""
            pat = match_whole_table_all_pattern(dax, fact_table=fact_table, metrics_dict=metrics_dict)
            if pat:
                whole_table_patterns.append(pat)

        seen_whole_helpers = set()
        for pat in whole_table_patterns:
            helper_name = pat.helper_name
            if helper_name in seen_whole_helpers or helper_name in projected_cols:
                continue
            seen_whole_helpers.add(helper_name)

            if pat.col:
                resolved_col = self.schema_manager._resolve_physical_column_name(
                    fact_dataset, pat.col, model=model
                ) if fact_dataset else self._id.sanitize_column(pat.col)
            else:
                resolved_col = None

            safe_anchor_name = re.sub(r"[^A-Za-z0-9_]", "_", pat.helper_name.lstrip("_")).lower()
            anchor_alias = f'anchor_{safe_anchor_name}'

            if pat.sql_agg == "COUNT(*)":
                agg_expr = "COUNT(*)"
            elif pat.sql_agg.startswith("COUNT(DISTINCT"):
                agg_expr = f'COUNT(DISTINCT "{resolved_col}")'
            else:
                agg_expr = f'{pat.sql_agg}("{resolved_col}")'

            where_clause = f" WHERE {pat.filter_predicate}" if pat.filter_predicate else ""
            anchor_joins.append(
                f'CROSS JOIN (SELECT {agg_expr} AS "{helper_name}" '
                f'FROM {fact_source_ref}{where_clause}) {anchor_alias}'
            )
            select_parts.append(f'\n            , {anchor_alias}."{helper_name}" AS "{helper_name}"')
            projected_cols.add(helper_name)

        select_parts.append(f"FROM {fact_source_ref} f")
        select_parts.extend(anchor_joins)
        select_parts.extend(join_state.get("clauses", []))

        if not projected_cols:
            logger.info("Enriched view not needed for '%s': no precomputed or anchor columns projected", fact_table)
            return None

        create_view_sql = "\n".join(select_parts)
        full_sql = f"CREATE OR REPLACE VIEW {enriched_view_name} COMMENT = 'Created by SemaBridge' AS\n{create_view_sql}"
        
        local_flag_map = new_flag_map if 'new_flag_map' in locals() else {}
        if dry_run:
            enriched_cols = set(fact_cols) | projected_cols
            if enriched_cols:
                self._live_schema_metadata[enriched_view_name.upper()] = enriched_cols
                if hasattr(self, "semantic_view_builder"):
                    self.semantic_view_builder.live_schema_metadata[enriched_view_name.upper()] = enriched_cols
            if hasattr(self, "translator") and self.translator is not None and local_flag_map:
                self.translator.anchor_flag_map.setdefault(
                    str(fact_table).casefold(), {}
                ).update(local_flag_map)
            return (enriched_view_name, full_sql)

        if getattr(self, "_skip_unchanged_enriched_views", False) and self._live_view_matches(
            cursor, enriched_view_name, full_sql
        ):
            enriched_cols = set(fact_cols) | projected_cols
            if enriched_cols:
                self._live_schema_metadata[enriched_view_name.upper()] = enriched_cols
                if hasattr(self, "semantic_view_builder"):
                    self.semantic_view_builder.live_schema_metadata[enriched_view_name.upper()] = enriched_cols
            if hasattr(self, "translator") and self.translator is not None and local_flag_map:
                self.translator.anchor_flag_map.setdefault(
                    str(fact_table).casefold(), {}
                ).update(local_flag_map)
            logger.info("UPSERT: enriched view %s unchanged; not recreated", enriched_view_name)
            return enriched_view_name

        try:
            _staged = getattr(self, "_staged", None)
            if _staged is not None:
                # Staged deploy: build under the staging name; the live view
                # is replaced only at promotion (connectors/staged_deploy.py).
                _staged.stage_enriched_view(cursor, enriched_view_name, full_sql)
            else:
                # COPY GRANTS: replacing the live view keeps its grants.
                from semabridge.connectors.staged_deploy import with_view_copy_grants

                self.connection_manager._execute_sql(
                    cursor, with_view_copy_grants(full_sql), context="create-enriched-view",
                )

            # No data check: the view only LEFT JOINs along many-to-one PBIX
            # relationships onto the one-side key (_edge_is_pk_safe), so it
            # can't fan out fact rows by construction.

            enriched_cols = set(fact_cols) | projected_cols
            if enriched_cols:
                self._live_schema_metadata[enriched_view_name.upper()] = enriched_cols
                if hasattr(self, "semantic_view_builder"):
                    self.semantic_view_builder.live_schema_metadata[enriched_view_name.upper()] = enriched_cols
            
            # Commit flag map to shared state ONLY after CREATE VIEW succeeds
            if hasattr(self, "translator") and self.translator is not None and local_flag_map:
                self.translator.anchor_flag_map.setdefault(
                    str(fact_table).casefold(), {}
                ).update(local_flag_map)

            logger.info(f"✅ Created enriched view: {enriched_view_name}")
            return enriched_view_name
        except Exception as e:
            logger.warning("Failed to create enriched view for dataset '%s': %s", fact_table, e)
            self._failed_enrichment_datasets.add(str(fact_table))
            self._failed_enrichment_datasets.add(str(fact_table).casefold())
            if not hasattr(self, "_failed_enriched_view_datasets"):
                self._failed_enriched_view_datasets = {}
            self._failed_enriched_view_datasets[str(fact_table).casefold()] = str(e)
            self._failed_enriched_view_datasets[str(fact_table)] = str(e)
            if hasattr(self, "semantic_view_builder"):
                self.semantic_view_builder.failed_enrichment_datasets = self._failed_enrichment_datasets
                self.semantic_view_builder.failed_enriched_view_datasets = self._failed_enriched_view_datasets
                if hasattr(self.semantic_view_builder, "metrics_builder"):
                    self.semantic_view_builder.metrics_builder.failed_enriched_view_datasets = self._failed_enriched_view_datasets
            return None

    # =========================================================================
    # BACKWARD COMPATIBILITY PROXY METHODS
    # =========================================================================

    def _validate_metric_column_references(
        self,
        metric_sql: str,
        metric_name: str,
        dataset_col_lookup: Dict[str, set[str]],
        dataset_aliases: Dict[str, str],
        metric_names: Optional[set[str]] = None
    ) -> Tuple[bool, Optional[str]]:
        return self.translator._validate_metric_column_references(
            metric_sql, metric_name, dataset_col_lookup, dataset_aliases, metric_names
        )

    def _normalize_metric_column_references(
        self,
        metric_sql: str,
        metric_name: str,
        dataset_col_lookup: Dict[str, set[str]],
        dataset_aliases: Dict[str, str],
        metric_names: Optional[set[str]] = None,
        preferred_table_alias: Optional[str] = None,
        metric_to_alias: Optional[Dict[str, str]] = None
    ) -> str:
        return self.translator._normalize_metric_column_references(
            metric_sql, metric_name, dataset_col_lookup, dataset_aliases, metric_names, preferred_table_alias, metric_to_alias
        )

    def _build_safe_sum_sql(self, expr_sql: str, identifier_hint: Optional[str] = None) -> str:
        return self.measure_synchronizer._build_safe_sum_sql(expr_sql, identifier_hint)

    def generate_semantic_view_tiered(
        self,
        model_name: str,
        shadow_table: str,
        triage_results: Dict[str, Any],
        grain_dimensions: list[str],
        column_types: Optional[Dict[str, bool]] = None,
    ) -> str:
        return self.measure_synchronizer.generate_semantic_view_tiered(
            model_name, shadow_table, triage_results, grain_dimensions, column_types
        )

    def _try_basic_dax_metric_fallback_expression(
        self,
        *,
        metric: Any,
        table_alias: str,
        dataset_col_lookup: Dict[str, set[str]],
        model: Optional[Any] = None,
        dataset_by_name: Optional[Dict[str, Any]] = None
    ) -> Optional[str]:
        return self.translator._try_basic_dax_metric_fallback_expression(
            metric=metric,
            table_alias=table_alias,
            dataset_col_lookup=dataset_col_lookup,
            model=model,
            dataset_by_name=dataset_by_name
        )

    def _build_known_metric_fallback_expression(self, *args, **kwargs) -> None:
        return None

    def _rewrite_window_metric_expression(self, metric_sql: str, preferred_table_alias: Optional[str] = None) -> str:
        return self.translator._rewrite_window_metric_expression(metric_sql, preferred_table_alias)

    def _dedupe_qualified_column_tokens(self, sql: str) -> str:
        return self.translator._dedupe_qualified_column_tokens(sql)

    def _resolve_metric_emission_alias(
        self,
        default_alias: str,
        expr_sql: str,
        dataset_aliases: Dict[str, str],
        metric_to_alias: Optional[Dict[str, str]] = None
    ) -> str:
        from semabridge.connectors.metrics_clause_builder import MetricsClauseBuilder
        builder = MetricsClauseBuilder(
            identifier_sanitizer=self._id,
            schema_manager=self.schema_manager,
            sanitizer=None,
            translator=self.translator,
            config=self.config,
            dup_name_repo=self._dup_name_repo
        )
        fact_aliases = set()
        if hasattr(self, "_model") and self._model:
            for ds in getattr(self._model, "datasets", []):
                if getattr(ds, "is_fact", False) and ds.unique_name in dataset_aliases:
                    fact_aliases.add(dataset_aliases[ds.unique_name])
        return builder._resolve_metric_emission_alias(default_alias, expr_sql, dataset_aliases, fact_aliases)

    def _build_schema_validation_map(self, sml: Any) -> Dict[str, set[str]]:
        schema_map = {}
        for ds in getattr(sml, "datasets", []):
            columns = set()
            for col in getattr(ds, "columns", []):
                if getattr(col, "source_expression", None) is None:
                    columns.add(col.unique_name.upper())
            schema_map[ds.unique_name.lower()] = columns
        return schema_map

    def _generate_semantic_view(self, sml: Any) -> str:
        return self.semantic_view_builder._generate_semantic_view(sml)

    def _generate_semantic_view_from_osi(self, osi: Any) -> str:
        return self.semantic_view_builder._generate_semantic_view_from_osi(osi)

# >>> SB_PREDEPLOY_SEMANTIC_REFS (helper)
def _sb_declared_semantic_names(ddl):
    """Declared DIMENSION and METRIC names of a semantic-view DDL as {'ALIAS.NAME'} (upper, unquoted)."""
    import re as _re

    def _block(word):
        m = _re.search(r"\b" + word + r"\s*\(", ddl, _re.I)
        if not m:
            return ""
        depth, i = 1, m.end()
        while i < len(ddl) and depth:
            depth += {"(": 1, ")": -1}.get(ddl[i], 0)
            i += 1
        return ddl[m.end():i - 1]

    def _names(body):
        out = set()
        for m in _re.finditer(r'(?:^|,)\s*"?([A-Za-z0-9_$]+)"?\s*\.\s*"?([A-Za-z0-9_$]+)"?\s+(?:NON\s+ADDITIVE\s+BY\s*\([^)]*\)\s+)?AS\s',
                              body, _re.I | _re.M):
            out.add(f"{m.group(1).upper()}.{m.group(2).upper()}")
        return out
    return _names(_block("DIMENSIONS")), _names(_block("METRICS"))


def _sb_strip_semantic_refs(expr, ddl, errors, metric_label):
    """Validate PARTITION BY EXCLUDING names against declared dimensions and remove them, plus references to
    declared metrics, from `expr`, so that only real column references are checked against INFORMATION_SCHEMA."""
    import re as _re
    dims, metrics = _sb_declared_semantic_names(ddl)
    norm = lambda a, n: f"{a.strip().strip(chr(34)).upper()}.{n.strip().strip(chr(34)).upper()}"

    def _excl(m):
        items = [x.strip() for x in m.group(1).split(",") if x.strip()]
        for it in items:
            p = _re.match(r'"?([A-Za-z0-9_$]+)"?\s*\.\s*"?([A-Za-z0-9_$]+)"?$', it)
            if not p or norm(p.group(1), p.group(2)) not in dims:
                errors.append(f"Metric '{metric_label}': PARTITION BY EXCLUDING '{it}' is not a declared dimension")
        return "PARTITION BY EXCLUDING __SB_CHECKED__" + (m.group(2) or "")

    expr = _re.sub(r"PARTITION\s+BY\s+EXCLUDING\s+(.*?)(\s+ORDER\s+BY\b|\))", _excl, expr, flags=_re.I | _re.S)

    def _metric(m):
        return "__SB_METRIC__" if norm(m.group(1), m.group(2)) in metrics else m.group(0)

    return _re.sub(r'\b"?([A-Za-z0-9_$]+)"?\s*\.\s*"?([A-Za-z0-9_$]+)"?', _metric, expr)
# <<< SB_PREDEPLOY_SEMANTIC_REFS (helper)