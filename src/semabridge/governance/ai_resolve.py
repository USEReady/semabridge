"""Interactive Guarded AI Resolution for Unresolved Dry-Run Metrics (Per-Row, Bulk, Edit & Revert)."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Mapping, Optional, Sequence

from pydantic import TypeAdapter
from sqlalchemy import select

from semabridge.ai_lifter import apply_ai_resolutions_to_sir, build_llm_client, lift_unresolved_metrics
from semabridge.ai_lifter.lifter import make_ai_resolution_entry, read_ai_resolution_entry
from semabridge.engine.post_deploy import demote_unrenderable_metrics
from semabridge.sir import MetricExpr, SIRModel, UnresolvedExpr, apply_field_overrides_to_sir, apply_ontology_overrides
from semabridge.spi import EndpointRegistry, EndpointRole, RunCredentials, bound_config
from semabridge.sql_ast import SIRRenderError, SqlAstRenderer, SqlDialect
from semabridge.store import ControlPlaneStore, ProjectRole, ProjectRow, SettingsService
from semabridge.verifier import demote_failing_calculated_columns, verify_model_symbolically

logger = logging.getLogger(__name__)

_METRIC_ADAPTER: TypeAdapter[MetricExpr] = TypeAdapter(MetricExpr)
AI_RESOLVE_OWNER = "inline-ai"


def _load_project_sir(
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    *,
    project_id: str,
    actor_id: str,
    tenant_id: str,
    actor_creds: Optional[RunCredentials],
) -> tuple[Dict[str, Any], Dict[str, Any], Any]:
    row = store.require_role(project_id, actor_id, ProjectRole.EDITOR, tenant_id)
    proj = store.get_project_dict(row)
    src_plugin = registry.get(proj["source_plugin"])
    src_acc_cfg, src_acc_creds = settings.resolve_account_credentials(proj.get("source_account_id", ""), tenant_id)
    watch_dirs = settings.watch_dir_paths(tenant_id)
    src_cfg = bound_config(src_acc_cfg, proj["source_config"], tenant_id, _watch_dirs=watch_dirs)
    src_creds = src_acc_creds if src_acc_creds.auth_mode != "none" else (actor_creds or src_acc_creds)

    target_cfg = bound_config({}, proj["target_config"], tenant_id, project_id=project_id)
    sir_model = src_plugin.extract_to_sir(src_cfg, src_creds)
    sir_model = apply_ontology_overrides(sir_model, target_cfg.get("ontology_overrides"))
    sir_model = apply_field_overrides_to_sir(sir_model, target_cfg.get("field_overrides"))
    sir_model = apply_ai_resolutions_to_sir(sir_model, target_cfg.get("ai_resolved_metrics"))
    tgt_plugin = registry.get(proj["target_plugin"])
    if tgt_plugin.role == EndpointRole.DATA:
        sir_model = demote_unrenderable_metrics(sir_model, proj["target_plugin"], tgt_plugin, target_cfg=target_cfg)
    sir_model, _ = demote_failing_calculated_columns(sir_model)
    return proj, target_cfg, sir_model


def _target_render_error(
    model: SIRModel,
    metric_id: str,
    target_plugin: str,
    registry: EndpointRegistry,
    target_cfg: Optional[Mapping[str, Any]] = None,
) -> Optional[str]:
    """Return why a metric cannot be rendered for the project's data target, or None if it renders."""
    plugin = registry.get(target_plugin)
    if plugin.role != EndpointRole.DATA:
        return None
    checked = demote_unrenderable_metrics(model, target_plugin, plugin, target_cfg=target_cfg).metric_map().get(metric_id)
    if checked is None or checked.is_deployable:
        return None
    expr = checked.expr
    detail = expr.reason_detail if isinstance(expr, UnresolvedExpr) else ""
    return f"Not renderable for target '{target_plugin}': {detail or expr.kind}"


