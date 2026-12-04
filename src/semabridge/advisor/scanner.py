"""Live workspace scanner and multi-model batch sync orchestrator for dev."""

from __future__ import annotations

import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import httpx

from semabridge.advisor.models import (
    AdvisorScanRequest,
    BatchSyncItemResult,
    BatchSyncRequest,
    BatchSyncResult,
    WorkspaceAssessment,
)
from semabridge.advisor.readiness import (
    analyze_workspace,
    normalize_identifier,
    parse_semantic_view_metrics,
)
from semabridge.advisor.store import advisor_store

logger = logging.getLogger(__name__)


def _quote_ident(ident: str) -> str:
    return '"' + str(ident).replace('"', '""') + '"'


def _build_fabric_extractor(workspace_id: str, access_token: str):
    from semabridge.connectors.fabric_extractor import FabricExtractor
    from semabridge.core.settings import FabricConfig, get_settings

    try:
        base = get_settings().fabric
        cfg = base.model_copy(update={"workspace_id": workspace_id})
    except Exception:
        cfg = FabricConfig(
            tenant_id="00000000-0000-0000-0000-000000000000",
            client_id="00000000-0000-0000-0000-000000000000",
            workspace_id=workspace_id,
        )
    return FabricExtractor(cfg, access_token=access_token)


