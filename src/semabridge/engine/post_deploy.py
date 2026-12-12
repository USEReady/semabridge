"""Plugin-agnostic post-deploy pre-check & execution helpers for the SyncEngine."""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Dict, List, Mapping, Optional, Tuple

from semabridge.engine.plan_validator import validate_compiled_plan
from semabridge.engine.power_query_materialization import apply_power_query_materializations, plugin_fqn_resolver
from semabridge.engine.relationship_semantics import relationship_demotions_with_tables, relationship_issues
from semabridge.sir import MetricExpr, SIRModel, TableKind, UnresolvedExpr
from semabridge.spi import CompiledArtifacts, EndpointRole, RunCredentials
from semabridge.sql_ast import SIRRenderError, SIRWindowRenderError, SqlAstRenderer, SqlDialect, native_window_spec

logger = logging.getLogger(__name__)


_TARGET_DIALECTS: Dict[str, SqlDialect] = {
    "databricks": SqlDialect.DATABRICKS,
    "snowflake": SqlDialect.SNOWFLAKE,
}
_SNOWFLAKE_WINDOW_DETAIL = (
    "Snowflake semantic-view window metrics require the day-level date in every query, "
    "so grain-independent YTD/PY cannot be expressed"
)


def target_dialect(target_plugin: str) -> SqlDialect:
    """Map a target plugin id to its SQL dialect; unknown targets are rejected, never guessed."""
    dialect = _TARGET_DIALECTS.get(target_plugin.strip().lower())
    if dialect is None:
        raise ValueError(f"No SQL dialect is registered for target plugin '{target_plugin}'.")
    return dialect


def _render_issue(
    renderer: SqlAstRenderer,
    model: SIRModel,
    expr: MetricExpr,
    dialect: SqlDialect,
    *,
    supports_window_metrics: Optional[bool] = None,
    supports_semi_additive: Optional[bool] = None,
) -> Optional[Tuple[str, str]]:
    """Return (reason_code, detail) when the metric cannot be deployed faithfully on this dialect."""
    window = native_window_spec(
        model,
        expr,
        dialect,
        supports_window_metrics=supports_window_metrics,
        supports_semi_additive=supports_semi_additive,
    )
    try:
        renderer.render_metric(window.inner if window else expr)
    except SIRWindowRenderError as exc:
        detail = _SNOWFLAKE_WINDOW_DETAIL if dialect == SqlDialect.SNOWFLAKE else str(exc)
        return "target_window_unsupported", detail
    except SIRRenderError as exc:
        return "unrenderable_sql_semantics", str(exc)
    return None


def _demote(
    model: SIRModel,
    issues: Mapping[str, Tuple[str, str]],
    blocker_tables: Optional[Mapping[str, Tuple[str, ...]]] = None,
) -> SIRModel:
    new_metrics = [
        m.model_copy(
            update={
                "expr": UnresolvedExpr(
                    source_dialect="sir",
                    raw_formula=m.source_formula,
                    reason_code=issues[m.metric_id][0],
                    reason_detail=issues[m.metric_id][1],
                    referenced_tables=tuple((blocker_tables or {}).get(m.metric_id, ())),
                )
            }
        )
        if m.metric_id in issues
        else m
        for m in model.metrics
    ]
    return model.model_copy(update={"metrics": tuple(new_metrics)}).with_propagated_deployability()


def _apply_relationship_semantics(model: SIRModel, issues: Dict[str, Tuple[str, str]]) -> SIRModel:
    """Demote metrics whose relationship path no target reproduces and record many-to-many / bidirectional
    relationships in the DropLedger (see ``relationship_semantics``)."""
    demotions, blocker_tables = relationship_demotions_with_tables(model)
    issues.update(demotions)
    current = _demote(model, demotions, blocker_tables=blocker_tables) if demotions else model
    new_issues = relationship_issues(current)
    if new_issues:
        current = current.model_copy(update={"extraction_issues": (*current.extraction_issues, *new_issues)})
    return current


