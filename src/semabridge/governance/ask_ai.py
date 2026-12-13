"""Governed Ask AI Orchestrator — Verified Queries, Warehouse AI & Live SQL Execution."""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Mapping, Optional, Tuple

from semabridge.governance.live_results import cached_execute
from semabridge.sir import SIRDataType, SIRMetric, SIRModel, TableKind
from semabridge.spi import EndpointRegistry, RunCredentials, bound_config
from semabridge.store import ControlPlaneStore, ProjectRole, SettingsService


def _match_unresolved_metric(question: str, model: SIRModel) -> Tuple[int, Optional[SIRMetric]]:
    """Return (match_len, non-deployable metric) if the question explicitly names one."""
    q_lower = question.strip().lower()
    unres_scored: List[Tuple[int, SIRMetric]] = []
    for m in model.metrics:
        if m.is_deployable:
            continue
        candidates = [
            m.source_name.lower(),
            m.metric_id.lower(),
            m.metric_id.replace("_", " ").lower(),
            *(s.lower() for s in m.presentation.synonyms),
        ]
        best_len = max((len(c) for c in candidates if c and c in q_lower), default=0)
        if best_len > 0:
            unres_scored.append((best_len, m))
    if not unres_scored:
        return 0, None
    unres_scored.sort(key=lambda item: item[0], reverse=True)
    return unres_scored[0]


def _match_metrics_and_dims(
    question: str,
    model: SIRModel,
) -> Tuple[List[SIRMetric], List[Tuple[str, str]]]:
    """Deterministically match governed SIR metrics and optional 'by <dimension>' breakdown."""
    q_lower = question.strip().lower()
    deployable = [m for m in model.metrics if m.is_deployable]
    scored: List[Tuple[int, SIRMetric]] = []
    for m in deployable:
        candidates = [m.source_name.lower(), m.metric_id.replace("_", " ").lower(), *(s.lower() for s in m.presentation.synonyms)]
        best_len = max((len(c) for c in candidates if c and c in q_lower), default=0)
        if best_len > 0:
            scored.append((best_len, m))

    scored.sort(key=lambda item: item[0], reverse=True)
    chosen_metrics = [scored[0][1]] if scored else ([deployable[0]] if deployable else [])

    matched_dims: List[Tuple[str, str]] = []
    # Match dimension breakdown phrases like "by Region", "by Category", "per Manufacturer"
    by_match = re.search(r"\b(?:by|per|across|for each)\s+([a-z0-9_ ]+)", q_lower)
    if by_match:
        dim_phrase = by_match.group(1).strip(" ?.,")
        for tbl in model.tables:
            if tbl.kind == TableKind.FIELD_PARAMETER:
                continue
            for col in tbl.columns:
                if col.presentation.is_hidden:
                    continue
                if tbl.is_fact and col.data_type in {SIRDataType.INTEGER, SIRDataType.DECIMAL, SIRDataType.FLOAT}:
                    continue
                c_names = [col.source_name.lower(), *(s.lower() for s in col.presentation.synonyms)]
                if any(cn and (cn == dim_phrase or cn in dim_phrase) for cn in c_names):
                    matched_dims.append((tbl.table_id, col.source_name))
                    break
            if matched_dims:
                break

    return chosen_metrics, matched_dims


