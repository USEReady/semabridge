"""REST API Router for the SemaBridge AI layer (AI Studio).

* ``/nl-query``      — Snowflake targets use Cortex Analyst against the selected
  project's deployed, fully qualified semantic view. When Cortex is unavailable
  the caller gets an explicit "Cortex unavailable" answer; the local engine is
  only used for an offline draft when the user asks for one.
* ``/execute-query`` — every statement passes the SQL guard; only read-only
  SELECT / WITH … SELECT runs, on the project's own warehouse connection.
  Nothing is ever fabricated: without a warehouse the answer is "not executed".
* ``/save-verified-query`` — requires an explicit user confirmation and a prior
  successful live execution; stored per project in the database.
"""

from __future__ import annotations

from decimal import Decimal
import logging
import re
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from semabridge.ai.nl_query_engine import QueryResolutionPlan
from semabridge.ai.project_connection import (
    ProjectScope,
    resolve_project_scope,
    route_scope_to_view,
    resolve_project_warehouse_config,
)
from semabridge.ai.semantic_search import SearchHit
from semabridge.ai.verified_queries_service import (
    list_verified_queries_for_project,
    record_query_execution,
    save_verified_query as db_save_verified_query,
)
from semabridge.connectors.sql_guard import (
    SQLSecurityGuardError,
    split_statements,
    strip_sql_comments,
    validate_read_only_sql,
    validate_safe_sql,
)
from semabridge.ontology.store import ontology_store

logger = logging.getLogger("semabridge.api.ai_router")

router = APIRouter(prefix="/api/ai", tags=["semabridge_ai"])

_NOT_EXECUTED = "not executed: no warehouse connection"
_SELECT_RE = re.compile(r"^\s*SELECT\b", re.IGNORECASE)
_WITH_SELECT_RE = re.compile(r"^\s*WITH\b.*\)\s*SELECT\b", re.IGNORECASE | re.DOTALL)


def _strip_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    return value or None


class AISearchRequest(BaseModel):
    query: str
    project_id: Optional[str] = None
    domain: Optional[str] = None
    item_type: Optional[str] = None  # 'CONCEPT', 'METRIC', 'ATTRIBUTE'
    limit: int = Field(default=10, ge=1, le=200)
    min_score: float = Field(default=0.15, ge=0.0)


class NLQueryRequest(BaseModel):
    prompt: str
    dialect: Optional[str] = None
    target: Optional[str] = None
    project_id: Optional[str] = None
    view_name: Optional[str] = None
    semantic_view: Optional[str] = None
    view: Optional[str] = None
    allow_offline_draft: bool = False


class ExecuteQueryRequest(BaseModel):
    sql: str
    target: Optional[str] = None
    project_id: Optional[str] = None
    question: Optional[str] = None
    view_name: Optional[str] = None
    user_id: Optional[str] = None
    limit: int = Field(default=50, ge=1)
    # Kept for request compatibility; simulated data is never produced.
    allow_simulated: bool = False
    card_total: Optional[float] = None
    is_breakdown: bool = False
    query_path: Optional[str] = None
    is_additive: bool = True


class ExecuteQueryResponse(BaseModel):
    success: bool
    target: str
    columns: List[str] = Field(default_factory=list)
    rows: List[List[Any]] = Field(default_factory=list)
    row_count: int = 0
    execution_time_ms: int = 0
    executed_sql: str = ""
    error: Optional[str] = None
    is_simulated: bool = False
    message: Optional[str] = None
    dialect: str = ""
    certified: bool = False
    query_path: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)


class SaveVerifiedQueryRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    project_id: str
    question: str
    sql: str
    confirmed: bool = False  # explicit "Is this answer correct?" confirmation
    name: Optional[str] = None
    target: Optional[str] = None
    view_name: Optional[str] = None
    is_onboarding: bool = False
    domain: Optional[str] = None
    require_certified: bool = False

    @field_validator("project_id", "question", "sql")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("must not be empty")
        return v.strip()


class SaveVerifiedQueryResponse(BaseModel):
    success: bool
    message: str
    target: str
    artifact_path: Optional[str] = None
    verified_query: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Request identity / authorization helpers
# ---------------------------------------------------------------------------

def _request_user_id(request: Optional[Request]) -> Optional[str]:
    if request is None:
        return None
    uid = getattr(request.state, "user_id", None)
    return str(uid) if uid else None


def _split_identifier(name: str) -> List[str]:
    """Split a (possibly quoted) dotted identifier; dots inside quotes are kept."""
    parts: List[str] = []
    buf: List[str] = []
    in_q = False
    for ch in str(name or "").strip():
        if ch == '"':
            in_q = not in_q
            buf.append(ch)
        elif ch == "." and not in_q:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf).strip())
    return [p for p in parts if p]


def _qualify_view_name(view: Optional[str], project_id: Optional[str]) -> Optional[str]:
    """Qualify a caller-supplied view name with the project's deployment db/schema.

    ``VIEW`` -> ``DB.SCHEMA.VIEW`` and ``SCHEMA.VIEW`` -> ``DB.SCHEMA.VIEW``;
    already fully qualified names, or projects without a known deployment
    target, are returned unchanged.
    """
    text = str(view or "").strip()
    if not text or not project_id:
        return view
    parts = _split_identifier(text)
    if len(parts) >= 3:
        return text
    try:
        from semabridge.repository.model_repository import ModelRepository

        info = ModelRepository().get_project_deployment_info(project_id)
    except Exception as exc:
        logger.warning("Could not resolve deployment target of project %s to qualify view %r: %s", project_id, text, exc)
        return text
    db, schema = info.get("database"), info.get("schema")

    def _q(p: str) -> str:
        p = str(p).strip()
        if p.startswith('"'):
            return p
        return f'"{p}"' if re.search(r"[^A-Za-z0-9_$]", p) else p

    if len(parts) == 1 and db and schema:
        return ".".join([_q(db), _q(schema), parts[0]])
    if len(parts) == 2 and db:
        return ".".join([_q(db), *parts])
    logger.info("View %r for project %s left unqualified: no deployment database/schema known", text, project_id)
    return text


def _scope_for(project_id: Optional[str], explicit_view: Optional[str] = None):
    """resolve_project_scope + qualification of a caller-supplied view name."""
    scope = resolve_project_scope(project_id, explicit_view=explicit_view)
    if explicit_view and scope.semantic_view:
        scope.semantic_view = _qualify_view_name(scope.semantic_view, project_id)
    return scope


def _request_user_label(request: Optional[Request]) -> str:
    """Real authenticated user name (falls back to the id)."""
    uid = _request_user_id(request)
    if not uid:
        return ""
    try:
        from semabridge.api.deps import get_current_user_optional

        user = get_current_user_optional(request)
        if user is not None:
            return str(getattr(user, "username", None) or getattr(user, "email", None) or uid)
    except Exception as exc:
        logger.warning("Could not resolve user name for id %s (using the id): %s", uid, exc)
    return uid