def demote_unrenderable_metrics(
    model: SIRModel,
    target_plugin: str,
    plugin: Any = None,
    *,
    target_cfg: Optional[Mapping[str, Any]] = None,
) -> SIRModel:
    """Demote every metric the target cannot deploy faithfully into a visible UnresolvedExpr loss.

    * Render failures -> ``unrenderable_sql_semantics``; time-intelligence / analytic windows ->
      ``target_window_unsupported``. On targets with native window measures (Databricks) eligible
      top-level YTD/QTD/MTD and running totals stay deployable once their inner metric renders.
    * Tables whose Power Query transform the user materialized (``target_cfg``) are first pointed at that
      object with a visible ledger entry (``power_query_materialization``); the rest still fail closed.
    * Relationship paths no flat target metric reproduces (many-side filters, many-to-many, bidirectional)
      are demoted target-neutrally; see ``relationship_semantics``.
    * Target structural rules (e.g. join reachability) come from the optional plugin hook
      ``undeployable_metrics(model) -> {metric_id: (reason_code, detail)}``. Demoting can change the
      target layout, so the hook is re-applied until it reports nothing new.
    """
    dialect = target_dialect(target_plugin)
    if target_cfg:
        resolver = plugin_fqn_resolver(plugin, target_cfg) if plugin is not None else None
        model = apply_power_query_materializations(model, target_cfg, resolver)
    caps = plugin.capabilities() if plugin is not None and hasattr(plugin, "capabilities") else None
    sup_win = bool(caps.native_window_metrics) if caps is not None else (dialect != SqlDialect.SNOWFLAKE)
    sup_semi = bool(caps.native_semi_additive) if caps is not None else True
    metric_refs: Dict[str, str] = {}
    if dialect == SqlDialect.SNOWFLAKE:
        base_renderer = SqlAstRenderer(dialect, model=model)
        # Iteratively collect metrics emitted in the same view so downstream MetricRefs resolve by name
        for _ in range(len(model.metrics) + 1):
            r = SqlAstRenderer(dialect, model=model, metric_refs=metric_refs)
            added = False
            for m in model.metrics:
                if not m.is_deployable or m.metric_id in metric_refs:
                    continue
                if _render_issue(r, model, m.expr, dialect, supports_window_metrics=sup_win, supports_semi_additive=sup_semi) is None:
                    metric_refs[m.metric_id] = f'{m.home_table_id.upper()}."{m.metric_id.upper()}"'
                    added = True
            if not added:
                break
        _ = base_renderer
    renderer = SqlAstRenderer(dialect, model=model, metric_refs=metric_refs)
    issues: Dict[str, Tuple[str, str]] = {}
    for m in model.metrics:
        if m.is_deployable:
            issue = _render_issue(renderer, model, m.expr, dialect, supports_window_metrics=sup_win, supports_semi_additive=sup_semi)
            if issue is not None:
                issues[m.metric_id] = issue
    current = _demote(model, issues) if issues else model
    current = _apply_relationship_semantics(current, issues)
    hook = getattr(plugin, "undeployable_metrics", None)
    if not callable(hook):
        return current
    for _ in range(len(model.metrics)):
        structural = {mid: issue for mid, issue in hook(current).items() if mid not in issues}
        if not structural:
            break
        issues.update(structural)
        current = _demote(current, structural)
    return current


def demote_for_target(
    model: SIRModel,
    target_plugin_id: str,
    target_plugin: Any,
    *,
    target_cfg: Optional[Mapping[str, Any]] = None,
) -> SIRModel:
    """Apply ``demote_unrenderable_metrics`` for warehouse (DATA) targets; BI targets emit model files,
    not SQL, so warehouse render rules don't apply to them."""
    if getattr(target_plugin, "role", None) != EndpointRole.DATA:
        return model
    return demote_unrenderable_metrics(model, target_plugin_id, target_plugin, target_cfg=target_cfg)