def _run_live_sql(
    tgt_plugin: Any,
    sql: str,
    merged_cfg: Mapping[str, Any],
    creds: RunCredentials,
    cache_scope: Tuple[str, str] = ("", ""),
) -> Dict[str, Any]:
    """Execute generated SQL against the live target warehouse (result-cached per snapshot)."""
    if not sql.strip() or not hasattr(tgt_plugin, "execute_query"):
        return {"execution_status": "offline", "columns": [], "rows": [], "row_count": 0, "execution_ms": None, "truncated": False, "row_limit": None}

    t0 = time.perf_counter()
    try:
        res, from_cache, _ = cached_execute(tgt_plugin, sql, merged_cfg, creds, cache_scope=cache_scope)
    except Exception as exc:
        elapsed = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "execution_status": "error",
            "execution_error": str(exc),
            "columns": [],
            "rows": [],
            "row_count": 0,
            "execution_ms": elapsed,
            "truncated": False,
            "row_limit": None,
        }

    elapsed = round((time.perf_counter() - t0) * 1000, 1)
    if res is None:
        return {"execution_status": "offline", "columns": [], "rows": [], "row_count": 0, "execution_ms": None, "truncated": False, "row_limit": None}

    rows = list(res.rows)
    cols = list(rows[0].keys()) if rows else []
    empty_backing = bool(len(rows) == 1 and cols and all(v is None for v in rows[0].values()))
    return {
        "execution_status": "succeeded",
        "columns": cols,
        "rows": rows,
        "row_count": len(rows),
        "execution_ms": elapsed,
        "from_cache": from_cache,
        "empty_backing_table": empty_backing,
        "truncated": res.truncated,
        "row_limit": res.row_limit,
    }