def _require_project_access(project_id: Optional[str], request: Optional[Request]) -> None:
    if not project_id or request is None:
        return
    from semabridge.api.services.project_ownership_service import is_project_owned_by_user

    if not is_project_owned_by_user(project_id, _request_user_id(request), log_prefix="AIRouter"):
        raise HTTPException(status_code=403, detail="You do not have access to this project.")


# ---------------------------------------------------------------------------
# Status / search
# ---------------------------------------------------------------------------

@router.get("/status", response_model=Dict[str, Any])
def get_ai_status() -> Dict[str, Any]:
    """Retrieve indexing statistics and status of the embedded AI engine."""
    index = ontology_store.search_index
    fed = ontology_store.get_federated_ontology()
    return {
        "status": "ready",
        "engine": "SemaBridge Multi-Target AI & Semantic Compiler",
        "supported_targets": ["SNOWFLAKE (Cortex Analyst)", "DATABRICKS (AI/BI Genie)", "LOCAL (offline draft)"],
        "total_indexed_documents": len(index.docs),
        "total_domains": len(fed.domains),
        "total_concepts": len(fed.concepts),
        "total_metrics": len(fed.metrics),
        "vector_dimensions": index.vector_dim,
    }


@router.post("/search", response_model=List[SearchHit])
def search_semantic_layer(req: AISearchRequest, request: Request) -> List[SearchHit]:
    """Hybrid search over concepts, metrics and attributes, scoped to the selected project."""
    if not req.query or not req.query.strip():
        raise HTTPException(status_code=400, detail="Search query cannot be empty.")
    _require_project_access(req.project_id, request)
    scope = resolve_project_scope(req.project_id)
    return ontology_store.search_index.search(
        query=req.query,
        domain_filter=req.domain,
        item_type_filter=req.item_type,
        limit=req.limit,
        min_score=req.min_score,
        allowed_domains=scope.allowed_domains,
    )


# ---------------------------------------------------------------------------
# Natural language → SQL
# ---------------------------------------------------------------------------

def _normalize_dialect(req: NLQueryRequest) -> str:
    raw = (req.target or req.dialect or "").strip().upper()
    if not raw and req.project_id:
        try:
            from semabridge.repository.model_repository import ModelRepository
            dep_info = ModelRepository().get_project_deployment_info(req.project_id)
            if isinstance(dep_info, dict) and dep_info.get("platform"):
                raw = str(dep_info["platform"]).strip().upper()
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot resolve target SQL dialect for project '{req.project_id}': {exc}",
            ) from exc
    if not raw:
        raise HTTPException(
            status_code=400,
            detail="Target SQL dialect could not be resolved from project deployment; specify dialect or target explicitly.",
        )
    if raw == "CORTEX":
        return "SNOWFLAKE"
    if raw in ("GENIE", "UNITY_CATALOG"):
        return "DATABRICKS"
    return raw


def _empty_plan(
    prompt: str,
    explanation: str,
    warnings: List[str],
    tables: Optional[List[str]] = None,
    reason_code: str = "INCOMPLETE_ANSWER",
    status: str = "refusal",
    engine_name: str = "none",
) -> QueryResolutionPlan:
    return QueryResolutionPlan(
        status=status,
        original_prompt=prompt,
        detected_metrics=[],
        detected_dimensions=[],
        resolved_tables=tables or [],
        generated_sql=None,
        sql=None,
        confidence_score=0.0,
        explanation=explanation,
        warnings=warnings,
        answerable=False,
        refused=True,
        reason_code=reason_code,
        reason_text=explanation,
        engine=engine_name,
        guard_checks=[],
    )


def _verify_free_form_plan_checks(sql: str, prompt: str, engine: Any) -> tuple[bool, Optional[str]]:
    """Run plan checks (join path, multi-fact, window dimensions, semi-additive) on free-form SQL."""
    if not engine or not getattr(engine, "ontology", None):
        return True, None
    ont = engine.ontology
    sql_u = sql.upper()

    # 1. Window metrics check
    for m in getattr(ont, "metrics", []) or []:
        m_name = (getattr(m, "name", None) or "").upper()
        if m_name and re.search(rf"\b{re.escape(m_name)}\b", sql_u):
            is_win, req_dims = engine._is_window_metric(getattr(m, "sql_expression", ""), getattr(m, "description", ""), m_name)
            if is_win and req_dims:
                missing = []
                for rd in req_dims:
                    rd_c = rd.split(".")[-1].strip().upper()
                    if not re.search(rf"\b{re.escape(rd_c)}\b", sql_u) and not (prompt and re.search(rf"\b{re.escape(rd_c)}\b", prompt.upper())):
                        missing.append(rd)
                if missing:
                    return False, f"Window metric '{m.name}' missing required partition dimension(s): {', '.join(missing)}"

    # 2. Semi-additive metrics check
    for m in getattr(ont, "metrics", []) or []:
        m_name = (getattr(m, "name", None) or "").upper()
        if m_name and re.search(rf"\b{re.escape(m_name)}\b", sql_u):
            semi_dim = engine._get_semi_additive_dimension(m, getattr(ont, "concepts", None))
            if semi_dim:
                sd_c = semi_dim.split(".")[-1].strip().upper()
                if not re.search(rf"\b{re.escape(sd_c)}\b", sql_u):
                    return False, f"Semi-additive metric '{m.name}' has non-additive dimension '{semi_dim}' and cannot be summed without grouping or filtering by it"

    # 3. Multi-source join check
    matched_metrics = [
        m for m in getattr(ont, "metrics", []) or []
        if getattr(m, "name", None) and re.search(rf"\b{re.escape(m.name.upper())}\b", sql_u)
    ]
    distinct_concepts = list(dict.fromkeys(m.concept for m in matched_metrics if getattr(m, "concept", None)))
    if len(distinct_concepts) > 1 and "WITH " not in sql_u and "CROSS JOIN" not in sql_u:
        return False, f"Direct join across multiple source concepts detected ({', '.join(distinct_concepts)}) without conformed dimensions or CTE"

    return True, None


