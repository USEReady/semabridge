from __future__ import annotations

import time
import uuid
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Literal, Optional
import yaml
from pydantic import Field
from semabridge.connectors.snowflake_emitter import MissingSourceTableWarning
from semabridge.core.settings import Settings, get_settings
from semabridge.core.config_loader import get_project_file_path
from semabridge.core.behavior import ConnectorBehavior
from semabridge.core.run_summary import (
    STEP_NAMES,
    RunStatus,
    RunSummary,
    StepStatus,
    create_run_summary,
)
from semabridge.core.source_format import (
    SourceFormat,
    from_fabric_tmsl,
    from_pbix_tmsl,
    from_snowflake_metadata,
)
from semabridge.intermediate.models import OSIModel
from semabridge.sml.models import SMLModel, SMLRelationship
from semabridge.repository.model_repository import ModelRepository
from semabridge.utils.logger import get_logger
from semabridge.utils.relationship_naming import generate_relationship_name
from semabridge.utils.identifiers import IdentifierSanitizer
from semabridge.core.engine.context import RunContext
from semabridge.core.engine.exceptions import (
    ConfigValidationError,
    AuthenticationError,
    ExtractionError,
    SourceFormatError,
    ConversionError,
    PersistenceError,
    DeploymentError,
)

logger = get_logger(__name__)

def _normalize_identifier_for_match(value: str) -> str:
    """Normalize identifiers so mapping overrides survive space/underscore/case differences."""
    return re.sub(r"_+", "_", re.sub(r"[^A-Z0-9]+", "_", str(value or "").upper())).strip("_")