def _rerun_dry_run(
    engine: Any, *, project_id: str, actor_id: str, tenant_id: str, actor_creds: Optional[RunCredentials]
) -> Dict[str, Any]:
    """Inline dry-run owned by this request: created ``running`` so no queue worker can claim it in between.

    ``ProjectRunActiveError`` (HTTP 409) propagates when the project already has an active run."""
    return engine.run_inline(
        project_id=project_id, run_kind="dry_run", actor=actor_id, tenant_id=tenant_id,
        owner=AI_RESOLVE_OWNER, creds=actor_creds,
    )


def _save_and_rerun_dry_run(
    store: ControlPlaneStore,
    engine: Any,
    *,
    project_id: str,
    target_cfg: Dict[str, Any],
    actor_id: str,
    tenant_id: str,
    actor_creds: Optional[RunCredentials],
    audit_action: str,
    audit_diff: Dict[str, Any],
) -> Dict[str, Any]:
    with store.session(tenant_id, actor_id) as sess:
        prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id))
        if prow is not None:
            prow.target_config_json = json.dumps(target_cfg)
            store.record_audit(
                sess,
                tenant_id=tenant_id,
                project_id=project_id,
                actor=actor_id,
                action=audit_action,
                object_type="project",
                object_id=project_id,
                diff=audit_diff,
            )
    return _rerun_dry_run(engine, project_id=project_id, actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds)


def resolve_unresolved_metrics_with_ai(
    *,
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    engine: Any,
    project_id: str,
    metric_ids: Optional[Sequence[str]] = None,
    actor_id: str = "local_admin",
    tenant_id: str = "default",
    actor_creds: Optional[RunCredentials] = None,
    llm_client: Optional[Any] = None,
) -> Dict[str, Any]:
    """Resolve one or all UnresolvedExpr metrics via Claude (default) + DuckDB verification."""
    proj, target_cfg, sir_model = _load_project_sir(
        store, settings, registry, project_id=project_id, actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds
    )

    client = llm_client or build_llm_client(settings.resolve_default_ai_provider(tenant_id))
    if client is None:
        raise ValueError(
            "No AI provider API key found. Add ANTHROPIC_API_KEY in .env (Claude default) "
            "or configure a provider under Settings → AI Providers."
        )

    before_map = sir_model.metric_map()
    target_set = {m for m in (metric_ids or ()) if m} or None
    materialized = {
        str(t).strip().lower()
        for t in (target_cfg.get("materialized_power_query_tables") or [])
        if str(t).strip()
    }
    blocked_tables = (
        set()
        if target_cfg.get("trust_materialized_power_query")
        else {
            i.object_id.lower()
            for i in sir_model.extraction_issues
            if i.object_type == "table"
            and i.reason_code == "power_query_transform_not_migrated"
            and i.object_id.lower() not in materialized
        }
    )
    lifted_model, outcomes = lift_unresolved_metrics(
        sir_model, client, target_metric_ids=target_set, blocked_table_ids=blocked_tables
    )

    saved_resolutions: Dict[str, Any] = dict(target_cfg.get("ai_resolved_metrics") or {})
    lifted_ids: List[str] = []
    detailed_outcomes: List[Dict[str, Any]] = []
    for out in outcomes:
        orig = before_map.get(out.metric_id)
        orig_formula = orig.expr.raw_formula if orig and isinstance(orig.expr, UnresolvedExpr) else (orig.source_formula if orig else "")
        orig_err = (
            (orig.expr.reason_detail or orig.expr.reason_code)
            if orig and isinstance(orig.expr, UnresolvedExpr)
            else ""
        )
        lifted, error = out.lifted, out.error
        if lifted and out.lifted_expr is not None:
            error = _target_render_error(lifted_model, out.metric_id, proj["target_plugin"], registry, target_cfg)
            lifted = error is None
        if lifted and out.lifted_expr is not None:
            saved_resolutions[out.metric_id] = make_ai_resolution_entry(out.lifted_expr, approved=False)
            lifted_ids.append(out.metric_id)
        detailed_outcomes.append(
            {
                "metric_id": out.metric_id,
                "source_name": orig.source_name if orig else out.metric_id,
                "source_formula": orig_formula,
                "compiler_error": orig_err,
                "lifted": lifted,
                "approved": False,
                "provider": out.provider,
                "rendered_sql": out.rendered_sql if lifted else "",
                "lifted_expr": out.lifted_expr if lifted else None,
                "error": error,
            }
        )

    if lifted_ids:
        target_cfg["ai_resolved_metrics"] = saved_resolutions
        dry_run = _save_and_rerun_dry_run(
            store,
            engine,
            project_id=project_id,
            target_cfg=target_cfg,
            actor_id=actor_id,
            tenant_id=tenant_id,
            actor_creds=actor_creds,
            audit_action="ai.resolve.metrics",
            audit_diff={"provider": client.provider_name, "resolved_metrics": lifted_ids},
        )
    else:
        dry_run = _rerun_dry_run(engine, project_id=project_id, actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds)

    return {
        "project_id": project_id,
        "provider": client.provider_name,
        "resolved_count": len(lifted_ids),
        "failed_count": len(outcomes) - len(lifted_ids),
        "pending_approval": lifted_ids,
        "outcomes": detailed_outcomes,
        "dry_run": dry_run,
    }