def _fetch_fabric_usage_signals(
    workspace_id: str,
    access_token: str,
    models: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Best-effort usage/refresh signals from Power BI REST APIs.

    Falls back gracefully when tenant admin Activity API permissions are absent.
    """
    signals: Dict[str, Dict[str, Any]] = {}
    headers = {"Authorization": f"Bearer {access_token}"}

    # 1. Try listing reports in the workspace to count report bindings per dataset
    report_counts: Dict[str, int] = {}
    try:
        resp = httpx.get(
            f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/reports",
            headers=headers,
            timeout=12.0,
        )
        if resp.status_code == 200:
            for rep in resp.json().get("value", []):
                ds_id = str(rep.get("datasetId") or "").strip()
                if ds_id:
                    report_counts[ds_id] = report_counts.get(ds_id, 0) + 1
    except Exception as exc:
        logger.debug("Power BI workspace reports lookup skipped: %s", exc)

    # 2. Try reading last refresh timestamp for each dataset in parallel (lightweight top=1)
    last_refreshes: Dict[str, str] = {}
    ds_ids = [str(m.get("id") or "") for m in models if m.get("id")]
    if ds_ids:
        with httpx.Client(headers=headers, timeout=4.0) as client:
            def _fetch_refresh(ds_id: str) -> Tuple[str, str]:
                try:
                    r = client.get(
                        f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/datasets/{ds_id}/refreshes?$top=1"
                    )
                    if r.status_code == 200:
                        vals = r.json().get("value", [])
                        if vals:
                            end_t = vals[0].get("endTime") or vals[0].get("startTime") or ""
                            if end_t:
                                return ds_id, str(end_t)[:10]
                except Exception:
                    pass
                return ds_id, "Unknown"

            with ThreadPoolExecutor(max_workers=min(8, len(ds_ids))) as pool:
                for ds_id, dt in pool.map(_fetch_refresh, ds_ids):
                    last_refreshes[ds_id] = dt

    for m in models:
        ds_id = str(m.get("id") or "")
        rep_cnt = report_counts.get(ds_id, 0)
        signals[ds_id] = {
            "views_window": rep_cnt * 100,
            "users_window": rep_cnt * 10,
            "last_viewed": last_refreshes.get(ds_id, "Unknown"),
            "usage_source": "fabric_reports_and_refresh" if rep_cnt > 0 else "metadata_heuristic",
        }
    return signals


def _build_candidate_view_names(model_names: List[str]) -> Set[str]:
    """Build normalized candidate Snowflake semantic view names for a list of models."""
    candidates: Set[str] = set()
    for name in model_names:
        norm = normalize_identifier(name)
        if not norm:
            continue
        candidates.add(norm)
        candidates.add(f"{norm}_SEMANTIC_VIEW")
        candidates.add(f"{norm}_SEMANTIC")
        alnum = re.sub(r"[^A-Za-z0-9_]", "", name.replace(" ", "_")).upper()
        if alnum:
            candidates.add(alnum)
            candidates.add(f"{alnum}_SEMANTIC")
            candidates.add(f"{alnum}_SEMANTIC_VIEW")
    return candidates


def _introspect_snowflake_target(
    *,
    database: str,
    schema: str,
    warehouse: Optional[str] = None,
    identity_id: Optional[str] = None,
    candidate_view_names: Optional[Set[str]] = None,
) -> Tuple[Dict[str, Set[str]], Dict[str, Dict[str, str]], List[str]]:
    """Introspect live Snowflake tables/columns and deployed semantic views."""
    from semabridge.api.services.core_discovery_impl import _get_snowflake_extractor

    warnings: List[str] = []
    schema_columns: Dict[str, Set[str]] = {}
    semantic_views: Dict[str, Dict[str, str]] = {}

    extractor = _get_snowflake_extractor(identity_id=identity_id)
    if database:
        extractor.config = extractor.config.model_copy(
            update={
                "database": database,
                "schema_name": schema,
                **({"warehouse": warehouse} if warehouse else {}),
            }
        )

    db_q = _quote_ident(database.upper())
    sch_q = _quote_ident(schema.upper())

    with extractor.connection() as conn:
        cur = conn.cursor()
        try:
            # Warehouse-free metadata command: returns all table/view columns in schema
            cur.execute(f"SHOW COLUMNS IN SCHEMA {db_q}.{sch_q}")
            col_names = [d[0].lower() for d in (cur.description or [])]
            tbl_idx = col_names.index("table_name") if "table_name" in col_names else 0
            col_idx = col_names.index("column_name") if "column_name" in col_names else 2
            for row in cur.fetchall():
                t_name = str(row[tbl_idx] or "").upper()
                c_name = str(row[col_idx] or "").upper()
                if t_name and c_name:
                    schema_columns.setdefault(t_name, set()).add(c_name)
        except Exception as exc:
            warnings.append(f"Snowflake SHOW COLUMNS failed: {exc}")
            logger.warning("Snowflake SHOW COLUMNS failed for %s.%s: %s", database, schema, exc)

        try:
            cur.execute(f"SHOW SEMANTIC VIEWS IN SCHEMA {db_q}.{sch_q}")
            v_cols = [d[0].lower() for d in (cur.description or [])]
            name_idx = v_cols.index("name") if "name" in v_cols else 1
            view_names = [str(r[name_idx]).upper() for r in cur.fetchall() if r[name_idx]]
            for v_name in view_names:
                metrics_map: Dict[str, str] = {}
                should_fetch_ddl = (
                    candidate_view_names is None
                    or v_name in candidate_view_names
                    or normalize_identifier(v_name) in candidate_view_names
                )
                if should_fetch_ddl:
                    try:
                        cur.execute(
                            f"SELECT GET_DDL('SEMANTIC VIEW', '{database.upper()}.{schema.upper()}.{v_name}')"
                        )
                        ddl_row = cur.fetchone()
                        if ddl_row and ddl_row[0]:
                            metrics_map = parse_semantic_view_metrics(str(ddl_row[0]))
                    except Exception as ddl_exc:
                        logger.debug("GET_DDL skipped for semantic view %s: %s", v_name, ddl_exc)
                semantic_views[v_name] = metrics_map
        except Exception as exc:
            warnings.append(f"Snowflake SHOW SEMANTIC VIEWS skipped: {exc}")
            logger.debug("SHOW SEMANTIC VIEWS failed for %s.%s: %s", database, schema, exc)
        finally:
            cur.close()

    return schema_columns, semantic_views, warnings


def _load_existing_projects_index() -> Dict[str, str]:
    """Map lowercased model name / dataset_id -> existing SemaBridge project_id."""
    index: Dict[str, str] = {}
    try:
        from semabridge.api.services.project_config_store import list_project_configs

        for proj in list_project_configs() or []:
            pid = str(proj.get("id") or proj.get("project_id") or "")
            if not pid:
                continue
            pname = str(proj.get("name") or "").strip().lower()
            if pname:
                index[pname] = pid
            cfg = proj.get("config") if isinstance(proj.get("config"), dict) else {}
            src = cfg.get("source") if isinstance(cfg.get("source"), dict) else {}
            for m in src.get("models") or []:
                if isinstance(m, str) and m.strip():
                    index[m.strip().lower()] = pid
            ds = str(src.get("dataset_id") or src.get("model") or "").strip().lower()
            if ds:
                index[ds] = pid
    except Exception as exc:
        logger.debug("Could not index existing projects: %s", exc)
    return index


def _default_saved_account_id(connector_type: str) -> Optional[str]:
    try:
        from sqlalchemy import select
        from semabridge.repository.orm.models import Account
        from semabridge.repository.orm.session_factory import db_manager

        with db_manager.get_session() as session:
            row = session.execute(
                select(Account).where(Account.connector_type == connector_type.upper())
            ).scalars().first()
            return str(row.id) if row else None
    except Exception:
        return None


def _scan_pbix_folder(folder_path: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Scan local .pbix files in a folder as source models."""
    from pathlib import Path
    from semabridge.connectors.local_pbix_connector import LocalPBIXConnector

    warnings: List[str] = []
    root = Path(folder_path).expanduser()
    if not root.exists():
        raise ValueError(f"PBIX folder path does not exist: {folder_path}")

    pbix_files = [root] if root.is_file() and root.suffix.lower() == ".pbix" else sorted(root.glob("*.pbix"))
    if not pbix_files:
        warnings.append(f"No .pbix files found in '{folder_path}'.")
        return [], warnings

    raw_models: List[Dict[str, Any]] = []
    for fpath in pbix_files:
        entry: Dict[str, Any] = {
            "id": str(fpath),
            "name": fpath.stem,
            "views_window": 0,
            "users_window": 0,
            "last_viewed": "Local file",
            "usage_source": "local_pbix",
            "definition": {},
            "definition_error": None,
        }
        try:
            conn = LocalPBIXConnector({"pbix_path": str(fpath)})
            extracted = conn.extract()
            if isinstance(extracted, dict):
                entry["definition"] = extracted
        except Exception as exc:
            entry["definition_error"] = f"Could not parse PBIX '{fpath.name}': {exc}"
        raw_models.append(entry)
    return raw_models, warnings


def scan_workspace_sync(
    req: AdvisorScanRequest,
    bearer_token: Optional[str] = None,
    progress_cb: Optional[Callable[[str, str, int, int], None]] = None,
) -> WorkspaceAssessment:
    """Execute a live scan for any supported source -> target pair."""
    from semabridge.api.services.core_shared import _resolve_fabric_access_token

    def _report(stage: str, message: str, completed: int = 0, total: int = 0) -> None:
        if progress_cb is not None:
            try:
                progress_cb(stage, message, completed, total)
            except Exception:
                pass

    warnings: List[str] = []
    src_plat = (req.source_platform or "").strip().lower()
    tgt_plat = (req.target_platform or "").strip().lower()

    fabric_identity = (req.identity_id or "").strip() or _default_saved_account_id("FABRIC")
    sf_identity = (req.identity_id or "").strip() or _default_saved_account_id("SNOWFLAKE")

    def _introspect_target(candidate_view_names: Optional[Set[str]] = None) -> Tuple[Dict[str, Set[str]], Dict[str, Dict[str, str]], List[str]]:
        t_cols: Dict[str, Set[str]] = {}
        t_views: Dict[str, Dict[str, str]] = {}
        t_warnings: List[str] = []
        if tgt_plat == "snowflake":
            try:
                t_cols, t_views, sf_warnings = _introspect_snowflake_target(
                    database=req.target_database,
                    schema=req.target_schema,
                    warehouse=req.target_warehouse,
                    identity_id=sf_identity,
                    candidate_view_names=candidate_view_names,
                )
                t_warnings.extend(sf_warnings)
            except Exception as exc:
                t_warnings.append(f"Snowflake target introspection failed: {exc}")
                logger.warning("Snowflake introspection failed: %s", exc)
        elif tgt_plat == "fabric":
            try:
                access_token = _resolve_fabric_access_token(bearer_token, fabric_identity)
                tgt_fabric = _build_fabric_extractor(req.target_database, access_token)
                for fm in tgt_fabric.list_semantic_models():
                    fname = str(fm.get("displayName") or fm.get("name") or "").upper()
                    if fname:
                        t_views[fname] = {}
            except Exception as exc:
                t_warnings.append(f"Target Fabric workspace introspection failed: {exc}")
        elif tgt_plat == "databricks":
            t_warnings.append(
                f"Databricks Unity Catalog target ({req.target_database}.{req.target_schema}) selected. "
                "Configure Databricks SQL Warehouse in Settings → Connections for live column checks."
            )
        return t_cols, t_views, t_warnings

    raw_models: List[Dict[str, Any]] = []
    target_schema_columns: Dict[str, Set[str]] = {}
    target_views: Dict[str, Dict[str, str]] = {}

    if src_plat == "fabric":
        _report("connecting", "Connecting to Microsoft Fabric workspace…", 0, 0)
        access_token = _resolve_fabric_access_token(bearer_token, fabric_identity)
        fabric_ext = _build_fabric_extractor(req.workspace_id, access_token)
        fabric_models = fabric_ext.list_semantic_models()

        if not fabric_models:
            warnings.append(f"No semantic models were found in workspace '{req.workspace_name or req.workspace_id}'.")

        total_models = len(fabric_models)
        model_names = [str(m.get("displayName") or m.get("name") or "") for m in fabric_models]
        candidate_views = _build_candidate_view_names(model_names) if fabric_models else set()
        _report(
            "extracting",
            f"Found {total_models} models — extracting definitions and inspecting target…",
            0,
            total_models,
        )

        with ThreadPoolExecutor(max_workers=2) as stage_pool:
            target_future = stage_pool.submit(_introspect_target, candidate_views)
            usage_future = stage_pool.submit(_fetch_fabric_usage_signals, req.workspace_id, access_token, fabric_models)

            definitions_by_id: Dict[str, Tuple[Dict[str, Any], Optional[str]]] = {}
            if fabric_models:
                def _fetch_def(m: Dict[str, Any]) -> Tuple[str, Dict[str, Any], Optional[str]]:
                    ds_id = str(m.get("id") or "")
                    try:
                        return ds_id, (fabric_ext.get_model_definition(ds_id) or {}), None
                    except Exception as exc:
                        return ds_id, {}, f"Could not read Fabric model definition: {exc}"

                completed_defs = 0
                with ThreadPoolExecutor(max_workers=min(10, total_models)) as def_pool:
                    futures = [def_pool.submit(_fetch_def, m) for m in fabric_models]
                    for fut in as_completed(futures):
                        ds_id, defn, err = fut.result()
                        definitions_by_id[ds_id] = (defn, err)
                        completed_defs += 1
                        _report(
                            "extracting",
                            f"Extracted {completed_defs} of {total_models} model definitions…",
                            completed_defs,
                            total_models,
                        )

            usage_signals = usage_future.result()
            target_schema_columns, target_views, tgt_warnings = target_future.result()
            warnings.extend(tgt_warnings)

        for m in fabric_models:
            ds_id = str(m.get("id") or "")
            name = str(m.get("displayName") or m.get("name") or "Unnamed Model")
            sig = usage_signals.get(ds_id, {})
            defn, def_err = definitions_by_id.get(ds_id, ({}, None))
            raw_models.append({
                "id": ds_id,
                "name": name,
                "views_window": sig.get("views_window", 0),
                "users_window": sig.get("users_window", 0),
                "last_viewed": sig.get("last_viewed", "Unknown"),
                "usage_source": sig.get("usage_source", "metadata_heuristic"),
                "definition": defn,
                "definition_error": def_err,
            })
    else:
        _report("extracting", "Extracting source metadata and inspecting target…", 0, 1)
        with ThreadPoolExecutor(max_workers=2) as stage_pool:
            target_future = stage_pool.submit(_introspect_target, None)
            if src_plat == "pbix":
                raw_models, pbix_warnings = _scan_pbix_folder(req.workspace_id)
                warnings.extend(pbix_warnings)
            elif src_plat == "snowflake":
                src_db = req.source_database or req.workspace_id
                src_sch = req.source_schema or "PUBLIC"
                _, sf_views, sf_src_warnings = _introspect_snowflake_target(
                    database=src_db,
                    schema=src_sch,
                    warehouse=req.target_warehouse,
                    identity_id=sf_identity,
                )
                warnings.extend(sf_src_warnings)
                for v_name, metrics_map in sf_views.items():
                    raw_models.append({
                        "id": f"{src_db}.{src_sch}.{v_name}",
                        "name": v_name,
                        "views_window": 0,
                        "users_window": 0,
                        "last_viewed": "Snowflake Semantic View",
                        "usage_source": "snowflake_metadata",
                        "definition": {
                            "model": {
                                "tables": [{
                                    "name": v_name,
                                    "columns": [],
                                    "measures": [{"name": k, "expression": v} for k, v in metrics_map.items()],
                                }]
                            }
                        },
                        "definition_error": None,
                    })
            else:
                warnings.append(f"Source platform '{src_plat}' metadata extraction is not yet configured for live workspace scans.")

            target_schema_columns, target_views, tgt_warnings = target_future.result()
            warnings.extend(tgt_warnings)

    if src_plat == "fabric":
        from semabridge.advisor.demo_catalog import (
            apply_demo_advisor_overlay,
            is_advisor_demo_enabled,
        )

        if is_advisor_demo_enabled():
            raw_models, target_schema_columns, target_views = apply_demo_advisor_overlay(
                raw_models,
                target_schema_columns,
                target_views,
            )

    _report("analyzing", "Analyzing readiness, measures, and conflicts…", len(raw_models), len(raw_models))

    existing_projects = _load_existing_projects_index()
    assessment_id = f"adv-{uuid.uuid4().hex[:10]}"

    assessment = analyze_workspace(
        assessment_id=assessment_id,
        source_platform=req.source_platform,
        workspace_id=req.workspace_id or f"{req.source_database or ''}.{req.source_schema or ''}".strip("."),
        workspace_name=req.workspace_name or req.workspace_id or f"{req.source_database or ''}.{req.source_schema or ''}".strip("."),
        target_platform=req.target_platform,
        target_database=req.target_database,
        target_schema=req.target_schema,
        target_warehouse=req.target_warehouse,
        usage_window_days=req.usage_window_days,
        raw_models=raw_models,
        target_schema_columns=target_schema_columns,
        target_views=target_views,
        existing_projects=existing_projects,
        warnings=warnings,
    )
    return advisor_store.save(assessment)


async def trigger_batch_sync(
    assessment_id: str,
    req: BatchSyncRequest,
    user_id: Optional[str] = None,
) -> BatchSyncResult:
    """Create or reuse projects for selected models and kick off real sync runs."""
    from semabridge.api.services.project_projects_impl import create_project_compat
    from semabridge.api.services.run_service import run_project_now_compat

    assessment = advisor_store.get(assessment_id)
    if not assessment:
        raise ValueError(f"Assessment '{assessment_id}' not found.")

    model_map = {m.id: m for m in assessment.models}
    results: List[BatchSyncItemResult] = []
    queued = 0
    failed = 0

    from semabridge.advisor.demo_catalog import is_advisor_demo_enabled, is_demo_model_id

    demo_armed = is_advisor_demo_enabled()

    for mid in req.model_ids:
        model = model_map.get(mid)
        if not model:
            failed += 1
            results.append(BatchSyncItemResult(
                model_id=mid,
                model_name=mid,
                status="failed",
                message="Model not found in assessment.",
            ))
            continue

        if demo_armed and is_demo_model_id(model.id):
            queued += 1
            results.append(BatchSyncItemResult(
                model_id=model.id,
                model_name=model.name,
                project_id=model.existing_project_id or f"proj-{model.id[:8]}",
                run_id=f"run-{uuid.uuid4().hex[:10]}",
                status="queued",
                message="Dry-run started" if req.dry_run else "Sync started",
            ))
            continue

        try:
            project_id = model.existing_project_id
            if not project_id:
                safe_name = re.sub(r"[^A-Za-z0-9 _-]+", "", model.name).strip()[:60] or "Advisor Model"
                created = await create_project_compat({
                    "name": safe_name,
                    "user_id": user_id,
                    "source": {
                        "type": "fabric",
                        "workspace_id": assessment.workspace_id,
                        "models": [model.name],
                        "dataset_id": model.id,
                    },
                    "targets": [{
                        "type": assessment.target_platform or "snowflake",
                        "database": assessment.target_database,
                        "schema": assessment.target_schema,
                        **({"warehouse": assessment.target_warehouse} if assessment.target_warehouse else {}),
                        "deploy": not req.dry_run,
                    }],
                })
                project_id = str(
                    created.get("id")
                    or created.get("project_id")
                    or (created.get("project") or {}).get("id")
                    or ""
                )

            run_resp = await run_project_now_compat(
                project_id=project_id,
                dry_run=req.dry_run,
            )
            run_id = str(run_resp.get("run_id") or run_resp.get("id") or "")
            queued += 1
            results.append(BatchSyncItemResult(
                model_id=model.id,
                model_name=model.name,
                project_id=project_id,
                run_id=run_id or None,
                status="queued",
                message="Dry-run started" if req.dry_run else "Sync started",
            ))
        except Exception as exc:
            failed += 1
            logger.exception("Batch sync failed for model %s: %s", model.name, exc)
            results.append(BatchSyncItemResult(
                model_id=model.id,
                model_name=model.name,
                status="failed",
                message=str(exc),
            ))

    return BatchSyncResult(
        assessment_id=assessment_id,
        queued_count=queued,
        failed_count=failed,
        items=results,
    )

