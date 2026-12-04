"""Interactive Guarded AI Resolution for Unresolved Dry-Run Metrics (Per-Row, Bulk, Edit & Revert)."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional, Sequence

from pydantic import TypeAdapter
from sqlalchemy import select

from semabridge.ai_lifter import apply_ai_resolutions_to_sir, build_llm_client, lift_unresolved_metrics
from semabridge.governance.field_mapping import apply_field_overrides_to_sir
from semabridge.governance.preflight_review import apply_ontology_overrides
from semabridge.sir import MetricExpr, UnresolvedExpr
from semabridge.spi import EndpointRegistry, RunCredentials
from semabridge.sql_ast import SqlAstRenderer, SqlDialect
from semabridge.store import ControlPlaneStore, ProjectRole, ProjectRow, SettingsService
from semabridge.verifier import verify_model_symbolically

_METRIC_ADAPTER = TypeAdapter(MetricExpr)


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
    proj = store._project_dict(row)
    src_plugin = registry.get(proj["source_plugin"])
    src_acc_cfg, src_acc_creds = settings.resolve_account_credentials(proj.get("source_account_id", ""), tenant_id)
    src_cfg = {**src_acc_cfg, **proj["source_config"]}
    src_creds = src_acc_creds if src_acc_creds.auth_mode != "none" else (actor_creds or src_acc_creds)

    target_cfg = dict(proj["target_config"])
    sir_model = src_plugin.extract_to_sir(src_cfg, src_creds)
    sir_model = apply_ontology_overrides(sir_model, target_cfg.get("ontology_overrides"))
    sir_model = apply_field_overrides_to_sir(sir_model, target_cfg.get("field_overrides"))
    sir_model = apply_ai_resolutions_to_sir(sir_model, target_cfg.get("ai_resolved_metrics"))
    return proj, target_cfg, sir_model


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
    queued = engine.enqueue_run(project_id=project_id, run_kind="dry_run", actor=actor_id, tenant_id=tenant_id)
    return engine.execute_run(
        project_id=project_id,
        run_kind="dry_run",
        run_id=queued["run_id"],
        actor=actor_id,
        tenant_id=tenant_id,
        creds=actor_creds,
    )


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
    _, target_cfg, sir_model = _load_project_sir(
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
    _, outcomes = lift_unresolved_metrics(sir_model, client, target_metric_ids=target_set)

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
        if out.lifted and out.lifted_expr is not None:
            saved_resolutions[out.metric_id] = out.lifted_expr
            lifted_ids.append(out.metric_id)
        detailed_outcomes.append(
            {
                "metric_id": out.metric_id,
                "source_name": orig.source_name if orig else out.metric_id,
                "source_formula": orig_formula,
                "compiler_error": orig_err,
                "lifted": out.lifted,
                "provider": out.provider,
                "rendered_sql": out.rendered_sql,
                "lifted_expr": out.lifted_expr,
                "error": out.error,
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
        queued = engine.enqueue_run(project_id=project_id, run_kind="dry_run", actor=actor_id, tenant_id=tenant_id)
        dry_run = engine.execute_run(
            project_id=project_id, run_kind="dry_run", run_id=queued["run_id"],
            actor=actor_id, tenant_id=tenant_id, creds=actor_creds,
        )

    return {
        "project_id": project_id,
        "provider": client.provider_name,
        "resolved_count": len(lifted_ids),
        "failed_count": sum(1 for o in outcomes if not o.lifted),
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
    """Validate an edited MetricExpr JSON via Pydantic + DuckDB, save it, and re-run Dry-Run."""
    _, target_cfg, sir_model = _load_project_sir(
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

    saved = dict(target_cfg.get("ai_resolved_metrics") or {})
    saved[metric_id] = candidate_expr.model_dump(mode="json")
    target_cfg["ai_resolved_metrics"] = saved
    dry_run = _save_and_rerun_dry_run(
        store, engine, project_id=project_id, target_cfg=target_cfg,
        actor_id=actor_id, tenant_id=tenant_id, actor_creds=actor_creds,
        audit_action="ai.resolve.edited", audit_diff={"metric_id": metric_id},
    )
    return {
        "metric_id": metric_id,
        "rendered_sql": m_ver.rendered_sql,
        "lifted_expr": saved[metric_id],
        "dry_run": dry_run,
    }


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
        except Exception:
            rendered_sql = ""
    saved = target_cfg.get("ai_resolved_metrics") or {}
    return {
        "metric_id": m.metric_id,
        "source_name": m.source_name,
        "home_table_id": m.home_table_id,
        "source_formula": m.source_formula or (m.expr.raw_formula if isinstance(m.expr, UnresolvedExpr) else ""),
        "is_deployable": m.is_deployable,
        "is_overridden": metric_id in saved,
        "expr": m.expr.model_dump(mode="json"),
        "rendered_sql": rendered_sql,
    }