def _apply_mapping_overrides_from_config(
    sml_model: SMLModel,
    config_path: Path,
    config_payload: Optional[Dict[str, Any]] = None,
) -> None:
    """Apply user-edited mapping overrides from config to SML names before deploy."""
    parsed: Dict[str, Any] = {}
    if isinstance(config_payload, dict) and isinstance(config_payload.get("mappings_overrides"), list):
        parsed = config_payload
    else:
        try:
            if not config_path.exists():
                return
            parsed = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            if not isinstance(parsed, dict):
                return
        except Exception as exc:
            logger.debug("Skipping mapping override load from %s: %s", config_path, exc)
            return

    raw_overrides = parsed.get("mappings_overrides")
    if not isinstance(raw_overrides, list):
        return

    target_cfg = parsed.get("target") if isinstance(parsed.get("target"), dict) else {}
    if not target_cfg:
        targets_cfg = parsed.get("targets")
        if isinstance(targets_cfg, list) and targets_cfg and isinstance(targets_cfg[0], dict):
            target_cfg = targets_cfg[0]
    target_type = str(target_cfg.get("type") or "").strip().lower()

    from semabridge.utils.identifiers import is_column_source_path, is_legacy_auto_column_name, snowflake_target_name

    overrides: Dict[str, str] = {}
    for row in raw_overrides:
        if not isinstance(row, dict):
            continue
        source_path = str(row.get("source_path") or "").strip()
        target_name = str(row.get("target_name") or "").strip()
        if target_type == "snowflake" and target_name:
            if is_column_source_path(source_path) and is_legacy_auto_column_name(
                source_path.split(".columns.", 1)[1], target_name
            ):
                # Only the old automatic name (e.g. COL_DATE): not a choice
                # the user made, so the current rule applies (DATE).
                continue
            # Columns: semantic-name rules (DATE stays DATE); metrics: to_alias.
            target_name = snowflake_target_name(target_name, source_path)
        if source_path and target_name:
            overrides[source_path] = target_name

    if not overrides:
        return

    renamed_columns = 0
    renamed_metrics = 0
    # Overrides that match nothing in this model used to be skipped silently
    # (that hid a bug where 0 of 519 saved names applied). Report them.
    unmatched_overrides: list = []

    dataset_by_name: Dict[str, Any] = {}
    for dataset in sml_model.datasets:
        dataset_by_name[str(dataset.unique_name)] = dataset

    # Build exact- and normalized-name indexes over the model's metrics once,
    # up front, instead of rescanning sml_model.metrics per override. Exact
    # matches are tried first because override source names are themselves
    # exact metric names (they were recorded from this same model), so exact
    # matching can never be ambiguous the way the lossy normalized fallback
    # can be (e.g. "Total Units YTD Var" and "Total Units YTD Var %" both
    # normalize to "TOTAL_UNITS_YTD_VAR"). The normalized index only exists
    # to survive whitespace/underscore/case drift in stale configs.
    exact_metric_index: Dict[str, Any] = {}
    normalized_metric_index: Dict[str, list] = {}
    for metric in sml_model.metrics:
        identity_strings = {
            str(getattr(metric, "unique_name", "")).strip(),
            str(getattr(metric, "label", "")).strip(),
        }
        for identity in identity_strings:
            if not identity:
                continue
            exact_metric_index.setdefault(identity.lower(), metric)
            normalized_metric_index.setdefault(_normalize_identifier_for_match(identity), []).append(metric)

    metric_overrides = [
        (source_path[len("metrics."):].strip(), target_name)
        for source_path, target_name in overrides.items()
        if source_path.startswith("metrics.")
    ]
    normalized_override_groups: Dict[str, list] = {}
    for metric_name, _target_name in metric_overrides:
        normalized_override_groups.setdefault(_normalize_identifier_for_match(metric_name), []).append(metric_name)

    for metric_name, target_name in metric_overrides:
        metric_lookup_normalized = _normalize_identifier_for_match(metric_name)

        matched_metric = exact_metric_index.get(metric_name.lower())
        if matched_metric is None:
            normalized_candidates = normalized_metric_index.get(metric_lookup_normalized) or []
            sibling_override_names = normalized_override_groups.get(metric_lookup_normalized) or []
            if len(normalized_candidates) <= 1:
                matched_metric = normalized_candidates[0] if normalized_candidates else None
            elif len(normalized_candidates) == len(sibling_override_names):
                # Multiple distinct metric names collided after sanitization.
                # Disambiguate deterministically (sorted-name pairing) instead
                # of guessing based on iteration order — the same principle
                # _resolve_unique_metric_alias/_resolve_persistent_duplicate_name
                # use elsewhere: never let a collision silently pick a winner.
                sorted_candidates = sorted(normalized_candidates, key=lambda m: str(getattr(m, "unique_name", "")))
                sorted_override_names = sorted(set(sibling_override_names))
                pairing = dict(zip(sorted_override_names, sorted_candidates))
                matched_metric = pairing.get(metric_name)
            else:
                logger.warning(
                    "Ambiguous mapping override for metric '%s': %d metric(s) share the "
                    "sanitized name '%s' but %d override(s) do; skipping this override "
                    "rather than risk misassigning it to the wrong metric.",
                    metric_name, len(normalized_candidates), metric_lookup_normalized, len(sibling_override_names),
                )

        if matched_metric is None:
            unmatched_overrides.append(f"metrics.{metric_name}")
        if matched_metric is not None and str(matched_metric.unique_name) != target_name:
            old_name = str(matched_metric.unique_name)
            if not getattr(matched_metric, "original_name", None):
                matched_metric.original_name = old_name
            matched_metric.unique_name = target_name
            matched_metric.label = target_name
            renamed_metrics += 1

            # A sibling metric's raw DAX may reference this measure by its
            # OLD name (e.g. TOTALYTD([Total Units], 'Date'[Date])). Measure
            # resolution elsewhere matches bracket references against
            # unique_name by exact (case-insensitive) string comparison —
            # it does not normalize spaces/underscores — so leaving those
            # references unrewritten breaks resolution for every metric that
            # depends on this one, the moment its name changes here.
            bracket_pattern = re.compile(rf"\[\s*{re.escape(old_name)}\s*\]", re.IGNORECASE)
            for other_metric in sml_model.metrics:
                if other_metric is matched_metric:
                    continue
                expr = getattr(other_metric, "expression", None)
                if expr and bracket_pattern.search(expr):
                    other_metric.expression = bracket_pattern.sub(f"[{target_name}]", expr)

    for source_path, target_name in overrides.items():
        if source_path.startswith("metrics."):
            continue

        if source_path.startswith("datasets.") and ".columns." in source_path:
            prefix = "datasets."
            col_sep = ".columns."
            dataset_name = source_path[len(prefix): source_path.index(col_sep)]
            column_name = source_path[source_path.index(col_sep) + len(col_sep):]
            dataset = dataset_by_name.get(dataset_name)
            if not dataset:
                unmatched_overrides.append(source_path)
                continue
            for column in dataset.columns:
                if str(column.unique_name) == column_name:
                    # Keep physical identity stable for extraction/CTAS/sample-query
                    # paths; only override semantic display/alias label.
                    if str(column.label) != target_name:
                        column.label = target_name
                        renamed_columns += 1
                    break
            else:
                unmatched_overrides.append(source_path)

    if unmatched_overrides:
        logger.warning(
            "%d of %d saved mapping override(s) matched nothing in model '%s' and were not applied "
            "(the field was renamed or removed in the source?): %s%s",
            len(unmatched_overrides), len(overrides), getattr(sml_model, "unique_name", "?"),
            ", ".join(unmatched_overrides[:10]), " ..." if len(unmatched_overrides) > 10 else "",
        )
    try:
        sml_model.unmatched_mapping_overrides = list(unmatched_overrides)  # type: ignore[attr-defined]
    except Exception as exc:
        # The run report lists unmatched overrides from this attribute.
        logger.warning("Could not record %d unmatched mapping override(s) on the model: %s",
                       len(unmatched_overrides), exc)
    if renamed_columns or renamed_metrics:
        logger.info(
            "Applied mapping overrides from config: columns=%s metrics=%s",
            renamed_columns,
            renamed_metrics,
        )