def execute_semantic_ai_question(
    *,
    store: ControlPlaneStore,
    lifecycle: Any,
    settings: SettingsService,
    registry: EndpointRegistry,
    project_id: str,
    question: str,
    allow_local_fallback: bool,
    actor_id: str,
    tenant_id: str,
    actor_creds: RunCredentials,
) -> Dict[str, Any]:
    """Resolve SQL via Verified Queries -> Native AI -> SIR Compiler, then execute live on warehouse."""
    row = store.require_role(project_id, actor_id, ProjectRole.VIEWER, tenant_id)
    proj = store.get_project_dict(row)
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError("Sync the project once before querying Ask AI.")

    model = SIRModel.model_validate_json(snap.sir_json)
    tgt = registry.get(proj["target_plugin"])
    acc_cfg, acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
    merged_tcfg = bound_config(acc_cfg, proj["target_config"], tenant_id)
    eff_creds = acc_creds if acc_creds.auth_mode != "none" else actor_creds
    deployed_fqn = str(proj.get("deployed_view_fqn") or "").strip()
    view_fqn: Optional[str] = deployed_fqn or None
    scope = (project_id, snap.model_hash)

    # 1. Verified Queries Library takes top precedence
    saved_vqs = lifecycle.list_verified_queries(project_id, tenant_id)
    q_norm = question.strip().lower()
    for vq in saved_vqs:
        if vq["question"].strip().lower() == q_norm:
            exec_info = _run_live_sql(tgt, vq["sql_text"], merged_tcfg, eff_creds, scope)
            return {
                "answered": True,
                "source": f"Verified Query (reviewed by {vq['verified_by']})",
                "trust_badge": "verified",
                "is_offline_draft": False,
                "generated_sql": vq["sql_text"],
                "explanation": f"Matched certified query for '{vq['question']}'.",
                "deployed_view": view_fqn,
                **exec_info,
            }

    # 2. Native Warehouse AI (Snowflake Cortex Analyst / Databricks AI/BI Genie)
    native = tgt.ask_native_ai(question, view_fqn or "", merged_tcfg, eff_creds)
    if native.answered:
        exec_info = _run_live_sql(tgt, native.generated_sql, merged_tcfg, eff_creds, scope)
        return {
            "answered": True,
            "source": native.provider_name,
            "is_offline_draft": False,
            "generated_sql": native.generated_sql,
            "explanation": native.explanation,
            "deployed_view": view_fqn,
            **exec_info,
        }

    if not allow_local_fallback:
        return {
            "answered": False,
            "source": native.provider_name,
            "is_offline_draft": False,
            "generated_sql": "",
            "explanation": native.error or "Warehouse AI endpoint unavailable.",
            "deployed_view": view_fqn,
            "execution_status": "offline",
            "columns": [],
            "rows": [],
            "row_count": 0,
            "truncated": False,
            "row_limit": None,
        }

    # 3. Governed SIR Compiler + Live Warehouse SQL Execution
    chosen_metrics, matched_dims = _match_metrics_and_dims(question, model)
    q_lower = question.strip().lower()
    best_dep_len = max(
        (
            len(c)
            for m in chosen_metrics
            for c in (m.source_name.lower(), m.metric_id.lower(), m.metric_id.replace("_", " ").lower(), *(s.lower() for s in m.presentation.synonyms))
            if c and c in q_lower
        ),
        default=0,
    )
    unres_len, unres_metric = _match_unresolved_metric(question, model)
    matched_unresolved = unres_metric if unres_metric is not None and unres_len > best_dep_len else None
    if matched_unresolved is not None:
        return {
            "answered": False,
            "source": "local_sir_compiler",
            "is_offline_draft": True,
            "generated_sql": "",
            "explanation": (
                f"Metric '{matched_unresolved.source_name}' ({matched_unresolved.metric_id}) is unresolved "
                + (f"and absent from deployed view '{view_fqn}'." if view_fqn else "and the project has no deployed view.")
            ),
            "deployed_view": view_fqn,
            "execution_status": "refused",
            "columns": [],
            "rows": [],
            "row_count": 0,
            "truncated": False,
            "row_limit": None,
        }
    if not chosen_metrics:
        return {
            "answered": False,
            "source": "local_sir_compiler",
            "is_offline_draft": True,
            "generated_sql": "",
            "explanation": "No deployable metrics in model.",
            "deployed_view": view_fqn,
            "execution_status": "offline",
            "columns": [],
            "rows": [],
            "row_count": 0,
            "truncated": False,
            "row_limit": None,
        }

    chosen = chosen_metrics[0]
    active_names = proj["active_names"] or {}
    dep_name = active_names.get(chosen.metric_id, chosen.metric_id)
    qual_m = tgt.qualify_metric_ref(model, chosen.metric_id, dep_name) if hasattr(tgt, "qualify_metric_ref") else dep_name
    qual_dims = [
        tgt.qualify_dimension_ref(model, tid, cname) if hasattr(tgt, "qualify_dimension_ref") else cname
        for tid, cname in matched_dims
    ]
    draft_sql = tgt.build_metric_query(view_fqn, [qual_m], dimensions=qual_dims) if view_fqn else ""
    if not deployed_fqn:
        exec_info = {
            "execution_status": "not_deployed",
            "execution_error": "Project is not deployed yet — run Sync first.",
            "rows": [],
        }
    else:
        exec_info = _run_live_sql(tgt, draft_sql, merged_tcfg, eff_creds, scope)
    ran_live = exec_info["execution_status"] == "succeeded"
    exec_failed = exec_info["execution_status"] == "error"
    stale_note = ""
    if exec_failed:
        from semabridge.engine.readiness import clear_deployed_state, is_stale_deployment_error

        if is_stale_deployment_error(exec_info.get("execution_error")):
            clear_deployed_state(store, project_id, tenant_id, actor_id, new_status="ready")
            stale_note = " Deployed view appears stale against current base tables; readiness demoted — re-run Sync."

    explanation = (
        f"Compiled governed SIR metric '{chosen.source_name}' and executed live against '{view_fqn}'."
        if ran_live
        else (
            "Project is not deployed yet (or deployment was demoted) — run Sync before executing live SQL."
            if not deployed_fqn
            else (
                f"Live SQL execution failed on '{view_fqn}': {exec_info.get('execution_error') or 'Unknown SQL error'}.{stale_note}"
                if exec_failed
                else f"Matched governed SIR metric '{chosen.source_name}' on '{view_fqn}'. ({native.error or 'No live warehouse credentials configured'})"
            )
        )
    )
    return {
        "answered": True,
        "source": (
            f"Governed SIR Query · Live {tgt.display_name.split()[0]} Execution"
            if ran_live
            else f"SIR Local Draft ({native.provider_name} offline)"
        ),
        "is_offline_draft": not ran_live,
        "matched_metric": chosen.source_name,
        "generated_sql": draft_sql,
        "explanation": explanation,
        "deployed_view": view_fqn,
        **exec_info,
    }