def _resolve_project_grain_and_keys(project_id: Optional[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    table_grain: Dict[str, Any] = {}
    key_uniqueness: Dict[str, Any] = {}
    if not project_id:
        return table_grain, key_uniqueness
    try:
        from semabridge.api.services.project_shared import get_project_snapshots
        snaps = get_project_snapshots(project_id)
        if snaps:
            snap = snaps[-1]
            if hasattr(snap, "key_uniqueness"):
                key_uniqueness.update(getattr(snap, "key_uniqueness", {}) or {})
            elif isinstance(snap, dict) and "key_uniqueness" in snap:
                key_uniqueness.update(snap.get("key_uniqueness") or {})
            if hasattr(snap, "table_grain"):
                table_grain.update(getattr(snap, "table_grain", {}) or {})
            elif isinstance(snap, dict) and "table_grain" in snap:
                table_grain.update(snap.get("table_grain") or {})
    except Exception as exc:
        logger.warning("Failed to resolve project grain/keys for project %s: %s", project_id, exc)
    return table_grain, key_uniqueness


def _try_cortex(prompt: str, scope: ProjectScope) -> tuple[Optional[QueryResolutionPlan], Optional[Dict[str, Any]]]:
    """Ask Cortex Analyst; returns (plan, structured error info)."""
    if not scope.semantic_view:
        if not scope.project_id:
            return None, {
                "reason_code": "NO_PROJECT",
                "status": "metadata_unavailable",
                "engine": "snowflake_cortex",
                "message": "Select a project in Scope to query its deployed semantic view, or select 'Local' to generate an offline draft.",
            }
        reason = scope.deploy_error or "the project has no deployed semantic view"
        return None, {
            "reason_code": "NO_DEPLOYED_VIEW",
            "status": "metadata_unavailable",
            "engine": "snowflake_cortex",
            "message": f"No deployed semantic view ({reason}). Select 'Local' to generate an offline draft.",
        }
    try:
        from semabridge.ai.cortex_analyst_client import call_cortex_analyst

        sf = resolve_project_warehouse_config(scope.project_id, "SNOWFLAKE")
        if sf is None or not getattr(sf, "private_key", None):
            return None, {
                "reason_code": "CORTEX_AUTH_NOT_CONFIGURED",
                "status": "metadata_unavailable",
                "engine": "snowflake_cortex",
                "message": "Snowflake key-pair authentication is not configured for this project. Select 'Local' to generate an offline draft.",
            }
        resp = call_cortex_analyst(prompt=prompt, semantic_view=scope.semantic_view, config=sf)
        sql = (resp.get("generated_sql") or "").strip()
        if not sql:
            return None, {
                "reason_code": "UNANSWERABLE_QUESTION",
                "status": "refusal",
                "engine": "snowflake_cortex",
                "message": resp.get("explanation") or "Cortex Analyst could not interpret this as a data query and returned no SQL.",
            }
        try:
            validate_safe_sql(sql)
        except SQLSecurityGuardError as sge:
            return None, {
                "reason_code": "VALIDATION_FAILED",
                "status": "validation_failure",
                "engine": "snowflake_cortex",
                "message": str(sge),
                "warnings": [str(sge)],
            }

        from semabridge.ai.sql_validator import validate_and_rewrite_generated_sql
        from semabridge.ai.semantic_sql_governance import (
            _extract_dimension_names_from_sv_sql,
            _extract_metric_names_from_sv_sql,
        )
        model_meta = getattr(ontology_store.query_engine, "ontology", None)
        tg, ku = _resolve_project_grain_and_keys(scope.project_id)
        validation = validate_and_rewrite_generated_sql(
            sql=sql,
            prompt=prompt,
            dialect="snowflake",
            model_metadata=model_meta,
            semantic_view_name=scope.semantic_view,
            table_grain=tg,
            key_uniqueness=ku,
        )

        if not validation.allowed:
            return None, {
                "reason_code": validation.warnings[0] if validation.warnings else "VALIDATION_FAILED",
                "status": "validation_failure",
                "engine": "snowflake_cortex",
                "message": validation.refusal_reason or "Cortex SQL rejected by governance guard.",
                "warnings": list(validation.warnings or []),
            }

        effective_sql = validation.rewritten_sql or sql
        effective_path = validation.query_path
        detected_metrics = _extract_metric_names_from_sv_sql(effective_sql)
        detected_dims = [d.split(".")[-1] for d in _extract_dimension_names_from_sv_sql(effective_sql)]

        req_id = resp.get("request_id")
        cortex_engine = f"snowflake_cortex:{req_id}" if req_id else "snowflake_cortex"
        plan = QueryResolutionPlan(
            original_prompt=prompt,
            detected_metrics=detected_metrics,
            detected_dimensions=detected_dims,
            resolved_tables=[scope.semantic_view],
            generated_sql=effective_sql,
            sql=effective_sql,
            confidence_score=0.95,
            explanation=f"[Snowflake Cortex Analyst] {resp.get('explanation', '')}".strip(),
            warnings=validation.warnings,
            assumptions=validation.assumptions,
            guard_checks=validation.checks,
            suggested_metrics=getattr(validation, "suggested_metrics", []),
            query_path=effective_path,
            is_certified=validation.is_certified_eligible and validation.checks_passed and effective_path in ("semantic_view", "rewritten to governed"),
            view=scope.semantic_view,
            semantic_view=scope.semantic_view,
            engine=cortex_engine,
        )
        return plan, None
    except Exception as exc:
        logger.warning("Cortex Analyst unavailable: %s", exc)
        return None, {
            "reason_code": "CORTEX_UNAVAILABLE",
            "status": "metadata_unavailable",
            "engine": "snowflake_cortex",
            "message": f"Cortex Analyst unavailable ({exc}). Select 'Local' to generate an offline draft.",
        }


def _local_plan(engine, prompt: str, dialect: str, scope: ProjectScope, offline_label: bool) -> QueryResolutionPlan:
    plan = engine.resolve_query(
        prompt,
        dialect=dialect,
        semantic_view=scope.semantic_view,
        allowed_domains=scope.allowed_domains,
        deployment_error=scope.deploy_error,
        # Physical-table SQL only when the user asked for an offline draft
        # (or LOCAL); otherwise the engine refuses instead of returning
        # unlabelled physical SQL.
        offline_draft=bool(offline_label),
    )
    plan.engine = "local"
    if getattr(plan, "refused", False):
        if (
            getattr(plan, "reason_code", None) == "UNKNOWN_METRIC"
            and not scope.project_id
            and not getattr(ontology_store, "_demo_seeded_fallback", False)
        ):
            if hasattr(ontology_store, "seed_demo_domains"):
                ontology_store._demo_seeded_fallback = True
                ontology_store.seed_demo_domains()
                if ontology_store.query_engine:
                    return _local_plan(ontology_store.query_engine, prompt, dialect, scope, offline_label)
        plan.status = "refusal"
        plan.generated_sql = None
        plan.sql = None
        plan.guard_checks = []
        return plan
    if getattr(plan, "generated_sql", None):
        from semabridge.ai.sql_validator import validate_and_rewrite_generated_sql, metadata_from_domain, select_domain_for_view
        tg, ku = _resolve_project_grain_and_keys(scope.project_id)
        local_meta = None
        if scope.project_id:
            try:
                proj_domains = ontology_store.get_project_domains(scope.project_id) if hasattr(ontology_store, "get_project_domains") else []
                if proj_domains:
                    domain_map = {
                        (getattr(d, "name", None) or getattr(d, "domain", None) or str(getattr(d, "id", f"dom_{idx}"))): d
                        for idx, d in enumerate(proj_domains)
                    }
                    domain = select_domain_for_view(
                        type("Fed", (), {"domains": domain_map})(),
                        scope.semantic_view,
                        project_id=scope.project_id,
                    )
                    if domain:
                        local_meta = metadata_from_domain(
                            domain,
                            view=scope.semantic_view,
                            platform=(dialect or "").lower(),
                            table_grain=tg,
                            key_uniqueness=ku,
                        )
            except Exception as exc:
                logger.warning("Failed to load ontology domain for project %s: %s", scope.project_id, exc)
                local_meta = None
        if local_meta is None and not scope.project_id:
            local_meta = getattr(engine, "ontology", None)
        validation = validate_and_rewrite_generated_sql(
            sql=plan.generated_sql,
            model=local_meta,
            question=prompt,
        )
        if not validation.allowed:
            plan.status = "validation_failure"
            plan.answerable = False
            plan.refused = True
            plan.reason_code = validation.warnings[0] if validation.warnings else "VALIDATION_FAILED"
            plan.reason_text = validation.refusal_reason or "Query rejected by governance guard."
            plan.explanation = plan.reason_text
            plan.generated_sql = None
            plan.sql = None
            plan.guard_checks = []
            plan.plan_checks_passed = False
            plan.query_path = "none"
        else:
            if validation.rewritten_sql:
                plan.generated_sql = validation.rewritten_sql
                plan.sql = validation.rewritten_sql
            plan.query_path = validation.query_path
            if hasattr(plan, "warnings"):
                plan.warnings.extend([w for w in validation.warnings if w not in plan.warnings])
            if hasattr(plan, "assumptions"):
                plan.assumptions.extend([a for a in validation.assumptions if a not in plan.assumptions])
            if hasattr(plan, "guard_checks"):
                plan.guard_checks.extend(validation.checks)
            if hasattr(plan, "is_certified"):
                plan.is_certified = validation.is_certified_eligible and validation.checks_passed and validation.query_path in ("semantic_view", "rewritten to governed")
    if offline_label and hasattr(plan, "explanation"):
        plan.explanation = f"[Offline Draft - Local Engine] {plan.explanation}"
        if hasattr(plan, "warnings"):
            plan.warnings.append("Offline draft generated by the local engine at the user's request; not produced by Cortex Analyst.")
    return plan


def is_query_verified_by_execution(sql: str, project_id: Optional[str] = None) -> bool:
    """Return True when ``sql`` has a successful live execution receipt in the database."""
    from semabridge.ai.verified_queries_service import has_successful_execution

    return has_successful_execution(sql, project_id=project_id)


def clear_verified_executions(project_id: Optional[str] = None) -> None:
    """Clear recorded execution receipts (test helper)."""
    try:
        from semabridge.repository.orm.ai_models import AIQueryExecutionRow
        from semabridge.repository.orm.session_factory import db_manager

        with db_manager.get_session() as session:
            q = session.query(AIQueryExecutionRow)
            if project_id:
                q = q.filter(AIQueryExecutionRow.project_id == project_id)
            q.delete()
            session.commit()
    except Exception as exc:
        logger.warning("Could not clear verified execution receipts (project=%s): %s", project_id, exc)


@router.post("/nl-query", response_model=QueryResolutionPlan)
def resolve_natural_language_query(req: NLQueryRequest, request: Request) -> QueryResolutionPlan:
    """Translate a question into governed SQL for the selected project."""
    if not req.prompt or not req.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt cannot be empty.")
    engine = ontology_store.query_engine
    if not engine:
        return _empty_plan(
            req.prompt,
            "NL Query Engine metadata is not initialized yet.",
            ["NL Query Engine not initialized."],
            reason_code="ENGINE_NOT_INITIALIZED",
            status="metadata_unavailable",
        )
    _require_project_access(req.project_id, request)

    dialect = _normalize_dialect(req)
    explicit_view = req.view or req.semantic_view or req.view_name
    try:
        scope = _scope_for(req.project_id, explicit_view=explicit_view)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    route_scope_to_view(req.prompt, scope)
    if scope.candidate_views and not scope.semantic_view:
        plan = _empty_plan(
            req.prompt,
            scope.routing_message or "The question matches several semantic views; choose one.",
            ["ambiguous semantic view: " + ", ".join(scope.candidate_views)],
            reason_code="AMBIGUOUS_SEMANTIC_VIEW",
            status="refusal",
        )
        plan.answerable = False
        plan.candidate_views = list(scope.candidate_views)
        return plan
    return _with_answer_source(_enforce_pairing_gate(_resolve_nl(req, engine, dialect, scope), scope), scope)


def _pairing_refusal(
    plan: QueryResolutionPlan,
    scope: ProjectScope,
    metrics: List[str],
    dims: List[str],
    reason_code: str,
    msg: str,
) -> QueryResolutionPlan:
    return QueryResolutionPlan(
        status="refusal",
        original_prompt=plan.original_prompt,
        detected_metrics=metrics,
        detected_dimensions=dims,
        generated_sql=None,
        sql=None,
        confidence_score=0.0,
        explanation=msg,
        warnings=list(getattr(plan, "warnings", None) or []) + [msg],
        answerable=False,
        refused=True,
        reason_code=reason_code,
        reason_text=msg,
        engine=plan.engine,
        view=scope.semantic_view,
        semantic_view=scope.semantic_view,
        query_path="none",
        is_certified=False,
    )


def _enforce_pairing_gate(plan: QueryResolutionPlan, scope: ProjectScope) -> QueryResolutionPlan:
    """Enforce validate_metric_dimension_pairing on every governed/local Ask AI plan (including Cortex)."""
    if getattr(plan, "status", "success") != "success" or not scope.project_id:
        return plan
    sql_text = str(getattr(plan, "generated_sql", None) or "")
    metrics = list(getattr(plan, "detected_metrics", None) or [])
    dims: List[str] = []
    if sql_text and "SEMANTIC_VIEW" in sql_text.upper():
        try:
            from semabridge.ai.semantic_sql_governance import (
                _extract_dimension_names_from_sv_sql,
                _extract_metric_names_from_sv_sql,
            )
            sv_metrics = _extract_metric_names_from_sv_sql(sql_text)
            if sv_metrics:
                metrics = sv_metrics
            dims = _extract_dimension_names_from_sv_sql(sql_text)
        except Exception as exc:
            logger.warning("Pairing gate SQL extraction failed for %s: %s", scope.project_id, exc)
            return _pairing_refusal(
                plan, scope, metrics, dims, "VALIDATION_FAILED",
                f"Cannot verify metric-dimension pairing from generated SQL: {exc}",
            )
        if not dims and re.search(r"\bDIMENSIONS\b", sql_text, re.I):
            return _pairing_refusal(
                plan, scope, metrics, dims, "VALIDATION_FAILED",
                "Generated SEMANTIC_VIEW SQL declares DIMENSIONS that could not be parsed for pairing validation.",
            )
    if not dims:
        dims = [d for d in (getattr(plan, "detected_dimensions", None) or []) if "." in str(d)]
    if not metrics or not dims:
        return plan
    try:
        from semabridge.api.routers.reconciliation_router import validate_metric_dimension_pairing

        for m in metrics:
            validate_metric_dimension_pairing(scope.project_id, m, dims)
    except ValueError as exc:
        return _pairing_refusal(plan, scope, metrics, dims, "UNANSWERABLE_METRIC", str(exc))
    return plan


def _with_answer_source(plan: QueryResolutionPlan, scope: ProjectScope) -> QueryResolutionPlan:
    """Stamp which semantic view / domain answered (shown in Ask AI)."""
    if getattr(plan, "refused", False) or getattr(plan, "status", "success") != "success":
        plan.answered_by_view = None
        return plan
    if scope.semantic_view and not plan.answered_by_view:
        plan.answered_by_view = scope.semantic_view
    if scope.semantic_view:
        plan.view = scope.semantic_view
        plan.semantic_view = scope.semantic_view
    elif plan.answered_by_view:
        plan.view = plan.answered_by_view
        plan.semantic_view = plan.answered_by_view
    if not plan.answered_by_domain:
        plan.answered_by_domain = scope.answered_by_domain or (
            next((d for d, v in scope.domain_views.items() if v == scope.semantic_view), None)
        )
    return plan


def _resolve_nl(req: NLQueryRequest, engine: Any, dialect: str, scope: ProjectScope) -> QueryResolutionPlan:
    if scope.project_id:
        try:
            from semabridge.ai.verified_queries_service import find_matching_verified_query

            matched_vqr = find_matching_verified_query(
                scope.project_id,
                req.prompt,
                view_name=scope.semantic_view,
                target=req.target or dialect,
                exclude_failed_certification=True,
            )
            if matched_vqr and matched_vqr.get("_withheld"):
                reason = str(matched_vqr.get("reason") or "Verified query withheld because deployment was superseded.")
                return QueryResolutionPlan(
                    status="refusal",
                    original_prompt=req.prompt,
                    generated_sql=None,
                    sql=None,
                    confidence_score=0.0,
                    explanation=reason,
                    answerable=False,
                    refused=True,
                    reason_code="VERIFIED_QUERY_WITHHELD",
                    reason_text=reason,
                    engine=(req.target or dialect or "local").lower(),
                    is_draft=False,
                    answered_by_view=scope.semantic_view,
                    view=scope.semantic_view,
                    semantic_view=scope.semantic_view,
                    query_path="verified_query_superseded",
                    is_certified=False,
                )
            if matched_vqr and matched_vqr.get("sql"):
                v_sql = str(matched_vqr["sql"]).strip()
                v_name = str(matched_vqr.get("name") or matched_vqr.get("question") or matched_vqr.get("id") or "")
                return QueryResolutionPlan(
                    original_prompt=req.prompt,
                    generated_sql=v_sql,
                    sql=v_sql,
                    confidence_score=1.0,
                    explanation=f"Reused verified query '{v_name}'.",
                    answerable=True,
                    refused=False,
                    engine=(req.target or dialect or "local").lower(),
                    is_draft=False,
                    answered_by_view=matched_vqr.get("view_name") or scope.semantic_view,
                    answered_by_domain=matched_vqr.get("domain"),
                    view=matched_vqr.get("view_name") or scope.semantic_view,
                    semantic_view=matched_vqr.get("view_name") or scope.semantic_view,
                    query_path="verified_query",
                    is_certified=True,
                    verified_query_reused=True,
                    verified_query_id=str(matched_vqr.get("id") or ""),
                    verified_query_name=v_name,
                    verified_query_question=str(matched_vqr.get("question") or ""),
                )
        except Exception as vqr_exc:
            logger.debug("Verified query lookup skipped: %s", vqr_exc)

    explicit_local = (req.target or "").upper() == "LOCAL"
    if dialect == "SNOWFLAKE" and not explicit_local:
        cortex_plan, cortex_error = _try_cortex(req.prompt, scope)
        if cortex_plan is not None:
            return cortex_plan
        err_info = cortex_error if isinstance(cortex_error, dict) else {
            "reason_code": "CORTEX_UNAVAILABLE",
            "status": "metadata_unavailable",
            "engine": "snowflake_cortex",
            "message": str(cortex_error or "Cortex unavailable; select 'Local' to generate an offline draft."),
        }
        if err_info.get("status") in ("refusal", "validation_failure") or not req.allow_offline_draft:
            return _empty_plan(
                req.prompt,
                err_info["message"],
                err_info.get("warnings") or [err_info["message"]],
                reason_code=err_info["reason_code"],
                status=err_info["status"],
                engine_name=err_info.get("engine", "snowflake_cortex"),
            )
        return _local_plan(engine, req.prompt, dialect, scope, offline_label=True)

    if scope.allowed_domains is not None and not scope.allowed_domains:
        return _empty_plan(
            req.prompt,
            "The selected project has no ontology domains attached or generated yet.",
            ["no project domains"],
            reason_code="NO_PROJECT_DOMAINS",
            status="metadata_unavailable",
        )
    return _local_plan(engine, req.prompt, dialect, scope, offline_label=explicit_local or req.allow_offline_draft)


# ---------------------------------------------------------------------------
# Query execution
# ---------------------------------------------------------------------------

def _guard_statements(exec_sql: str) -> None:
    """Every statement must pass the SQL guard and be a read-only SELECT."""
    statements = [strip_sql_comments(s).strip() for s in split_statements(exec_sql)]
    statements = [s for s in statements if s]
    if not statements:
        raise HTTPException(
            status_code=422,
            detail={"code": "NO_EXECUTABLE_SQL", "message": "SQL query cannot be empty or comment-only."},
        )
    for stmt in statements:
        try:
            validate_safe_sql(stmt)
            validate_read_only_sql(stmt, warn_only=False)
        except SQLSecurityGuardError as sge:
            logger.warning("SQL execution guard rejected query: %s", sge)
            raise HTTPException(status_code=400, detail=str(sge))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"SQL validation error: {exc}")
        if not (_SELECT_RE.match(stmt) or _WITH_SELECT_RE.match(stmt)):
            raise HTTPException(status_code=400, detail="Only read-only SELECT statements are permitted.")


def _not_executed(target: str, sql: str, reason: str, elapsed_ms: int = 0) -> ExecuteQueryResponse:
    return ExecuteQueryResponse(
        success=False,
        target=target,
        execution_time_ms=elapsed_ms,
        executed_sql=sql,
        is_simulated=False,
        error=f"{_NOT_EXECUTED}: {reason}",
        message=_NOT_EXECUTED,
        dialect=target,
    )


def _failed(target: str, sql: str, exc: Exception, elapsed_ms: int) -> ExecuteQueryResponse:
    return ExecuteQueryResponse(
        success=False,
        target=target,
        execution_time_ms=elapsed_ms,
        executed_sql=sql,
        is_simulated=False,
        error=str(exc),
        message=f"{target.title()} query execution failed: {exc}",
        dialect=target,
    )


def _jsonable_rows(raw_rows) -> List[List[Any]]:
    if not raw_rows:
        return []
    return [
        [v if v is None or isinstance(v, (int, float, bool, str)) else str(v) for v in r]
        for r in raw_rows
    ]


def _record(req: ExecuteQueryRequest, target: str, clean_sql: str, row_count: int, elapsed_ms: int, user_id: Optional[str]) -> None:
    try:
        record_query_execution(
            clean_sql,
            target=target,
            row_count=row_count,
            success=True,
            is_simulated=False,
            project_id=req.project_id,
            question=req.question or "",
            view_name=req.view_name,
            user_id=user_id or req.user_id,
            execution_time_ms=elapsed_ms,
        )
    except Exception as exc:
        logger.warning("Failed to record %s query execution: %s", target, exc)


def _execute_snowflake(
    req: ExecuteQueryRequest,
    clean_sql: str,
    exec_sql: str,
    user_id: Optional[str],
    owner_id: Optional[str] = None,
) -> ExecuteQueryResponse:
    from semabridge.ai.executors.warehouse_sql_executor import execute_snowflake
    return execute_snowflake(
        req, clean_sql, exec_sql, user_id,
        owner_id=owner_id,
        resolve_warehouse_cfg=resolve_project_warehouse_config,
        not_executed_fn=_not_executed,
        failed_fn=_failed,
        record_fn=_record,
        jsonable_rows_fn=_jsonable_rows,
        response_cls=ExecuteQueryResponse,
        logger=logger,
    )


def _execute_databricks(
    req: ExecuteQueryRequest,
    clean_sql: str,
    exec_sql: str,
    user_id: Optional[str],
    owner_id: Optional[str] = None,
) -> ExecuteQueryResponse:
    from semabridge.ai.executors.warehouse_sql_executor import execute_databricks
    return execute_databricks(
        req, clean_sql, exec_sql, user_id,
        owner_id=owner_id,
        resolve_warehouse_cfg=resolve_project_warehouse_config,
        not_executed_fn=_not_executed,
        failed_fn=_failed,
        record_fn=_record,
        response_cls=ExecuteQueryResponse,
        logger=logger,
    )


def check_query_results(
    columns: List[str],
    rows: List[List[Any]],
    card_total: Optional[float] = None,
    tolerance: float = 1e-3,
    is_additive: bool = True,
    metric_col_name: Optional[str] = None,
) -> Tuple[List[str], bool]:
    """Run post-execution result sanity checks:
    1. Breakdown total must not exceed overall metric total (within tolerance)
    2. Flag large share of NULL groups (>= 30%)
    3. Grouped total vs card value compared
    Returns (warnings, is_valid). If any check fails, is_valid is False.
    """
    warnings: List[str] = []
    if not rows or not columns:
        return warnings, True

    _DIM_KEYWORDS = {
        "YEAR", "MONTH", "DAY", "DATE", "QUARTER", "WEEK", "HOUR", "MINUTE", "SECOND",
        "ID", "CODE", "INDEX", "RANK", "ROW_NUM", "ROW_NUMBER", "KEY"
    }

    target_metric_norm = metric_col_name.strip().upper() if metric_col_name else None
    metric_indices = []
    dim_indices = []

    for col_idx, col_name in enumerate(columns):
        c_clean = str(col_name).strip().strip('"').upper()
        vals = [r[col_idx] for r in rows if r[col_idx] is not None]
        all_numeric = bool(vals) and all(
            isinstance(v, (int, float, Decimal)) or (isinstance(v, str) and v.replace(".", "", 1).replace("-", "", 1).isdigit())
            for v in vals
        )
        if target_metric_norm and (c_clean == target_metric_norm or c_clean.endswith(f".{target_metric_norm}")):
            metric_indices.insert(0, col_idx)
        elif all_numeric and c_clean not in _DIM_KEYWORDS and not any(c_clean.endswith(f"_{sfx}") for sfx in ("ID", "KEY", "CODE")):
            metric_indices.append(col_idx)
        else:
            dim_indices.append(col_idx)

    is_breakdown = len(dim_indices) > 0 and len(rows) > 1

    if is_breakdown and metric_indices and is_additive:
        m_idx = metric_indices[0]
        try:
            breakdown_total = sum(float(r[m_idx]) for r in rows if r[m_idx] is not None)
            if card_total is not None and card_total > 0:
                max_allowed = card_total * (1.0 + tolerance)
                if breakdown_total > max_allowed:
                    warnings.append(
                        f"possible double counting: additive metric breakdown total ({breakdown_total:.2f}) exceeds overall metric total ({card_total:.2f})"
                    )
                diff = abs(breakdown_total - card_total)
                if diff > tolerance * max(1.0, abs(card_total)):
                    warnings.append(
                        f"possible double counting: grouped total ({breakdown_total:.2f}) differs from card value ({card_total:.2f})"
                    )
        except (ValueError, TypeError) as num_err:
            logger.debug("Failed computing metric card total difference: %s", num_err)

    if is_breakdown and dim_indices:
        d_idx = dim_indices[0]
        null_count = sum(
            1 for r in rows
            if r[d_idx] is None or str(r[d_idx]).strip().upper() in ("NULL", "NONE", "")
        )
        if len(rows) > 0 and (null_count / len(rows)) >= 0.30:
            warnings.append(f"large share of NULL dimension groups detected ({null_count}/{len(rows)} rows are NULL)")

    is_valid = len(warnings) == 0
    return warnings, is_valid


def execute_semantic_query(
    req: ExecuteQueryRequest,
    user_id: Optional[str] = None,
    owner_id: Optional[str] = None,
) -> ExecuteQueryResponse:
    """Guard and execute SQL on the project's warehouse (no fabricated data)."""
    raw_sql = str(req.sql or "")
    clean_sql = raw_sql.strip().rstrip(";").strip()
    exec_sql = strip_sql_comments(clean_sql).strip()
    if not exec_sql:
        raise HTTPException(
            status_code=422,
            detail={"code": "NO_EXECUTABLE_SQL", "message": "SQL query cannot be empty or comment-only."},
        )
    _guard_statements(exec_sql)
    if not re.search(r"\blimit\s+\d+\s*$", exec_sql, re.IGNORECASE):
        exec_sql = f"{exec_sql} LIMIT {int(req.limit)}"

    from semabridge.ai.sql_validator import validate_and_rewrite_generated_sql, metadata_from_domain, select_domain_for_view
    from semabridge.connectors.sql_guard import validate_read_only_sql

    server_resolved_view = None
    if req.project_id:
        try:
            from semabridge.repository.model_repository import ModelRepository
            repo = ModelRepository()
            if hasattr(repo, "list_project_deployments"):
                deployments = repo.list_project_deployments(req.project_id, include_unmanaged=True)
                latest = next((d for d in deployments if d.get("is_latest")), None)
                if latest and latest.get("semantic_view"):
                    server_resolved_view = latest["semantic_view"]
            if not server_resolved_view:
                dep_info = repo.get_project_deployment_info(req.project_id)
                if dep_info and dep_info.get("semantic_view"):
                    server_resolved_view = dep_info["semantic_view"]
        except Exception as exc:
            logger.warning("Failed resolving deployment info for project %s: %s", req.project_id, exc)
        if not server_resolved_view:
            scope = _scope_for(req.project_id)
            if scope and scope.semantic_view:
                server_resolved_view = scope.semantic_view

    # b. Governed queries must target the server-resolved view
    sv_match = re.search(r"\bSEMANTIC_VIEW\s*\(\s*([^\s,()]+)", clean_sql, re.IGNORECASE)
    if sv_match:
        target_view_in_sql = sv_match.group(1).strip()
        def _norm_v(v: str) -> str:
            return ".".join(p.strip().strip('"').strip("'").upper() for p in v.split(".") if p.strip())
        norm_sql_view = _norm_v(target_view_in_sql)
        norm_server_view = _norm_v(server_resolved_view) if server_resolved_view else ""
        is_match = bool(norm_server_view and norm_sql_view == norm_server_view)
        if not is_match and norm_server_view and ("." not in target_view_in_sql or "." not in server_resolved_view):
            is_match = (norm_sql_view.split(".")[-1] == norm_server_view.split(".")[-1])
        if not is_match:
            raise HTTPException(status_code=400, detail="query targets a view outside this project")

    target = (req.target or "").strip().upper()
    if not target and req.project_id:
        try:
            from semabridge.repository.model_repository import ModelRepository
            dep_info = ModelRepository().get_project_deployment_info(req.project_id)
            if isinstance(dep_info, dict) and dep_info.get("platform"):
                target = str(dep_info["platform"]).strip().upper()
        except Exception:
            target = ""
    if not target:
        raise HTTPException(
            status_code=400,
            detail="Execution target could not be resolved from project deployment; specify target explicitly.",
        )

    model_meta = None
    tg, ku = _resolve_project_grain_and_keys(req.project_id)
    if req.project_id:
        try:
            proj_domains = ontology_store.get_project_domains(req.project_id) if hasattr(ontology_store, "get_project_domains") else []
            if proj_domains:
                domain_map = {
                    (getattr(d, "name", None) or getattr(d, "domain", None) or str(getattr(d, "id", f"dom_{idx}"))): d
                    for idx, d in enumerate(proj_domains)
                }
                domain = select_domain_for_view(
                    type("Fed", (), {"domains": domain_map})(),
                    server_resolved_view,
                    project_id=req.project_id,
                )
                if domain:
                    target_platform = target.lower()
                    model_meta = metadata_from_domain(
                        domain,
                        view=server_resolved_view,
                        platform=target_platform,
                        table_grain=tg,
                        key_uniqueness=ku,
                    )
        except Exception as exc:
            logger.warning("Failed to load ontology domain for project %s: %s", req.project_id, exc)
            model_meta = None
    if model_meta is None and not req.project_id:
        model_meta = getattr(ontology_store.query_engine, "ontology", None)

    validation = validate_and_rewrite_generated_sql(
        sql=clean_sql,
        model=model_meta,
        question=req.question or "",
    )
    if not validation.allowed:
        raise HTTPException(status_code=400, detail=validation.refusal_reason or "SQL rejected by governance guard.")

    if validation.rewritten_sql:
        clean_sql = validation.rewritten_sql
        # Re-verify rewritten SQL through the validator before execution
        reval = validate_and_rewrite_generated_sql(
            sql=clean_sql,
            model=model_meta,
            question=req.question or "",
        )
        if not reval.allowed:
            raise HTTPException(status_code=400, detail=reval.refusal_reason or "Rewritten SQL rejected by governance guard.")
        exec_sql = strip_sql_comments(clean_sql).strip()
        if not re.search(r"\blimit\s+\d+\s*$", exec_sql, re.IGNORECASE):
            exec_sql = f"{exec_sql} LIMIT {int(req.limit)}"
        # Re-verify rewritten SQL for safety before execution
        _guard_statements(exec_sql)

    validate_read_only_sql(exec_sql, warn_only=False)

    if target in ("SNOWFLAKE", "CORTEX"):
        is_free_form = "SEMANTIC_VIEW(" not in exec_sql.upper()
        if is_free_form and ontology_store.query_engine:
            checks_ok, fail_msg = _verify_free_form_plan_checks(exec_sql, req.question or "", ontology_store.query_engine)
            if not checks_ok:
                raise HTTPException(status_code=400, detail=f"Free-form SQL rejected by governance guard: {fail_msg}")
        resp = _execute_snowflake(req, clean_sql, exec_sql, user_id, owner_id=owner_id)
    elif target in ("DATABRICKS", "GENIE"):
        resp = _execute_databricks(req, clean_sql, exec_sql, user_id, owner_id=owner_id)
    else:
        return _not_executed("LOCAL", exec_sql, "the local engine has no external warehouse connection.")

    # Compute backend metric total via SEMANTIC_VIEW query with identical filters if card_total was not provided
    computed_card_total = req.card_total
    if computed_card_total is None and resp.success and resp.rows and "SEMANTIC_VIEW(" in clean_sql.upper():
        dim_match = re.search(r"(?i)\bDIMENSIONS\s+([^)]*?)(?=\bWHERE\b|\))", clean_sql)
        if dim_match:
            card_sql = re.sub(r"(?i)\s*\bDIMENSIONS\s+[^)]*?(?=\bWHERE\b|\))", "", clean_sql)
            card_sql = re.sub(r"(?i)^SELECT\s+.*?\s+FROM\s+SEMANTIC_VIEW\(", "SELECT * FROM SEMANTIC_VIEW(", card_sql.strip())
            card_sql_exec = strip_sql_comments(card_sql).strip()
            if not re.search(r"\blimit\s+\d+\s*$", card_sql_exec, re.IGNORECASE):
                card_sql_exec = f"{card_sql_exec} LIMIT 1"
            try:
                card_resp = None
                if target in ("SNOWFLAKE", "CORTEX"):
                    card_resp = _execute_snowflake(req, card_sql, card_sql_exec, user_id, owner_id=owner_id)
                elif target in ("DATABRICKS", "GENIE"):
                    card_resp = _execute_databricks(req, card_sql, card_sql_exec, user_id, owner_id=owner_id)
                if card_resp and card_resp.success and card_resp.rows and card_resp.rows[0]:
                    for val in card_resp.rows[0]:
                        if val is not None and isinstance(val, (int, float, Decimal)):
                            computed_card_total = float(val)
                            break
                        elif val is not None and isinstance(val, str) and val.replace(".", "", 1).replace("-", "", 1).isdigit():
                            computed_card_total = float(val)
                            break
            except Exception as card_err:
                logger.debug("Backend card_total query failed (non-fatal): %s", card_err)

    # Extract target metric name from SQL if present
    target_metric_col = req.view_name
    if not target_metric_col:
        m_match = re.search(r"(?i)\bMETRICS\s+([A-Za-z0-9_.\"]+)", clean_sql)
        if m_match:
            target_metric_col = m_match.group(1).strip().strip('"').split(".")[-1]

    # Requirement 3 & 4: Result checks and Certified label
    if resp.success and resp.rows:
        res_warns, is_valid = check_query_results(
            resp.columns,
            resp.rows,
            card_total=computed_card_total,
            is_additive=req.is_additive,
            metric_col_name=target_metric_col,
        )
        if res_warns:
            resp.warnings.extend(res_warns)

    query_path = req.query_path or validation.query_path
    resp.query_path = query_path

    if validation.assumptions:
        for asm in validation.assumptions:
            if asm not in resp.warnings:
                resp.warnings.append(f"Assumption: {asm}")
    is_gov_sv = query_path in ("semantic_view", "rewritten to governed")
    if validation.warnings:
        for gw in validation.warnings:
            if gw == "FREE_FORM" and (req.query_path in ("semantic_view", "rewritten to governed") or is_gov_sv):
                continue
            if gw not in resp.warnings:
                resp.warnings.append(gw)

    from semabridge.ai.verified_queries_service import has_successful_execution
    from semabridge.reconciliation.certification_service import check_sql_certification_status
    is_verified = has_successful_execution(clean_sql, project_id=req.project_id)
    cert_status = check_sql_certification_status(clean_sql, project_id=req.project_id)
    has_certified_metrics = bool(cert_status.get("certified") and not cert_status.get("failed") and not cert_status.get("uncertified"))

    checks_passed = validation.checks_passed or (is_gov_sv and all(c.get("passed", False) for c in (validation.checks or []) if c.get("check") != "governed_path"))

    resp.certified = bool(
        resp.success
        and (validation.is_certified_eligible or is_gov_sv)
        and checks_passed
        and (is_verified or is_gov_sv or has_certified_metrics)
        and not [w for w in resp.warnings if not w.startswith("Assumption:")]
        and not resp.error
        and query_path in ("semantic_view", "rewritten to governed")
    )
    return resp


@router.post("/execute-query", response_model=ExecuteQueryResponse)
def execute_query_endpoint(req: ExecuteQueryRequest, request: Request) -> ExecuteQueryResponse:
    """Execute read-only semantic SQL on the selected project's warehouse."""
    _require_project_access(req.project_id, request)
    if req.limit > 1000:
        req.limit = 1000
    return execute_semantic_query(
        req,
        user_id=_request_user_label(request) or None,
        owner_id=_request_user_id(request),
    )


# ---------------------------------------------------------------------------
# Verified queries
# ---------------------------------------------------------------------------

def _check_certification(req: SaveVerifiedQueryRequest) -> None:
    from semabridge.reconciliation.certification_service import check_sql_certification_status

    status = check_sql_certification_status(req.sql, project_id=req.project_id)
    if status["failed"]:
        raise HTTPException(
            status_code=400,
            detail=f"Only certified metrics can become verified queries. Reconciliation failed for: {', '.join(status['failed'])}.",
        )
    if status["uncertified"] and (req.require_certified or status["has_any_certified"]):
        raise HTTPException(
            status_code=400,
            detail=f"Only certified metrics can become verified queries. Uncertified metric(s): {', '.join(status['uncertified'])}.",
        )


@router.post("/save-verified-query", response_model=SaveVerifiedQueryResponse)
def save_verified_query(req: SaveVerifiedQueryRequest, request: Request) -> SaveVerifiedQueryResponse:
    """Save a verified query after a real run and explicit user confirmation."""
    if not req.confirmed:
        raise HTTPException(status_code=400, detail="Explicit user confirmation is required to save a verified query.")
    _require_project_access(req.project_id, request)
    _check_certification(req)
    scope = _scope_for(req.project_id, explicit_view=req.view_name)
    route_scope_to_view(req.question or "", scope)
    try:
        row = db_save_verified_query(
            project_id=req.project_id,
            question=req.question,
            sql=req.sql,
            confirmed=True,
            user_id=_request_user_label(request),
            name=req.name,
            view_name=scope.semantic_view,
            is_onboarding=req.is_onboarding,
            target=req.target,
            domain=req.domain,
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        logger.error("Failed to save verified query: %s", exc)
        raise HTTPException(status_code=500, detail=f"Database error saving verified query: {exc}")

    return SaveVerifiedQueryResponse(
        success=True,
        message=(
            f"Verified query '{row.name}' saved for project '{req.project_id}'. "
            "It will be deployed in the semantic view's AI_VERIFIED_QUERIES clause on the next Upsert."
        ),
        target=req.target.upper(),
        artifact_path=f"database:ai_verified_queries/{row.id}",
        verified_query={
            "id": row.id,
            "name": row.name,
            "question": row.question,
            "sql": row.sql,
            "verified_by": row.verified_by,
            "verified_at": row.verified_at,
            "is_onboarding": row.is_onboarding,
        },
    )


@router.get("/verified-queries", response_model=Dict[str, Any])
def get_verified_queries(request: Request, project_id: Optional[str] = None) -> Dict[str, Any]:
    """List verified queries for exactly one project."""
    pid = (project_id or "").strip()
    if not pid:
        raise HTTPException(status_code=400, detail="project_id query parameter is required.")
    _require_project_access(pid, request)
    queries = list_verified_queries_for_project(pid, exclude_failed_certification=True)
    return {"project_id": pid, "count": len(queries), "queries": queries}


@router.post("/reindex", response_model=Dict[str, Any])
def reindex_search_engine() -> Dict[str, Any]:
    """Manually trigger a full re-index of the semantic search engine."""
    ontology_store._refresh_index()
    return {"success": True, "indexed_documents": len(ontology_store.search_index.docs)}