def _step1_load_config(
    self,
    config_path: Optional[Path],
    source: str,
    target: Optional[str],
    config_dict: Optional[Dict[str, Any]] = None,
) -> Settings:
    """
    Step 1: Load and validate configuration.

    - Load YAML/env configuration
    - Validate required keys
    - Validate supported connector types
    - Fail fast if validation fails
    """
    self._current_step = 1
    logger.info("Step 1: Loading and validating configuration")

    try:
        # Load settings (from .env by default)
        #
        # get_settings() is @lru_cache()'d -- a genuine process-wide
        # singleton, not a per-run object. Every mutation below
        # (object.__setattr__ on source/target/options) used to land
        # directly on that shared instance, so concurrent jobs (multi-file
        # PBIX dispatch runs up to DEFAULT_MAX_PARALLEL_MODELS=10 of these
        # in a ThreadPoolExecutor -- see sync_execution_service.py) could
        # race: one job's Step 1 rebinding config.source to its own file
        # while a sibling job's later step (e.g. deployment/snowflake.py's
        # data-backfill source_pbix_path resolution, or extraction/pbix.py
        # writing its own resolved pbix_path back onto config.source) still
        # expected to read back what IT wrote. model_copy() gives this run
        # its own private Settings instance before any of that mutation
        # happens, mirroring the same isolation engine.py's account_id
        # credential injection already does for exactly this reason.
        config = get_settings().model_copy()

        # Merge in-memory config or file config
        raw_config = config_dict or {}
        if not raw_config and config_path and Path(config_path).exists():
            try:
                raw_config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
            except Exception as raw_exc:
                logger.warning("Could not parse config at %s for project-scoped settings: %s", config_path, raw_exc)
                raw_config = {}

        # Apply project-scoped overrides from raw_config (works for both
        # config_dict and file-loaded configs so that model_name, source
        # workspace, and target schema are honoured in all call paths).
        if raw_config:
            source_cfg = raw_config.get("source") if isinstance(raw_config.get("source"), dict) else {}
            target_cfg: dict[str, Any] = {}
            raw_target = raw_config.get("target")
            targets_cfg = raw_config.get("targets")
            targets_first: dict[str, Any] = (
                targets_cfg[0] if isinstance(targets_cfg, list) and targets_cfg and isinstance(targets_cfg[0], dict) else {}
            )
            if isinstance(raw_target, dict):
                target_cfg = {**targets_first, **raw_target}  # targets[0] fills in missing fields (e.g. identity_id)
            elif not raw_target and targets_first:
                target_cfg = targets_first

            if source_cfg:
                object.__setattr__(config, "source", SimpleNamespace(**source_cfg))
                if source == "fabric":
                    source_workspace_id = str(source_cfg.get("workspace_id") or "").strip()
                    if source_workspace_id:
                        try:
                            config.fabric.workspace_id = source_workspace_id
                        except Exception:
                            # Fabric not configured in .env — extraction will use identity_id
                            pass
            if target_cfg:
                object.__setattr__(config, "target", SimpleNamespace(**target_cfg))
                if target == "snowflake":
                    # The project's configured database/schema/warehouse/role
                    # must reach every Snowflake call of this run (they were
                    # never copied here, so deploys used the .env/default
                    # schema). A per-run copy: never mutates the shared
                    # settings singleton's SnowflakeConfig.
                    from semabridge.auth.credential_builder import (
                        apply_project_snowflake_target,
                        project_snowflake_target,
                    )

                    project_target = project_snowflake_target(config)
                    if project_target:
                        config._snowflake = apply_project_snowflake_target(config.snowflake, project_target)
                if target == "fabric":
                    target_workspace_id = str(target_cfg.get("workspace_id") or "").strip()
                    if target_workspace_id:
                        try:
                            config.fabric.workspace_id = target_workspace_id
                        except Exception:
                            # Fabric not configured in .env — deployment will use identity_id
                            pass

            # We intentionally DO NOT override the semantic view name with the project name.
            # This ensures that if a project has multiple models (e.g. continent, annual),
            # they are deployed as distinct views (e.g. CONTINENT_SF, ANNUAL_SF)
            # rather than collapsing into the same project name.
            pass

            # Project-level `options:` block -- previously write-only (every
            # project-save path serializes it, e.g. core_config_impl.py,
            # project_shared.py, mappings_controller.py, but nothing here
            # ever read it back). Parsed the same way as source_cfg/target_cfg
            # above so options.load_source_data (opt-in data-backfill, see
            # connectors/schema_manager.py) is reachable as
            # context.config.options.load_source_data. Absent/non-dict
            # options -> an empty SimpleNamespace, so every getattr(...,
            # False) call site downstream defaults safely off.
            options_cfg = raw_config.get("options") if isinstance(raw_config.get("options"), dict) else {}
            object.__setattr__(config, "options", SimpleNamespace(**options_cfg))

        # Validate connector types
        if source not in self.SUPPORTED_SOURCES:
            raise ConfigValidationError(
                f"Unsupported source connector: '{source}'. "
                f"Supported: {self.SUPPORTED_SOURCES}"
            )

        if target not in self.SUPPORTED_TARGETS:
            raise ConfigValidationError(
                f"Unsupported target connector: '{target}'. "
                f"Supported: {self.SUPPORTED_TARGETS - {None}}"
            )

        self._record_step(1, StepStatus.SUCCESS, "Configuration validated")
        return config

    except Exception as e:
        self._record_step(1, StepStatus.FAILED, str(e))
        raise ConfigValidationError(f"Configuration validation failed: {e}") from e