def update_ai_resolved_metric(
    *,
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    engine: Any,
    project_id: str,
    metric_id: str,
    expr_json: Mapping[str, Any],
    actor_id: str = "local_admin",
    tenant_id: str = "default",
    actor_creds: Optional[RunCredentials] = None,
) -> Dict[str, Any]:
    """Validate a human-edited MetricExpr JSON (Pydantic + DuckDB + target render), save it approved, re-run Dry-Run."""
    proj, target_cfg, sir_model = _load_project_sir(
        store, settings, registry, project_id=project_id, actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds
    )
    candidate_expr = _METRIC_ADAPTER.validate_python(expr_json)
    if isinstance(candidate_expr, UnresolvedExpr):
        raise ValueError("Edited expression cannot be an UnresolvedExpr.")

    existing = sir_model.metric_map().get(metric_id)
    if existing is None:
        raise ValueError(f"Metric '{metric_id}' not found in model.")

    probe = sir_model.model_copy(
        update={
            "metrics": tuple(
                m.model_copy(update={"expr": candidate_expr}) if m.metric_id == metric_id else m
                for m in sir_model.metrics
            )
        }
    )
    ver = verify_model_symbolically(probe)
    m_ver = next((r for r in ver.metric_results if r.metric_id == metric_id), None)
    if m_ver is None or not m_ver.passed:
        raise ValueError(f"DuckDB verification failed: {m_ver.error if m_ver else 'metric check did not pass'}")
    render_error = _target_render_error(probe, metric_id, proj["target_plugin"], registry, target_cfg)
    if render_error is not None:
        raise ValueError(render_error)

    saved = dict(target_cfg.get("ai_resolved_metrics") or {})
    saved[metric_id] = make_ai_resolution_entry(candidate_expr.model_dump(mode="json"), approved=True)
    target_cfg["ai_resolved_metrics"] = saved
    dry_run = _save_and_rerun_dry_run(
        store, engine, project_id=project_id, target_cfg=target_cfg,
        actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds,
        audit_action="ai.resolve.edited", audit_diff={"metric_id": metric_id},
    )
    return {
        "metric_id": metric_id,
        "rendered_sql": m_ver.rendered_sql,
        "lifted_expr": saved[metric_id]["expr"],
        "approved": True,
        "dry_run": dry_run,
    }