def compute_plan_digest(compiled: CompiledArtifacts) -> str:
    """Compute a deterministic SHA-256 digest of compiled statements & artifacts."""
    stmts = [getattr(s, "sql", "") for s in (getattr(compiled, "statements", None) or [])]
    arts = getattr(compiled, "artifacts", None) or (compiled if isinstance(compiled, dict) else {})
    payload = json.dumps({"statements": stmts, "artifacts": arts}, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def check_target_base_tables(
    tgt_plugin: Any,
    model: SIRModel,
    target_cfg: Mapping[str, Any],
    tgt_creds: RunCredentials,
) -> Dict[str, Any]:
    """Non-destructive check for missing physical base tables in the target warehouse."""
    physical_tables = [t for t in model.tables if t.kind != TableKind.FIELD_PARAMETER]
    stub_mode = bool(target_cfg.get("create_stub_tables"))
    live_objects: Optional[set[str]] = None
    if hasattr(tgt_plugin, "list_target_objects"):
        try:
            live_objects = tgt_plugin.list_target_objects(target_cfg, tgt_creds)
        except Exception as exc:  # noqa: BLE001 - any warehouse/driver failure makes the check inconclusive
            logger.warning("Target base-table inspection failed: %s", exc)
            return {
                "inspected": False,
                "status": "unknown",
                "error": f"Target base-table inspection failed: {exc}",
                "total_tables": len(physical_tables),
                "existing_tables": [],
                "missing_tables": [],
                "stub_mode": stub_mode,
                "ready": False,
            }

    if live_objects is None:
        return {
            "inspected": False,
            "status": "unknown",
            "error": "",
            "total_tables": len(physical_tables),
            "existing_tables": [],
            "missing_tables": [],
            "stub_mode": stub_mode,
            "ready": True,
        }

    existing: List[str] = []
    missing: List[str] = []
    for tbl in physical_tables:
        raw_name = (tbl.physical_table or tbl.source_name).strip()
        if raw_name.upper() in live_objects or tbl.table_id.upper() in live_objects:
            existing.append(raw_name)
        else:
            missing.append(raw_name)

    ready = len(missing) == 0 or stub_mode
    return {
        "inspected": True,
        "status": "ready" if ready else "missing_tables",
        "error": "",
        "total_tables": len(physical_tables),
        "existing_tables": existing,
        "missing_tables": missing,
        "stub_mode": stub_mode,
        "ready": ready,
    }


def run_target_post_deploy_precheck(
    tgt_plugin: Any,
    model: SIRModel,
    primary_view_fqn: str,
    target_cfg: Mapping[str, Any],
    tgt_creds: RunCredentials,
    compiled: Any = None,
) -> Optional[Dict[str, Any]]:
    """Invoke target base-table pre-check, compiled DDL validator, and optional plugin precheck."""
    table_check = check_target_base_tables(tgt_plugin, model, target_cfg, tgt_creds)
    plan_check = validate_compiled_plan(compiled) if compiled is not None else None
    hook = getattr(tgt_plugin, "precheck_post_deploy", None)
    plugin_res = hook(model, primary_view_fqn, target_cfg, tgt_creds) if callable(hook) else None
    base: Dict[str, Any] = dict(plugin_res) if isinstance(plugin_res, dict) else {"enabled": False}
    base["target_tables"] = table_check
    if plan_check is not None:
        base["plan_validation"] = plan_check
    return base


def run_target_post_deploy(
    tgt_plugin: Any,
    model: SIRModel,
    primary_view_fqn: str,
    target_cfg: Mapping[str, Any],
    tgt_creds: RunCredentials,
    project_row: Any = None,
) -> Optional[Dict[str, Any]]:
    """Invoke optional plugin run_post_deploy() SPI hook after Metric/Semantic View promotion.

    If the plugin returns a newly created/updated ``space_id``, automatically persists
    ``genie_space_id`` back into ``project_row.target_config_json`` so Ask AI works immediately.
    """
    hook = getattr(tgt_plugin, "run_post_deploy", None)
    if not callable(hook):
        return None
    result = hook(model, primary_view_fqn, target_cfg, tgt_creds)
    if isinstance(result, dict) and result.get("space_id") and project_row is not None:
        try:
            saved_cfg = json.loads(project_row.target_config_json or "{}")
        except json.JSONDecodeError as exc:
            logger.warning("Could not persist genie_space_id: stored target config is not valid JSON: %s", exc)
            warnings = list(result.get("warnings") or [])
            warnings.append(f"Genie Space '{result['space_id']}' was not saved to the project target config: {exc}")
            return {**result, "warnings": warnings}
        if saved_cfg.get("genie_space_id") != result["space_id"]:
            saved_cfg["genie_space_id"] = result["space_id"]
            project_row.target_config_json = json.dumps(saved_cfg)
    return result


def execute_project_post_deploy(
    store: Any,
    tgt_plugin: Any,
    sir_model: SIRModel,
    view_fqn: str,
    target_cfg: Dict[str, Any],
    tgt_creds: RunCredentials,
    project_id: str,
    tenant_id: str,
    actor: str,
    project_row_cls: Any,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Run the plugin hook after 'deployed' is committed; a hook failure becomes a run warning."""
    from sqlalchemy import select

    with store.session(tenant_id, actor) as sess:
        prow = sess.scalar(select(project_row_cls).where(project_row_cls.project_id == project_id, project_row_cls.tenant_id == tenant_id))
    saved_cfg = prow.target_config_json if prow else None
    try:
        result = run_target_post_deploy(tgt_plugin, sir_model, view_fqn, target_cfg, tgt_creds, prow)
    except Exception as exc:  # plugin hooks call external services with arbitrary error types
        logger.exception("Post-deploy hook failed for project %s; deployment of %s stays committed", project_id, view_fqn)
        return {"status": "failed", "error": str(exc)}, [f"Post-deploy hook failed: {exc}"]
    if prow is not None and prow.target_config_json != saved_cfg:
        with store.session(tenant_id, actor) as sess:
            live = sess.scalar(select(project_row_cls).where(project_row_cls.project_id == project_id, project_row_cls.tenant_id == tenant_id))
            if live:
                live.target_config_json = prow.target_config_json
    return result, []