def extract_project_target_fields(
    config: Any,
    config_dict: Optional[Dict[str, Any]] = None,
    account_id: Optional[str] = None,
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """Extract (account_id, warehouse, database, schema) from project config/settings."""
    cfg_d = config_dict if isinstance(config_dict, dict) else {}
    source_cfg = cfg_d.get("source") if isinstance(cfg_d.get("source"), dict) else {}
    target_cfg = cfg_d.get("target") if isinstance(cfg_d.get("target"), dict) else {}
    targets = cfg_d.get("targets") if isinstance(cfg_d.get("targets"), list) else []
    first_target = targets[0] if targets and isinstance(targets[0], dict) else {}
    sf_dict = cfg_d.get("snowflake") if isinstance(cfg_d.get("snowflake"), dict) else {}

    resolved_account_id = (
        str(
            account_id
            or cfg_d.get("account_id")
            or source_cfg.get("identity_id")
            or source_cfg.get("account_id")
            or target_cfg.get("identity_id")
            or target_cfg.get("account_id")
            or first_target.get("identity_id")
            or first_target.get("account_id")
            or ""
        ).strip()
        or None
    )

    sf_cfg = getattr(config, "snowflake", None)
    warehouse = (
        str(
            target_cfg.get("warehouse")
            or first_target.get("warehouse")
            or sf_dict.get("warehouse")
            or getattr(sf_cfg, "warehouse", None)
            or ""
        ).strip()
        or None
    )
    database = (
        str(
            target_cfg.get("database")
            or first_target.get("database")
            or sf_dict.get("database")
            or getattr(sf_cfg, "database", None)
            or ""
        ).strip()
        or None
    )
    schema = (
        str(
            target_cfg.get("schema")
            or target_cfg.get("schema_name")
            or first_target.get("schema")
            or first_target.get("schema_name")
            or sf_dict.get("schema")
            or sf_dict.get("schema_name")
            or getattr(sf_cfg, "schema_name", None)
            or ""
        ).strip()
        or None
    )
    return resolved_account_id, warehouse, database, schema


def _step2_init_identifiers(
    self,
    config: Settings,
    source: str,
    target: Optional[str],
    requested_project_id: Optional[str],
    project_name: Optional[str],
    dataset_id: Optional[str],
    config_path: Optional[Path] = None,
    sync_mode: str = "copy",
    config_dict: Optional[Dict[str, Any]] = None,
    resolved_display_name: Optional[str] = None,
    account_id: Optional[str] = None,
) -> RunContext:
    """
    Step 2: Initialize identifiers.

    - Generate unique project_id
    - Generate unique run_id
    - Create at the very start and propagate through all stages
    """
    self._current_step = 2
    logger.info("Step 2: Initializing identifiers")
    sync_mode = str(sync_mode or "copy").strip().lower()
    if sync_mode not in {"copy", "upsert"}:
        sync_mode = "copy"

    # Determine project_id
    if requested_project_id:
        project_id = str(requested_project_id).strip()
    elif dataset_id:
        # For Fabric source, use dataset_id as project_id
        project_id = dataset_id
    elif project_name:
        project_id = project_name
    else:
        project_id = config.model.name

    # Behavior loading logic (matches ExecutionConfig)
    behavior = ConnectorBehavior()
    if hasattr(config, "behavior"):
        behavior = config.behavior
    elif config_path:
        # config_path provided — look for behavior.yaml alongside the config
        # file, or fall back to the CWD behavior.yaml.
        candidate_dirs = [config_path.parent, Path("config"), Path(".")]
        for d in candidate_dirs:
            behavior_candidate = d / "behavior.yaml"
            if behavior_candidate.exists():
                try:
                    behavior = ConnectorBehavior.from_yaml(behavior_candidate)
                except Exception as _be:
                    logger.warning(
                        f"behavior.yaml at '{behavior_candidate}' could not be "
                        f"parsed, using defaults: {_be}"
                    )
                break
    else:
        # Last resort: try behavior.yaml in the current working directory.
        # This covers the API codepath where config is a Settings instance
        # that predates the .behavior property.
        cwd_behavior = get_project_file_path("behavior.yaml")
        if cwd_behavior.exists():
            try:
                behavior = ConnectorBehavior.from_yaml(cwd_behavior)
            except Exception as _be:
                logger.warning(
                    f"behavior.yaml could not be parsed, using defaults: {_be}"
                )

    # Per-project demo_mode opt-in from this run's own config_dict (project
    # YAML). `behavior` above may be `config.behavior` — a reference into
    # the process-wide @lru_cache'd Settings singleton — so we must NEVER
    # mutate it in place (that would leak one project's demo_mode across
    # every other run sharing that cached instance, including concurrent
    # runs under the parallel-model ThreadPoolExecutor). Instead, only ever
    # override on a deep copy scoped to this run's own context.
    if config_dict:
        raw_behavior = config_dict.get("behavior") if isinstance(config_dict.get("behavior"), dict) else {}
        raw_features = raw_behavior.get("features") if isinstance(raw_behavior.get("features"), dict) else {}
        if "demo_mode" in raw_features:
            behavior = behavior.model_copy(deep=True)
            behavior.features.demo_mode = bool(raw_features["demo_mode"])

    # Generate unique run_id
    run_id = str(uuid.uuid4())

    meta_cfg = (
        config_dict.get("project_metadata")
        if isinstance(config_dict, dict) and isinstance(config_dict.get("project_metadata"), dict)
        else {}
    )
    resolved_project_name = (
        str(
            meta_cfg.get("name")
            or (config_dict.get("name") if isinstance(config_dict, dict) else None)
            or (config_dict.get("project_name") if isinstance(config_dict, dict) else None)
            or (config_dict.get("display_name") if isinstance(config_dict, dict) else None)
            or project_name
            or project_id
        ).strip()
        or project_id
    )
    proj_account_id, proj_warehouse, proj_database, proj_schema = extract_project_target_fields(
        config, config_dict, account_id
    )

    context = RunContext(
        project_id=project_id,
        run_id=run_id,
        config=config,
        start_time=time.time(),
        source_type=source,
        target_type=target,
        behavior=behavior,
        sync_mode=sync_mode,
        account_id=proj_account_id,
        project_name=resolved_project_name,
        # A batch-resolved display name (sync_execution_service) doubles as
        # the view-name override for Fabric jobs; PBIX jobs consume it via
        # resolved_pbix_display_name instead (conversion/pbix.py).
        semantic_view_name_override=(
            getattr(config, "_semantic_view_name_override", None)
            or (resolved_display_name if source == "fabric" else None)
        ),
        resolved_pbix_display_name=resolved_display_name,
        confirm_view_takeover=bool(
            (isinstance(config_dict, dict) and (config_dict.get("confirm_view_takeover") or config_dict.get("takeover_confirmed")))
            or getattr(getattr(config, "options", None), "confirm_view_takeover", False)
        ),
    )

    # Register the project + run row in the DB immediately.
    # source_artifacts (step 7) has a FK -> runs.run_id -> projects.project_id,
    # so both parent rows must exist before any artifact INSERT happens.
    try:
        workspace_id = ""
        if source == "fabric":
            try:
                workspace_id = config.fabric.workspace_id
            except Exception as exc:
                logger.debug("Could not read fabric.workspace_id from config: %s", exc)
        elif source in ("pbix", "local"):
            workspace_id = "local"

        self.db_manager.ensure_project(
            project_id=project_id,
            name=resolved_project_name,
            workspace_id=workspace_id,
            adapter=source,
            account_id=proj_account_id,
            warehouse=proj_warehouse,
            database=proj_database,
            schema=proj_schema,
            preserve_name=True,
        )
        self.db_manager.record_run_start(
            run_id=run_id,
            project_id=project_id,
            source_type=source,
            target_type=target,
            sync_mode=sync_mode,
        )
        logger.debug("Run %s registered in DB", run_id[:8])
    except Exception as _reg_err:
        # Non-fatal here — step 7 will also call ensure_project.
        # Log at warning so it is visible but does not abort the pipeline.
        logger.warning(
            "Could not pre-register run %s in DB: %s", run_id[:8], _reg_err
        )

    logger.info(f"Identifiers: project_id={project_id}, run_id={run_id}")
    self._record_step(2, StepStatus.SUCCESS, f"run_id={run_id[:8]}...")

    return context