def approve_ai_resolved_metric(
    store: ControlPlaneStore,
    *,
    project_id: str,
    metric_id: str,
    tenant_id: str,
    actor: str,
) -> Dict[str, Any]:
    """Human sign-off on an AI-created resolution so future runs deploy it."""
    store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
    with store.session(tenant_id, actor) as sess:
        prow = sess.scalar(select(ProjectRow).where(ProjectRow.project_id == project_id, ProjectRow.tenant_id == tenant_id))
        if prow is None:
            raise ValueError(f"Project '{project_id}' not found.")
        target_cfg = json.loads(prow.target_config_json or "{}")
        saved = dict(target_cfg.get("ai_resolved_metrics") or {})
        if metric_id not in saved:
            raise ValueError(f"Metric '{metric_id}' has no AI resolution to approve.")
        expr_json, already_approved = read_ai_resolution_entry(saved[metric_id])
        saved[metric_id] = make_ai_resolution_entry(expr_json, approved=True)
        target_cfg["ai_resolved_metrics"] = saved
        prow.target_config_json = json.dumps(target_cfg)
        store.record_audit(
            sess,
            tenant_id=tenant_id,
            project_id=project_id,
            actor=actor,
            action="ai.resolve.approved",
            object_type="project",
            object_id=project_id,
            diff={"metric_id": metric_id, "previously_approved": already_approved},
        )
    return {"project_id": project_id, "metric_id": metric_id, "approved": True}


def revert_ai_resolved_metric(
    *,
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    engine: Any,
    project_id: str,
    metric_id: str,
    actor_id: str = "local_admin",
    tenant_id: str = "default",
    actor_creds: Optional[RunCredentials] = None,
) -> Dict[str, Any]:
    """Remove an AI resolution override for a metric and re-run Dry-Run."""
    _, target_cfg, _ = _load_project_sir(
        store, settings, registry, project_id=project_id, actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds
    )
    saved = dict(target_cfg.get("ai_resolved_metrics") or {})
    saved.pop(metric_id, None)
    target_cfg["ai_resolved_metrics"] = saved
    dry_run = _save_and_rerun_dry_run(
        store, engine, project_id=project_id, target_cfg=target_cfg,
        actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds,
        audit_action="ai.resolve.reverted", audit_diff={"metric_id": metric_id},
    )
    return {"metric_id": metric_id, "reverted": True, "dry_run": dry_run}


def get_metric_definition(
    *,
    store: ControlPlaneStore,
    settings: SettingsService,
    registry: EndpointRegistry,
    project_id: str,
    metric_id: str,
    actor_id: str = "local_admin",
    tenant_id: str = "default",
    actor_creds: Optional[RunCredentials] = None,
) -> Dict[str, Any]:
    """Return a metric's current SIR MetricExpr JSON, original formula, and rendered SQL for editing."""
    _, target_cfg, sir_model = _load_project_sir(
        store, settings, registry, project_id=project_id, actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds
    )
    m = sir_model.metric_map().get(metric_id)
    if m is None:
        raise ValueError(f"Metric '{metric_id}' not found in model.")
    rendered_sql = ""
    if m.is_deployable:
        try:
            rendered_sql = SqlAstRenderer(SqlDialect.SNOWFLAKE, model=sir_model).render_metric(m.expr)
        except (SIRRenderError, ValueError) as exc:
            logger.info("AI metric definition preview for %s not renderable: %s", metric_id, exc)
            rendered_sql = ""
    saved = target_cfg.get("ai_resolved_metrics") or {}
    return {
        "metric_id": m.metric_id,
        "source_name": m.source_name,
        "home_table_id": m.home_table_id,
        "source_formula": m.source_formula or (m.expr.raw_formula if isinstance(m.expr, UnresolvedExpr) else ""),
        "is_deployable": m.is_deployable,
        "is_overridden": metric_id in saved,
        "ai_resolution_approved": read_ai_resolution_entry(saved[metric_id])[1] if metric_id in saved else None,
        "expr": m.expr.model_dump(mode="json"),
        "rendered_sql": rendered_sql,
    }
