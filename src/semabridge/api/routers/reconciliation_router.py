"""REST API Router for Automated Mathematical Data Reconciliation."""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, List, Optional, Set, Union
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from semabridge.utils.reserved_prefixes import normalize_separator_ident, strip_reserved_column_prefix

from semabridge.reconciliation.certification_service import (
    get_latest_certifications,
    save_certification_record,
)
from semabridge.reconciliation.dax_executor import (
    DaxExecutionError,
    execute_dax,
    list_available_backends,
)
from semabridge.reconciliation.golden_verifier import (
    GoldenQueryVerifier,
    VerificationResult,
    VerificationTolerance,
)
from semabridge.reconciliation.time_window_service import TimeWindowReconcileRequest

logger = logging.getLogger("semabridge.api.reconciliation_router")

router = APIRouter(prefix="/api/reconciliation", tags=["reconciliation"])


class GenerateQueriesRequest(BaseModel):
    metric_name: str
    metric_sql_expression: str
    target_table_or_view: str
    dimensions: List[str] = Field(default_factory=list)
    filters: List[str] = Field(default_factory=list)
    target_kind: Optional[str] = Field(
        default=None,
        description="Optional target type override: 'table' or 'semantic_view'.",
    )
    project_id: Optional[str] = Field(
        default=None,
        description="Optional project ID to look up deployed semantic views.",  # hardcoding-ok: API schema doc
    )


def _resolve_tolerance(
    raw_tol: Optional[Union[VerificationTolerance, Dict[str, Any], float, int]],
    raw_pct: Optional[float] = None,
) -> VerificationTolerance:
    """Safely construct VerificationTolerance from objects, dicts, floats, or percentages."""
    if isinstance(raw_tol, VerificationTolerance):
        return raw_tol
    if isinstance(raw_tol, dict):
        abs_val = raw_tol.get("absolute_tolerance", raw_tol.get("tolerance_pct", 0.01))
        rel_val = raw_tol.get("relative_tolerance", 0.0001)
        mismatch_val = raw_tol.get("max_mismatch_percentage", 0.0)
        try:
            return VerificationTolerance(
                absolute_tolerance=max(0.0, float(abs_val if abs_val is not None else 0.01)),
                relative_tolerance=max(0.0, float(rel_val if rel_val is not None else 0.0001)),
                max_mismatch_percentage=max(0.0, min(100.0, float(mismatch_val if mismatch_val is not None else 0.0))),
            )
        except Exception:
            return VerificationTolerance()
    if isinstance(raw_tol, (int, float)):
        val = max(0.0, float(raw_tol))
        return VerificationTolerance(absolute_tolerance=val, relative_tolerance=val)
    if raw_pct is not None:
        val = max(0.0, float(raw_pct))
        return VerificationTolerance(absolute_tolerance=val, relative_tolerance=val)
    return VerificationTolerance()


class ReconcileDataRequest(BaseModel):
    metric_name: Optional[str] = ""
    dax_results: Optional[List[Any]] = None
    sql_results: Optional[List[Any]] = None
    dimension_keys: Optional[List[str]] = Field(default_factory=list)
    dax_query: Optional[str] = ""
    sql_query: Optional[str] = ""
    tolerance: Optional[Union[VerificationTolerance, Dict[str, Any], float, int]] = None
    tolerance_pct: Optional[float] = None
    project_id: Optional[str] = None
    domain: Optional[str] = None
    view_metric: Optional[str] = None
    target_table_or_view: Optional[str] = None
    target_platform: Optional[str] = None
    certified_by: Optional[str] = "semabridge_verifier"
    persist_certification: Optional[bool] = True


class RunDaxRequest(BaseModel):
    query: str
    backend: Optional[str] = None  # 'pbi_desktop' | 'rest_api' | 'xmla'
    port: Optional[int] = None
    dataset_id: Optional[str] = None
    workspace: Optional[str] = None
    workspace_id: Optional[str] = None
    # Optional: when set and the project is a Fabric project (and no backend is
    # given), the query runs on that project's own Fabric model.
    project_id: Optional[str] = None


def _fabric_project_dax_target(project_id: Optional[str], backend: Optional[str], dataset_id: Optional[str]):
    """The project's Fabric DAX target, or None to keep the existing backend selection.

    An explicit backend from the caller is respected unchanged. For a Fabric
    project with no backend, the DAX side is the project's own model; config
    problems become a 400 with the reason instead of a local-Desktop guess.
    """
    if backend:
        return None
    from semabridge.sources.base import SourceError
    from semabridge.sources.fabric.dax_target import resolve_fabric_dax_target

    try:
        return resolve_fabric_dax_target(project_id, dataset_id=dataset_id)
    except SourceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _run_fabric_project_dax(target, query: str) -> Dict[str, Any]:
    from semabridge.sources.base import SourceError, get_source_adapter

    try:
        adapter = get_source_adapter("fabric")
        return adapter.execute_dax(target, query)
    except SourceError as exc:
        raise HTTPException(status_code=400, detail=f"Fabric DAX on the project's model failed: {exc}") from exc


class CertifyMetricRequest(BaseModel):
    project_id: Optional[str] = None
    domain: Optional[str] = None
    metric_name: Optional[str] = ""
    view_metric: Optional[str] = None
    metric_sql_expression: Optional[str] = ""
    target_table_or_view: Optional[str] = "SEMANTIC_VIEW"
    target_kind: Optional[str] = "semantic_view"
    dimensions: Optional[List[str]] = Field(default_factory=list)
    pbi_dimension_columns: Optional[List[str]] = Field(default_factory=list)
    filters: Optional[List[str]] = Field(default_factory=list)
    dax_backend: Optional[str] = None
    dax_port: Optional[int] = None
    dax_dataset_id: Optional[str] = None
    dax_workspace: Optional[str] = None
    dax_workspace_id: Optional[str] = None
    dax_results: Optional[List[Any]] = None
    custom_sql_query: Optional[str] = None
    tolerance: Optional[Union[VerificationTolerance, Dict[str, Any], float, int]] = None
    tolerance_pct: Optional[float] = None
    certified_by: Optional[str] = "semabridge_verifier"
    register_verified_query: Optional[bool] = False
    verified_question: Optional[str] = None


class UpdateMetricSqlRequest(BaseModel):
    project_id: Optional[str] = None
    domain: Optional[str] = None
    metric_name: str
    sql_expression: str


def _resolve_target_kind(req: GenerateQueriesRequest) -> Optional[str]:
    """Resolve target kind explicitly or via deployment/ontology metadata (never name suffix heuristics)."""
    if req.target_kind and req.target_kind.strip():
        return req.target_kind.strip().lower()

    target_norm = req.target_table_or_view.strip().strip('"').upper()
    if not target_norm:
        return None

    def _matches_view_name(candidate: Optional[str]) -> bool:
        if not candidate:
            return False
        cand_norm = str(candidate).strip().strip('"').upper()
        if cand_norm == target_norm:
            return True
        return cand_norm.split(".")[-1] == target_norm.split(".")[-1] and "." not in req.target_table_or_view

    if req.project_id:
        try:
            from semabridge.repository.model_repository import ModelRepository

            repo = ModelRepository()
            dep_info = repo.get_project_deployment_info(req.project_id)
            if _matches_view_name(dep_info.get("semantic_view")) or _matches_view_name(dep_info.get("view_name")):
                return "semantic_view"
        except Exception as exc:
            logger.debug("Deployment info lookup skipped for project %s: %s", req.project_id, exc)

        try:
            from semabridge.ontology.store import ontology_store

            ont = ontology_store.load_ontology(req.project_id)
            if ont is not None:
                for dom in getattr(ont, "domains", []) or []:
                    if _matches_view_name(getattr(dom, "semantic_view_name", None)):
                        return "semantic_view"
                    for m in getattr(dom, "metrics", []) or []:
                        if _matches_view_name(getattr(m, "semantic_view_name", None)):
                            return "semantic_view"
        except Exception as exc:
            logger.debug("Ontology store lookup skipped for project %s: %s", req.project_id, exc)
    else:
        try:
            from semabridge.ontology.store import ontology_store

            fed = ontology_store.get_federated_ontology()
            for dom in getattr(fed, "domains", {}).values():
                if _matches_view_name(getattr(dom, "semantic_view_name", None)):
                    return "semantic_view"
                for m in getattr(dom, "metrics", []) or []:
                    if _matches_view_name(getattr(m, "semantic_view_name", None)):
                        return "semantic_view"
        except Exception as exc:
            logger.debug("Federated ontology view lookup skipped: %s", exc)

    return None


_QUALIFIED_IDENT_RE = re.compile(
    r'^(?:[A-Za-z_][A-Za-z0-9_$]*|"[^"]+")\.(?:[A-Za-z_][A-Za-z0-9_$%]*|"[^"]+")$'
)
_DIM_IDENT_RE = re.compile(
    r'^(?:(?:[A-Za-z0-9_\'$]+|"[^"]+")\.)?(?:[A-Za-z0-9_\]$%]+|"[^"]+")$'
)
_FORBIDDEN_SQL_STMT_RE = re.compile(
    r"\b(?:SELECT|INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|GRANT|MERGE)\b",
    re.IGNORECASE,
)


def _get_project_domains_for_validation(project_id: Optional[str]) -> List[Any]:
    """The project's domains (``ontology_store.domains_for``); ``[]`` when none -- never all domains."""
    pid = (project_id or "").strip()
    if not pid:
        return []
    try:
        from semabridge.ontology.store import ontology_store

        return list(ontology_store.domains_for(pid))
    except Exception as exc:
        logger.warning("Could not resolve domains of project %s: %s", pid, exc)
        return []


def _validate_generate_queries_request(req: GenerateQueriesRequest, resolved_kind: Optional[str]) -> None:
    """Validate formula and dimension inputs strictly before building reconciliation queries."""
    expr = (req.metric_sql_expression or "").strip()
    target = req.target_table_or_view.strip()
    if ";" in target or any(ch.isspace() for ch in target.replace('"', "")):
        raise HTTPException(
            status_code=400,
            detail="target_table_or_view must be a valid table or semantic view identifier without spaces.",
        )

    dims = [d.strip() for d in (req.dimensions or []) if d and d.strip()]
    project_domains = _get_project_domains_for_validation(req.project_id)

    # Build concept -> attribute & metric lookup from project domains when available
    concept_attrs: Dict[str, Set[str]] = {}
    project_metrics: Dict[str, Set[str]] = {}
    for dom in project_domains:
        for c in getattr(dom, "concepts", []) or []:
            c_keys = {
                normalize_separator_ident(c.name),
                normalize_separator_ident(getattr(c, "logical_name", None)),
            } - {""}
            col_names: Set[str] = set()
            for a in getattr(c, "attributes", []) or []:
                if getattr(a, "name", None):
                    col_names.add(a.name)
                if getattr(a, "logical_name", None):
                    col_names.add(a.logical_name)
            for ck in c_keys:
                concept_attrs.setdefault(ck, set()).update(col_names)
        for m in getattr(dom, "metrics", []) or []:
            m_c = normalize_separator_ident(getattr(m, "concept", None) or "")
            for cand in (m.name, getattr(m, "logical_name", None), m.label):
                if cand:
                    project_metrics.setdefault(m_c, set()).add(normalize_separator_ident(cand, pct_word=True))

    resolved_dims: List[str] = []
    for d in dims:
        clean_d = d.strip()
        # If d is a single word or label without dot, attempt to auto-resolve to TABLE.COLUMN from project ontology
        if "." not in clean_d and concept_attrs:
            d_norm = normalize_separator_ident(clean_d)
            matched_pairs = []
            for tbl, cols in concept_attrs.items():
                for col in cols:
                    if normalize_separator_ident(col) == d_norm:
                        matched_pairs.append((tbl, col))
            if len(matched_pairs) >= 1:
                clean_d = f"{matched_pairs[0][0]}.{matched_pairs[0][1]}"

        # Handle identifiers with spaces or brackets: e.g. Table.[Account Name] or Table."Account Name" or Table.Account Name
        if "." in clean_d:
            parts = clean_d.split(".", 1)
            tbl_part = parts[0].strip().strip("[]").strip('"')
            col_part = parts[1].strip().strip("[]").strip('"')
            # Quote if contains space or special characters
            if " " in col_part and not (col_part.startswith('"') and col_part.endswith('"')):
                col_part = f'"{col_part}"'
            if " " in tbl_part and not (tbl_part.startswith('"') and tbl_part.endswith('"')):
                tbl_part = f'"{tbl_part}"'
            clean_d = f"{tbl_part}.{col_part}"

        if resolved_kind == "semantic_view":
            if not _QUALIFIED_IDENT_RE.fullmatch(clean_d):
                raise HTTPException(
                    status_code=400,
                    detail=f"Dimension '{d}' must be a valid TABLE.COLUMN identifier (no free text).",
                )
        else:
            if not (_QUALIFIED_IDENT_RE.fullmatch(clean_d) or _DIM_IDENT_RE.fullmatch(clean_d)):
                raise HTTPException(
                    status_code=400,
                    detail=f"Dimension '{d}' must be a valid identifier (no free text).",
                )
        if "." in clean_d:
            d_tbl, d_col = [p.strip('"') for p in clean_d.split(".", 1)]
            if concept_attrs:
                attrs = concept_attrs.get(normalize_separator_ident(d_tbl))
                if attrs is None:
                    # Check case-insensitive match
                    for cand_tbl, cand_attrs in concept_attrs.items():
                        if cand_tbl.casefold() == d_tbl.casefold():
                            attrs = cand_attrs
                            break
                if attrs is None:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Dimension table '{d_tbl}' in '{clean_d}' does not exist in the selected project.",
                    )
                d_norm = normalize_separator_ident(d_col)
                norm_attrs = {normalize_separator_ident(a) for a in attrs}
                if d_norm not in norm_attrs and not strip_reserved_column_prefix(d_col, attrs):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Dimension column '{clean_d}' does not exist on table '{d_tbl}' in the selected project.",
                    )
        resolved_dims.append(clean_d)
    req.dimensions = resolved_dims

    if (resolved_kind or "").strip().lower() == "semantic_view":
        sv_metric = _effective_semantic_view_metric(expr, req.metric_name.strip())
        if "." not in sv_metric and project_metrics:
            m_norm = normalize_separator_ident(sv_metric, pct_word=True)
            for c_name, m_set in project_metrics.items():
                if m_norm in m_set:
                    sv_metric = f"{c_name}.{sv_metric}"
                    break
        if not _QUALIFIED_IDENT_RE.fullmatch(sv_metric):
            raise HTTPException(
                status_code=400,
                detail=(
                    "For a semantic view target, SQL Formula must be a TABLE.METRIC identifier "
                    "(e.g. ENTITY.METRIC_NAME), not free text or a raw expression."
                ),
            )
        m_tbl, m_col = [p.strip('"') for p in sv_metric.split(".", 1)]
        if project_metrics:
            tbl_metrics = project_metrics.get(normalize_separator_ident(m_tbl), set())
            all_metrics = {mk for s in project_metrics.values() for mk in s}
            m_norm = normalize_separator_ident(m_col, pct_word=True)
            if m_norm not in (tbl_metrics or all_metrics):
                raise HTTPException(
                    status_code=400,
                    detail=f"Metric '{sv_metric}' was not found in the selected project's semantic model.",
                )
        return

    # Physical table validation: require a single valid SQL expression (reject free text or multi-statements)
    if not expr:
        raise HTTPException(status_code=400, detail="SQL formula expression must not be blank for a physical table target.")
    if ";" in expr or "--" in expr or "/*" in expr or _FORBIDDEN_SQL_STMT_RE.search(expr):
        raise HTTPException(
            status_code=400,
            detail="Formula must be a single SQL expression (no semicolons, comments, or full SQL statements).",
        )

    # Check balanced quotes and parentheses, and reject multi-word English prose
    depth = 0
    in_sq = False
    in_dq = False
    unquoted_chars: List[str] = []
    i = 0
    while i < len(expr):
        ch = expr[i]
        if in_sq:
            if ch == "'" and i + 1 < len(expr) and expr[i + 1] == "'":
                i += 2
                continue
            if ch == "'":
                in_sq = False
        elif in_dq:
            if ch == '"' and i + 1 < len(expr) and expr[i + 1] == '"':
                i += 2
                continue
            if ch == '"':
                in_dq = False
        else:
            if ch == "'":
                in_sq = True
            elif ch == '"':
                in_dq = True
            else:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth < 0:
                        raise HTTPException(status_code=400, detail=f"Unbalanced ')' in SQL formula '{expr}'.")
                unquoted_chars.append(ch)
        i += 1
    if in_sq or in_dq or depth != 0:
        raise HTTPException(status_code=400, detail=f"Unbalanced quotes or parentheses in SQL formula '{expr}'.")

    unquoted_str = "".join(unquoted_chars)
    has_sql_syntax = bool(re.search(r"[().+\-*/=<>[\]]|\b(?:CASE|WHEN|THEN|ELSE|END|AND|OR|NOT|IS|IN)\b", unquoted_str, re.I))
    bare_words = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", unquoted_str)
    if not has_sql_syntax and len(bare_words) > 1:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid SQL formula expression '{expr}': free text is not allowed; provide a valid SQL expression.",
        )

    for d in (req.dimensions or []):
        if not _DIM_IDENT_RE.fullmatch(d) and not _QUALIFIED_IDENT_RE.fullmatch(d):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid dimension '{d}': expected COLUMN or TABLE.COLUMN identifier.",
            )
        if concept_attrs and "." in d:
            d_tbl, d_col = [p.strip('"') for p in d.split(".", 1)]
            attrs = concept_attrs.get(normalize_separator_ident(d_tbl))
            if attrs is not None:
                norm_attrs = {normalize_separator_ident(a) for a in attrs}
                if normalize_separator_ident(d_col) not in norm_attrs and not strip_reserved_column_prefix(d_col, attrs):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Dimension column '{d}' does not exist on table '{d_tbl}' in the selected project.",
                    )


def _effective_semantic_view_metric(metric_sql_expression: str, fallback_metric: str) -> str:
    """Metric token the SQL generator will put in METRICS (mirrors GoldenQueryVerifier.generate_sql_query)."""
    expr_clean = (metric_sql_expression or "").strip()
    if expr_clean and "." in expr_clean and "(" not in expr_clean and " " not in expr_clean.replace('"', ""):
        return expr_clean
    return (fallback_metric or "").strip()


def _validate_certify_request(req: "CertifyMetricRequest", sql_metric_token: str) -> None:
    """Apply the /generate-queries model validation to the inputs /certify is about to execute."""
    probe = GenerateQueriesRequest(
        metric_name=req.metric_name,
        metric_sql_expression=req.metric_sql_expression or req.metric_name,
        target_table_or_view=req.target_table_or_view,
        dimensions=list(req.dimensions or []),
        filters=list(req.filters or []),
        target_kind=req.target_kind,
        project_id=req.project_id,
    )
    resolved_kind = _resolve_target_kind(probe)
    if (resolved_kind or "").strip().lower() == "semantic_view":
        probe.metric_sql_expression = _effective_semantic_view_metric(probe.metric_sql_expression, sql_metric_token)
    _validate_generate_queries_request(probe, resolved_kind)
    req.dimensions = probe.dimensions


def resolve_pbi_measure_and_dimensions(
    project_id: Optional[str],
    metric_name: str,
    dimensions: Optional[List[str]] = None,
) -> Tuple[str, List[str], Optional[str]]:
    """Resolve target metric and dimensions to their corresponding Power BI DAX measure and dimension references.

    Returns: (dax_measure_name, pbi_dim_references, dax_expression)
    """
    raw_metric = (metric_name or "").strip()
    norm_metric = raw_metric.casefold()
    clean_target_metric = raw_metric.split(".")[-1].strip("[]").strip('"')
    clean_norm = clean_target_metric.casefold()

    dax_measure_name = clean_target_metric
    dax_expression: Optional[str] = None

    project_domains = _get_project_domains_for_validation(project_id) if project_id else []

    # 1. Search in project domain metrics
    for dom in project_domains:
        for m in getattr(dom, "metrics", []) or []:
            cand_names = [
                str(getattr(m, "name", "") or "").casefold(),
                str(getattr(m, "logical_name", "") or "").casefold(),
                str(getattr(m, "label", "") or "").casefold(),
            ]
            if clean_norm in cand_names or norm_metric in cand_names:
                dax_measure_name = getattr(m, "label", None) or getattr(m, "name", clean_target_metric)
                dax_expression = getattr(m, "dax_expression", None)
                break
        if dax_expression:
            break

    # 2. Build concept mapping for dimensions (detecting ambiguous collisions)
    concept_map: Dict[str, Any] = {}
    ambiguous_concepts: Dict[str, List[str]] = {}
    attr_map: Dict[str, Dict[str, str]] = {}
    ambiguous_attrs: Dict[str, Dict[str, List[str]]] = {}

    def _record_map(target_dict: Dict[str, str], amb_dict: Dict[str, List[str]], key: str, val: str) -> None:
        if key in target_dict and target_dict[key] != val:
            cands = amb_dict.setdefault(key, [target_dict[key]])
            if val not in cands:
                cands.append(val)
        else:
            target_dict[key] = val

    for dom in project_domains:
        for c in getattr(dom, "concepts", []) or []:
            c_source_name = c.name
            c_target_name = getattr(c, "logical_name", None) or c.name
            _record_map(concept_map, ambiguous_concepts, c_target_name.casefold(), c_source_name)
            _record_map(concept_map, ambiguous_concepts, c_source_name.casefold(), c_source_name)

            c_key = c_source_name.casefold()
            col_dict = attr_map.setdefault(c_key, {})
            col_amb = ambiguous_attrs.setdefault(c_key, {})
            for a in getattr(c, "attributes", []) or []:
                a_source_name = a.name
                a_target_name = getattr(a, "logical_name", None) or a.name
                _record_map(col_dict, col_amb, a_target_name.casefold(), a_source_name)
                _record_map(col_dict, col_amb, a_source_name.casefold(), a_source_name)

    def _resolve_concept_and_attr(tbl_part: str, col_part: str, raw_dim: str) -> Tuple[str, str]:
        t_cf = tbl_part.casefold()
        if t_cf in ambiguous_concepts:
            raise ValueError(
                f"Ambiguous concept '{tbl_part}' in dimension '{raw_dim}' matches multiple concepts: {ambiguous_concepts[t_cf]}."
            )
        if t_cf not in concept_map:
            raise ValueError(f"Unknown concept '{tbl_part}' in dimension '{raw_dim}'.")
        src_tbl = concept_map[t_cf]
        c_cf = src_tbl.casefold()
        cols_for_tbl = attr_map.get(c_cf, {})
        col_amb_for_tbl = ambiguous_attrs.get(c_cf, {})
        a_cf = col_part.casefold()
        if a_cf in col_amb_for_tbl:
            raise ValueError(
                f"Ambiguous attribute '{col_part}' on concept '{src_tbl}' in dimension '{raw_dim}' "
                f"matches multiple attributes: {col_amb_for_tbl[a_cf]}."
            )
        if a_cf not in cols_for_tbl:
            raise ValueError(f"Unknown attribute '{col_part}' on concept '{src_tbl}' in dimension '{raw_dim}'.")
        return src_tbl, cols_for_tbl[a_cf]

    pbi_dims: List[str] = []
    for d in (dimensions or []):
        d_clean = str(d or "").strip()
        if not d_clean:
            continue
        if d_clean.startswith("'") and "[" in d_clean and d_clean.endswith("]"):
            tbl_part, col_part = d_clean[:-1].split("[", 1)
            tbl_part = tbl_part.strip().strip("'")
            col_part = col_part.strip()
            if project_domains:
                src_tbl, src_col = _resolve_concept_and_attr(tbl_part, col_part, d_clean)
                pbi_dims.append(f"'{src_tbl}'[{src_col}]")
            else:
                pbi_dims.append(d_clean)
            continue
        if "." in d_clean:
            tbl_part, col_part = [p.strip().strip("'").strip('"').strip("[]") for p in d_clean.split(".", 1)]
            if project_domains:
                src_tbl, src_col = _resolve_concept_and_attr(tbl_part, col_part, d_clean)
            else:
                src_tbl = concept_map.get(tbl_part.casefold(), tbl_part)
                cols_for_tbl = attr_map.get(src_tbl.casefold(), {})
                src_col = cols_for_tbl.get(col_part.casefold(), col_part)
            pbi_dims.append(f"'{src_tbl}'[{src_col}]")
        else:
            if project_domains:
                raise ValueError(f"Dimension '{d_clean}' must be concept-qualified as 'CONCEPT.ATTRIBUTE'.")
            col_part = d_clean.strip("[]")
            pbi_dims.append(f"[{col_part}]")

    return dax_measure_name, pbi_dims, dax_expression


def validate_metric_dimension_pairing(
    project_id: Optional[str],
    metric_name: str,
    dimensions: Optional[List[str]] = None,
) -> None:
    """Verify every requested dimension belongs to a concept reachable from the metric's concept.

    Follows active MANY_TO_ONE and ONE_TO_ONE relationships from the metric's owning concept
    so fact-to-fact cross-calendar mispairings are refused before building or running queries.
    Raises ValueError with a descriptive reason on invalid pairing.
    """
    if not project_id or not metric_name or not dimensions:
        return
    project_domains = _get_project_domains_for_validation(project_id)
    if not project_domains:
        return

    raw_metric = (metric_name or "").strip()
    clean_metric = raw_metric.split(".")[-1].strip("[]").strip('"').casefold()
    raw_fold = raw_metric.casefold()

    metric_concepts: List[str] = []
    concept_map: Dict[str, str] = {}
    adj: Dict[str, Set[str]] = {}
    has_relationships = False
    metrics_by_key: Dict[str, Any] = {}
    matched_metric_obj: Any = None

    for dom in project_domains:
        for c in getattr(dom, "concepts", []) or []:
            c_src = str(getattr(c, "name", "") or "").strip()
            c_tgt = str(getattr(c, "logical_name", None) or c_src).strip()
            if c_src:
                concept_map[c_src.casefold()] = c_src
            if c_tgt:
                concept_map[c_tgt.casefold()] = c_src
        for m in getattr(dom, "metrics", []) or []:
            cands = [
                str(getattr(m, "name", "") or "").casefold(),
                str(getattr(m, "logical_name", "") or "").casefold(),
                str(getattr(m, "label", "") or "").casefold(),
            ]
            for ck in cands:
                if ck:
                    metrics_by_key.setdefault(ck, m)
            if matched_metric_obj is None and (clean_metric in cands or raw_fold in cands):
                matched_metric_obj = m
                mc = str(getattr(m, "concept", None) or "").strip()
                if mc:
                    metric_concepts.append(concept_map.get(mc.casefold(), mc))

    # Infer owning concepts from SQL/DAX if m.concept is missing
    if matched_metric_obj is not None and not metric_concepts:
        dax_t = str(getattr(matched_metric_obj, "dax_expression", None) or "")
        sql_t = str(getattr(matched_metric_obj, "sql_expression", None) or "")
        for tbl_ref in re.findall(r"'([^']+)'\s*\[", dax_t):
            c_res = concept_map.get(tbl_ref.strip().casefold())
            if c_res and c_res not in metric_concepts:
                metric_concepts.append(c_res)
        for tbl_ref in re.findall(r'\b([A-Za-z_][A-Za-z0-9_]*)\s*\.', sql_t):
            c_res = concept_map.get(tbl_ref.strip().casefold())
            if c_res and c_res not in metric_concepts:
                metric_concepts.append(c_res)

    # Collect USERELATIONSHIP pairs activated by this metric (or transitively referenced measures)
    activated_pairs: Set[Tuple[str, str]] = set()
    if matched_metric_obj is not None:
        visited_m: Set[str] = {clean_metric, raw_fold}
        stack_m = [matched_metric_obj]
        while stack_m:
            cur_m = stack_m.pop()
            cur_dax = str(getattr(cur_m, "dax_expression", None) or "")
            for m_ur in re.finditer(
                r"\bUSERELATIONSHIP\s*\(\s*'([^']+)'\s*\[[^\]]+\]\s*,\s*'([^']+)'\s*\[[^\]]+\]\s*\)",
                cur_dax,
                re.I,
            ):
                t1 = concept_map.get(m_ur.group(1).strip().casefold(), m_ur.group(1).strip()).casefold()
                t2 = concept_map.get(m_ur.group(2).strip().casefold(), m_ur.group(2).strip()).casefold()
                activated_pairs.add((t1, t2))
                activated_pairs.add((t2, t1))
            for ref in re.findall(r"(?<!')\[([^\]]+)\]", cur_dax):
                rk = ref.strip().casefold()
                if rk and rk not in visited_m and rk in metrics_by_key:
                    visited_m.add(rk)
                    stack_m.append(metrics_by_key[rk])

    for dom in project_domains:
        for rel in getattr(dom, "relationships", []) or []:
            ft = str(getattr(rel, "from_concept", None) or getattr(rel, "from_table", None) or "").strip()
            tt = str(getattr(rel, "to_concept", None) or getattr(rel, "to_table", None) or "").strip()
            if not ft or not tt:
                continue
            ft_src = concept_map.get(ft.casefold(), ft).casefold()
            tt_src = concept_map.get(tt.casefold(), tt).casefold()
            is_active = getattr(rel, "is_active", True) is not False
            if not is_active and (ft_src, tt_src) not in activated_pairs:
                continue
            has_relationships = True
            card = str(getattr(rel, "cardinality", "") or "").upper()
            if "ONE_TO_MANY" in card:
                adj.setdefault(tt_src, set()).add(ft_src)
            elif "ONE_TO_ONE" in card or "MANY_TO_MANY" in card:
                adj.setdefault(ft_src, set()).add(tt_src)
                adj.setdefault(tt_src, set()).add(ft_src)
            else:
                adj.setdefault(ft_src, set()).add(tt_src)

    if not metric_concepts or not has_relationships:
        return

    reachable: Set[str] = {mc.casefold() for mc in metric_concepts}
    queue = list(reachable)
    while queue:
        curr = queue.pop(0)
        for nxt in adj.get(curr, ()):
            if nxt not in reachable:
                reachable.add(nxt)
                queue.append(nxt)

    metric_concept = ", ".join(metric_concepts)

    for d in dimensions:
        d_clean = str(d or "").strip()
        if not d_clean:
            continue
        if d_clean.startswith("'") and "[" in d_clean:
            tbl_part = d_clean.split("[", 1)[0].strip().strip("'")
        elif "." in d_clean:
            tbl_part = d_clean.split(".", 1)[0].strip().strip("'").strip('"').strip("[]")
        else:
            continue
        dim_concept = concept_map.get(tbl_part.casefold(), tbl_part)
        if dim_concept.casefold() not in reachable:
            raise ValueError(
                f"Metric '{metric_name}' (concept '{metric_concept}') does not join to "
                f"dimension '{d_clean}' (concept '{dim_concept}')."
            )


@router.post("/generate-queries", response_model=Dict[str, str])
def generate_reconciliation_queries(req: GenerateQueriesRequest) -> Dict[str, str]:
    """Generate side-by-side DAX and SQL queries for golden metric reconciliation."""
    if not req.metric_name.strip() or not req.target_table_or_view.strip():
        raise HTTPException(status_code=400, detail="metric_name and target_table_or_view must not be blank.")
    verifier = GoldenQueryVerifier()
    resolved_kind = _resolve_target_kind(req)
    _validate_generate_queries_request(req, resolved_kind)
    try:
        dax_measure_name, pbi_dims, _ = resolve_pbi_measure_and_dimensions(
            req.project_id,
            req.metric_name,
            req.dimensions,
        )
        validate_metric_dimension_pairing(
            req.project_id,
            req.metric_name,
            req.dimensions,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    dax_query = verifier.generate_dax_query(
        metric_name=req.metric_name,
        dimensions=pbi_dims,
        filters=req.filters,
        measure_name=dax_measure_name,
    )
    sql_query = verifier.generate_sql_query(
        metric_name=req.metric_name,
        metric_sql_expression=req.metric_sql_expression,
        target_table_or_view=req.target_table_or_view,
        dimensions=req.dimensions,
        filters=req.filters,
        target_kind=resolved_kind,
    )
    return {
        "dax_query": dax_query,
        "sql_query": sql_query,
        "target_kind": resolved_kind or "table",
    }


@router.post("/verify", response_model=VerificationResult)
def verify_metric_results(req: ReconcileDataRequest) -> VerificationResult:
    """Compare DAX vs SQL result sets, compute parity metrics, and persist project certifications."""
    from semabridge.reconciliation.mock_parity import is_mock_parity_enabled
    mock_active = is_mock_parity_enabled()

    metric_name = (req.metric_name or req.view_metric or "UNKNOWN_METRIC").strip()
    dim_keys = [str(d).strip() for d in (req.dimension_keys or []) if str(d).strip()]
    tol = _resolve_tolerance(req.tolerance, req.tolerance_pct)

    raw_dax = req.dax_results or []
    clean_dax: List[Dict[str, Any]] = []
    for r in raw_dax:
        if isinstance(r, dict):
            clean_dax.append(r)
        elif r is not None:
            clean_dax.append({metric_name: r})

    sql_rows = req.sql_results
    if not sql_rows and clean_dax and req.project_id:
        from semabridge.reconciliation.golden_dataset_service import execute_warehouse_target_for_golden_dataset
        target_v = req.target_table_or_view or req.view_metric or "SEMANTIC_VIEW"
        wh_rows, executed_sql, _ = execute_warehouse_target_for_golden_dataset(
            project_id=req.project_id,
            target_platform=req.target_platform or "SNOWFLAKE",
            target_view=target_v,
            metric_name=metric_name,
            dimensions=dim_keys,
        )
        sql_rows = wh_rows
        if not req.sql_query:
            req.sql_query = executed_sql

    clean_sql: List[Dict[str, Any]] = []
    for r in (sql_rows or []):
        if isinstance(r, dict):
            clean_sql.append(r)
        elif r is not None:
            clean_sql.append({metric_name: r})

    if not clean_dax:
        return VerificationResult(
            metric_name=metric_name,
            dimension_keys=dim_keys,
            total_rows_compared=0,
            total_rows=len(clean_sql),
            matched_rows=0,
            mismatched_rows=0,
            max_absolute_delta=0.0,
            max_percentage_delta=0.0,
            status="PBI_VALUES_NEEDED",
            dax_query_executed=req.dax_query or "",
            sql_query_executed=req.sql_query or "",
            certification_badge="Power BI values needed",
            sample_mismatches=[],
            comparison_rows=[],
            message="Power BI values needed: upload a Power BI CSV or connect Power BI Desktop / Fabric to compare slices.",
        )

    verifier = GoldenQueryVerifier(default_tolerance=tol)
    result = verifier.reconcile_data(
        metric_name=metric_name,
        dax_rows=clean_dax,
        sql_rows=clean_sql,
        dimension_keys=dim_keys,
        dax_query=req.dax_query or "",
        sql_query=req.sql_query or "",
        custom_tolerance=tol,
    )

    if mock_active:
        result = result.model_copy(update={"status": "SIMULATED", "certification_badge": "SIMULATED"})
    elif req.persist_certification and (req.project_id or req.domain or req.view_metric) and result.status == "CERTIFIED":
        save_certification_record(
            metric_name=metric_name,
            status=result.status,
            certification_badge=result.certification_badge,
            project_id=req.project_id,
            domain=req.domain,
            view_metric=req.view_metric,
            dimensions=dim_keys,
            dax_query=req.dax_query or "",
            sql_query=req.sql_query or "",
            dax_row_count=len(clean_dax),
            sql_row_count=len(clean_sql),
            matched_rows=result.matched_rows,
            mismatched_rows=result.mismatched_rows,
            max_absolute_delta=result.max_absolute_delta,
            max_percentage_delta=result.max_percentage_delta,
            absolute_tolerance=tol.absolute_tolerance,
            relative_tolerance=tol.relative_tolerance,
            max_mismatch_percentage=tol.max_mismatch_percentage,
            certified_by=req.certified_by or "semabridge_verifier",
        )
        if req.project_id and req.sql_query:
            try:
                from semabridge.ai.verified_queries_service import record_query_execution, save_verified_query
                record_query_execution(
                    project_id=req.project_id,
                    sql=req.sql_query,
                    success=True,
                    execution_type="reconciliation",
                    view_name=req.view_metric or "SEMANTIC_VIEW",
                    target=req.target_platform or "SNOWFLAKE",
                )
                save_verified_query(
                    project_id=req.project_id,
                    question=f"Verified {metric_name}",
                    sql=req.sql_query,
                    confirmed=True,
                    view_name=req.view_metric,
                    target=req.target_platform or "SNOWFLAKE",
                )
            except Exception as vq_err:
                logger.debug("Failed registering verified query from reconciliation: %s", vq_err)
    return result


@router.get("/dax-backends", response_model=Dict[str, Any])
def get_dax_backends() -> Dict[str, Any]:
    """Inspect availability of local Power BI Desktop, REST API, and XMLA DAX backends."""
    return list_available_backends()


@router.post("/run-dax", response_model=Dict[str, Any])
def execute_dax_endpoint(req: RunDaxRequest) -> Dict[str, Any]:
    """Execute a DAX query via pbi_desktop, rest_api, or xmla and return normalized rows."""
    fabric_target = _fabric_project_dax_target(req.project_id, req.backend, req.dataset_id)
    if fabric_target is not None:
        t0 = time.perf_counter()
        res = _run_fabric_project_dax(fabric_target, req.query)
        return {
            "success": True,
            "backend": res["backend"],
            "columns": res["columns"],
            "rows": res["rows"],
            "row_count": len(res["rows"]),
            "execution_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "metadata": res["metadata"],  # hardcoding-ok: response key
        }
    try:
        res = execute_dax(
            req.query,
            backend=req.backend,
            port=req.port,
            dataset_id=req.dataset_id,
            workspace=req.workspace,
            workspace_id=req.workspace_id,
        )
        return {
            "success": res.success,
            "backend": res.backend,
            "columns": res.columns,
            "rows": res.rows,
            "row_count": len(res.rows),
            "execution_ms": res.execution_ms,
            "metadata": res.metadata,  # hardcoding-ok: response key
        }
    except DaxExecutionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/certifications", response_model=Dict[str, Any])
def list_metric_certifications(
    project_id: Optional[str] = None,
    domain: Optional[str] = None,
) -> Dict[str, Any]:
    """List latest reconciliation certification records scoped optionally by project or domain."""
    records = get_latest_certifications(project_id=project_id, domain=domain)
    return {
        "project_id": project_id,
        "domain": domain,
        "count": len(records),
        "certifications": records,
    }


@router.post("/certify", response_model=Dict[str, Any])
def certify_metric_end_to_end(req: CertifyMetricRequest, request: Request) -> Dict[str, Any]:
    """Execute SQL (Snowflake SEMANTIC_VIEW) + DAX (automated or supplied), verify parity, and persist certification."""
    from semabridge.ai.verified_queries_service import save_verified_query_record
    from semabridge.api.routers.ai_router import ExecuteQueryRequest, execute_semantic_query
    from semabridge.api.services.project_ownership_service import assert_project_access, require_request_user_id

    uid = require_request_user_id(request)
    if req.project_id:
        assert_project_access(req.project_id, uid, log_prefix="ReconcileAuth")

    metric_name = (req.metric_name or req.view_metric or "").strip()
    target_table_or_view = (req.target_table_or_view or "SEMANTIC_VIEW").strip()
    if not metric_name or not target_table_or_view:
        raise HTTPException(status_code=400, detail="metric_name and target_table_or_view are required.")

    view_metric = (req.view_metric or metric_name).strip()
    tol = _resolve_tolerance(req.tolerance, req.tolerance_pct)
    verifier = GoldenQueryVerifier(default_tolerance=tol)
    sql_metric_token = view_metric if (req.target_kind or "").lower() == "semantic_view" else req.metric_name

    # Same model validation as /generate-queries before anything executes live: the metric that will
    # actually be queried (and every dimension) must exist in the selected project's semantic model.
    _validate_certify_request(req, sql_metric_token)

    from semabridge.ai.metric_execution.service import check_project_metric_comparable
    is_comp_metric, comp_metric_reason = check_project_metric_comparable(req.project_id, req.metric_name)
    if not is_comp_metric:
        return {
            "verification": VerificationResult(
                metric_name=req.metric_name,
                dimension_keys=list(req.dimensions or []),
                total_rows_compared=0,
                total_rows=0,
                matched_rows=0,
                mismatched_rows=0,
                not_comparable_rows=0,
                status="ERROR",
                dax_query_executed="",
                sql_query_executed="",
                certification_badge="NOT COMPARABLE",
                message=comp_metric_reason,
            ).model_dump(),
            "certification": None,
            "dax_backend": None,
            "verified_query_registered": False,
            "verified_query": None,
            "can_certify": False,
            "is_upload": False,
            "verdict": "NOT_COMPARABLE",
            "status": "NOT_COMPARABLE",
            "reason": comp_metric_reason,
            "message": comp_metric_reason,
        }

    from semabridge.ai.project_connection import _project_meta
    meta = _project_meta(req.project_id) if req.project_id else {}
    target_dict = meta.get("target") or (meta.get("targets")[0] if isinstance(meta.get("targets"), list) and meta.get("targets") else {})
    is_dbx = (
        str(meta.get("target_platform") or "").lower() == "databricks"
        or str(getattr(target_dict, "get", lambda *a: "")("platform") or getattr(target_dict, "get", lambda *a: "")("type") or "").lower() == "databricks"
    )
    target_engine = "DATABRICKS" if is_dbx else "SNOWFLAKE"

    # If target_table_or_view was generic "SEMANTIC_VIEW", resolve actual view name if available
    if target_table_or_view.upper() == "SEMANTIC_VIEW":
        resolved_sv = meta.get("semantic_view_name") or (target_dict.get("semantic_view") if isinstance(target_dict, dict) else None)
        if resolved_sv:
            target_table_or_view = str(resolved_sv).strip()

    # Qualify view with database and schema if unqualified and target specifies them
    if isinstance(target_dict, dict) and "." not in target_table_or_view and target_table_or_view.upper() != "SEMANTIC_VIEW":
        tgt_db = target_dict.get("database")
        tgt_schema = target_dict.get("schema") or target_dict.get("schema_name")
        if tgt_db and tgt_schema:
            target_table_or_view = f"{tgt_db}.{tgt_schema}.{target_table_or_view}"

    if req.custom_sql_query and req.custom_sql_query.strip():
        sql_query = req.custom_sql_query.strip()
    else:
        sql_query = verifier.generate_sql_query(
            metric_name=sql_metric_token,
            metric_sql_expression=req.metric_sql_expression or req.metric_name,
            target_table_or_view=target_table_or_view,
            dimensions=req.dimensions,
            filters=req.filters,
            target_kind=req.target_kind,
        )
    dax_measure_name, pbi_dims, _ = resolve_pbi_measure_and_dimensions(
        req.project_id,
        req.metric_name,
        req.pbi_dimension_columns or req.dimensions,
    )

    # If live DAX is needed (no uploaded rows, no explicit PBI dimension overrides), verify every
    # requested dimension resolves to an original Power BI 'Table'[Column] in the source model.
    has_manual_dax = req.dax_results is not None and len(req.dax_results) > 0
    if not has_manual_dax and not req.pbi_dimension_columns and req.dimensions and req.project_id:
        project_domains = _get_project_domains_for_validation(req.project_id)
        if project_domains:
            known_concepts: Dict[str, str] = {}
            known_attrs: Dict[str, set] = {}
            for dom in project_domains:
                for c in getattr(dom, "concepts", []) or []:
                    c_src = str(getattr(c, "name", "") or "").strip()
                    c_tgt = str(getattr(c, "logical_name", None) or c_src).strip()
                    if not c_src:
                        continue
                    known_concepts[c_src.casefold()] = c_src
                    known_concepts[c_tgt.casefold()] = c_src
                    attr_set = known_attrs.setdefault(c_src.casefold(), set())
                    for a in getattr(c, "attributes", []) or []:
                        a_src = str(getattr(a, "name", "") or "").strip()
                        a_tgt = str(getattr(a, "logical_name", None) or a_src).strip()
                        if a_src:
                            attr_set.add(a_src.casefold())
                        if a_tgt:
                            attr_set.add(a_tgt.casefold())
            for raw_d in req.dimensions:
                d_str = str(raw_d or "").strip()
                if not d_str or (d_str.startswith("'") and "[" in d_str):
                    continue
                missing_pbi = False
                if "." in d_str:
                    t_p, c_p = [p.strip().strip("'\"").strip("[]") for p in d_str.split(".", 1)]
                    src_t = known_concepts.get(t_p.casefold())
                    if not src_t or c_p.casefold() not in known_attrs.get(src_t.casefold(), set()):
                        missing_pbi = True
                else:
                    missing_pbi = True
                if missing_pbi:
                    msg = f"Dimension '{d_str}' has no original Power BI name in the source model and cannot be compared against the source."
                    return {
                        "verification": VerificationResult(
                            metric_name=req.metric_name,
                            dimension_keys=[d_str],
                            total_rows_compared=0,
                            total_rows=0,
                            matched_rows=0,
                            mismatched_rows=0,
                            not_comparable_rows=0,
                            status="ERROR",
                            dax_query_executed="",
                            sql_query_executed=sql_query,
                            certification_badge="NOT COMPARABLE",
                            message=msg,
                        ).model_dump(),
                        "certification": None,
                        "dax_backend": None,
                        "verified_query_registered": False,
                        "verified_query": None,
                        "can_certify": False,
                        "is_upload": False,
                        "verdict": "NOT_COMPARABLE",
                        "status": "NOT_COMPARABLE",
                        "reason": msg,
                        "message": msg,
                    }

    dax_query = verifier.generate_dax_query(
        metric_name=req.metric_name,
        dimensions=pbi_dims,
        filters=req.filters,
        measure_name=dax_measure_name,
    )

    sql_rows: List[Dict[str, Any]] = []
    dax_rows: List[Dict[str, Any]] = []
    dax_backend_used = "manual_rows"

    from semabridge.reconciliation.mock_parity import (
        is_mock_parity_enabled,
        generate_mock_comparative_data,
    )
    mock_active = is_mock_parity_enabled()

    if mock_active:
        # High-fidelity mock comparative check: generates good match values
        mock_sql, mock_dax = generate_mock_comparative_data(
            metric_name=req.metric_name,
            dimensions=pbi_dims,
            target_table_or_view=target_table_or_view,
            project_id=req.project_id,
        )
        sql_rows = mock_sql
        dax_rows = req.dax_results if req.dax_results is not None else mock_dax
        dax_backend_used = "mock_fabric_analysis"
    else:
        # Real connection execution path
        # 1. Execute SQL query live (non-simulated)
        uid = getattr(request.state, "user_id", None)
        exec_resp = execute_semantic_query(
            ExecuteQueryRequest(
                sql=sql_query,
                target=target_engine,
                project_id=req.project_id,
                limit=100000,
                allow_simulated=False,
            ),
            owner_id=str(uid) if uid else None,
        )
        if not exec_resp.success or exec_resp.is_simulated:
            raise HTTPException(
                status_code=400,
                detail=f"Live {target_engine} execution failed: {exec_resp.error or exec_resp.message or 'unknown error'}",
            )

        raw_sf_rows = [dict(zip(exec_resp.columns, r)) for r in exec_resp.rows]
        sql_capped = len(raw_sf_rows) >= 100000
        vm_col = view_metric.split(".")[-1].upper()
        norm_pbi_dims = [
            (p.split("[")[-1].rstrip("]").strip() if "[" in p else p.split(".")[-1].strip())
            for p in pbi_dims
        ]
        for row in raw_sf_rows:
            up = {str(k).upper(): v for k, v in row.items()}
            mapped: Dict[str, Any] = {req.metric_name: up.get(vm_col)}
            for vd, pc in zip(req.dimensions, norm_pbi_dims):
                mapped[pc] = up.get(vd.split(".")[-1].upper())
            sql_rows.append(mapped)

        # 2. Obtain DAX rows via supplied export or automated run_dax backend
        has_manual_dax = req.dax_results is not None and len(req.dax_results) > 0
        fabric_target = (
            _fabric_project_dax_target(req.project_id, req.dax_backend, req.dax_dataset_id)
            if not has_manual_dax
            else None
        )
        if has_manual_dax:
            dax_rows = req.dax_results
            dax_backend_used = "manual_rows"
        elif fabric_target is not None:
            fabric_res = _run_fabric_project_dax(fabric_target, dax_query)
            dax_rows = fabric_res["rows"]
            dax_backend_used = fabric_res["backend"]
        else:
            try:
                dax_exec = execute_dax(
                    dax_query,
                    backend=req.dax_backend,
                    port=req.dax_port,
                    dataset_id=req.dax_dataset_id,
                    workspace=req.dax_workspace,
                    workspace_id=req.dax_workspace_id,
                )
                if dax_exec and dax_exec.success and dax_exec.rows:
                    dax_rows = dax_exec.rows
                    dax_backend_used = dax_exec.backend
            except Exception as exc:
                logger.info("Automated DAX backend not available: %s", exc)
                dax_rows = []

        if not dax_rows:
            needed_result = VerificationResult(
                metric_name=req.metric_name,
                dimension_keys=pbi_dims,
                total_rows_compared=0,
                total_rows=len(sql_rows),
                matched_rows=0,
                mismatched_rows=0,
                max_absolute_delta=0.0,
                max_percentage_delta=0.0,
                status="PBI_VALUES_NEEDED",
                dax_query_executed=dax_query,
                sql_query_executed=sql_query,
                certification_badge="Power BI values needed",
                sample_mismatches=[],
                comparison_rows=[],
                message="Power BI values needed: upload a Power BI CSV or connect Power BI Desktop / Fabric to compare slices.",
            )
            return {
                "verification": needed_result.model_dump(),
                "certification": None,
                "dax_backend": None,
                "verified_query_registered": False,
                "verified_query": None,
                "status": "PBI_VALUES_NEEDED",
                "message": "Power BI values needed: upload a Power BI CSV or connect Power BI Desktop / Fabric to compare slices.",
            }

    # 3. Verify mathematical parity and persist certification record
    result = verifier.reconcile_data(
        metric_name=req.metric_name,
        dax_rows=dax_rows,
        sql_rows=sql_rows,
        dimension_keys=norm_pbi_dims if not mock_active else pbi_dims,
        dax_query=dax_query,
        sql_query=sql_query,
        custom_tolerance=req.tolerance,
    )
    tol = req.tolerance or verifier.tolerance
    cert_status = "SIMULATED" if mock_active else result.status
    cert_badge = "SIMULATED" if mock_active else result.certification_badge
    is_upload = (not mock_active) and (dax_backend_used == "manual_rows")
    cert_record = None
    if mock_active:
        result = result.model_copy(update={"status": "SIMULATED", "certification_badge": "SIMULATED"})
    elif result.status == "CERTIFIED" and not is_upload:
        cert_record = save_certification_record(
            metric_name=req.metric_name,
            status=cert_status,
            certification_badge=cert_badge,
            project_id=req.project_id,
            domain=req.domain,
            view_metric=view_metric,
            dimensions=pbi_dims,
            dax_query=dax_query,
            sql_query=sql_query,
            dax_row_count=len(dax_rows),
            sql_row_count=len(sql_rows),
            matched_rows=result.matched_rows,
            mismatched_rows=result.mismatched_rows,
            max_absolute_delta=result.max_absolute_delta,
            max_percentage_delta=result.max_percentage_delta,
            absolute_tolerance=tol.absolute_tolerance,
            relative_tolerance=tol.relative_tolerance,
            max_mismatch_percentage=tol.max_mismatch_percentage,
            certified_by=req.certified_by,
        )

    verified_entry = None
    if req.register_verified_query and (not mock_active) and (not is_upload) and result.status == "CERTIFIED":
        question_text = (req.verified_question or "").strip() or (
            f"What is {req.metric_name}" + (f" by {', '.join(pbi_dims)}" if pbi_dims else "") + "?"
        )
        verified_entry = save_verified_query_record(
            question=question_text,
            sql=sql_query,
            target=target_engine,
            project_id=req.project_id,
            domain=req.domain,
        )

    return {
        "verification": result.model_dump(),
        "certification": cert_record,
        "dax_backend": dax_backend_used,
        "verified_query_registered": verified_entry is not None,
        "verified_query": verified_entry,
        "can_certify": bool((not mock_active) and (not is_upload) and result.status == "CERTIFIED"),
        "is_upload": is_upload,
    }


def _approvals_path():
    from pathlib import Path

    p = Path.home() / ".semabridge" / "evidence_approvals.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load_approvals() -> Dict[str, Dict[str, Any]]:
    import json

    p = _approvals_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_approvals(data: Dict[str, Dict[str, Any]]) -> None:
    import json

    _approvals_path().write_text(json.dumps(data, indent=2), encoding="utf-8")


class ApproveCertificationRequest(BaseModel):
    approved_by: Optional[str] = None
    notes: str = ""


@router.post("/approve/{cert_id}", response_model=Dict[str, Any])
def approve_certification(cert_id: str, req: ApproveCertificationRequest, request: Request) -> Dict[str, Any]:
    """Record approver sign-off and generate an audit trail ID for a certification record."""
    from datetime import datetime, timezone
    from semabridge.reconciliation.evidence_pack import generate_audit_trail_id

    approver = (req.approved_by or "").strip() or str(getattr(request.state, "username", None) or getattr(request.state, "user_id", None) or "admin")
    entry = {
        "cert_id": cert_id,
        "audit_trail_id": generate_audit_trail_id(),
        "approved_by": approver,
        "approved_at": datetime.now(timezone.utc).isoformat(),
        "notes": req.notes.strip(),
    }
    approvals = _load_approvals()
    approvals[str(cert_id)] = entry
    _save_approvals(approvals)
    return {"success": True, **entry}


@router.get("/evidence-pack")
def export_evidence_pack(
    format: str = "pdf",
    project_id: Optional[str] = None,
    domain: Optional[str] = None,
    approver: Optional[str] = None,
    request: Request = None,
) -> Response:
    """Export certification evidence pack as PDF or Excel (.xlsx) with audit trail ID."""
    if request is not None and project_id:
        from semabridge.api.services.project_ownership_service import assert_project_access, require_request_user_id
        uid = require_request_user_id(request)
        assert_project_access(project_id, uid, log_prefix="EvidenceAuth")
    from semabridge.reconciliation.evidence_pack import (
        build_evidence_pdf,
        build_evidence_xlsx,
        generate_audit_trail_id,
    )

    records = get_latest_certifications(project_id=project_id, domain=domain)
    approvals = _load_approvals()
    enriched: List[Dict[str, Any]] = []
    latest_approver = approver
    latest_approved_at = None
    for r in records:
        cid = str(r.get("id") or r.get("metric_name") or "")
        ap = approvals.get(cid) or {}
        merged = {**r, **ap}
        enriched.append(merged)
        if ap.get("approved_by") and not latest_approver:
            latest_approver = ap.get("approved_by")
            latest_approved_at = ap.get("approved_at")

    audit_id = generate_audit_trail_id()
    fmt = (format or "pdf").lower().strip()
    if fmt in ("xlsx", "excel"):
        payload = build_evidence_xlsx(
            enriched,
            audit_trail_id=audit_id,
            project_id=project_id,
            approver=latest_approver,
            approved_at=latest_approved_at,
        )
        return Response(
            content=payload,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="semabridge-evidence-{audit_id}.xlsx"'},
        )

    payload = build_evidence_pdf(
        enriched,
        audit_trail_id=audit_id,
        project_id=project_id,
        approver=latest_approver,
        approved_at=latest_approved_at,
    )
    return Response(
        content=payload,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="semabridge-evidence-{audit_id}.pdf"'},
    )


class BatchCertifyRequest(BaseModel):
    items: List[CertifyMetricRequest] = Field(default_factory=list)


@router.post("/batch-certify", response_model=Dict[str, Any])
def batch_certify_metrics(req: BatchCertifyRequest, request: Request) -> Dict[str, Any]:
    """Run certification across multiple metrics and return an aggregated audit trail summary."""
    from semabridge.reconciliation.evidence_pack import generate_audit_trail_id

    audit_id = generate_audit_trail_id()
    results: List[Dict[str, Any]] = []
    certified_count = 0
    failed_count = 0
    for item in req.items:
        try:
            res = certify_metric_end_to_end(item, request)
            status = (res.get("verification") or {}).get("status", "UNKNOWN")
            if status == "CERTIFIED":
                certified_count += 1
            else:
                failed_count += 1
            results.append({"metric_name": item.metric_name, "status": status, "result": res})
        except HTTPException as exc:
            failed_count += 1
            results.append({"metric_name": item.metric_name, "status": "ERROR", "error": exc.detail})
        except Exception as exc:
            failed_count += 1
            results.append({"metric_name": item.metric_name, "status": "ERROR", "error": str(exc)})

    return {
        "audit_trail_id": audit_id,
        "total": len(req.items),
        "certified": certified_count,
        "failed": failed_count,
        "results": results,
    }


@router.post("/update-metric-sql", response_model=Dict[str, Any])
def update_metric_sql_expression(req: UpdateMetricSqlRequest) -> Dict[str, Any]:
    """Update and persist the generated/governed Snowflake SQL expression for a metric."""
    from semabridge.ontology.store import ontology_store
    from semabridge.ontology.models import DomainMetric

    m_name_clean = req.metric_name.strip()
    new_sql = req.sql_expression.strip()
    if not m_name_clean:
        raise HTTPException(status_code=400, detail="metric_name is required.")
    if not new_sql:
        raise HTTPException(status_code=400, detail="sql_expression must not be empty.")

    # Check for self-referencing expression that only references the metric itself
    clean_sql = new_sql.strip().replace('"', '').replace("'", "").replace("`", "").casefold()
    m_bare = m_name_clean.replace('"', '').replace("'", "").replace("`", "").casefold()
    m_leaf = m_bare.split(".")[-1]
    has_sql_calc = bool(re.search(r"[()+\-*/=<>]|\b(?:CASE|WHEN|THEN|ELSE|END|AND|OR|NOT|SUM|COUNT|AVG|MIN|MAX|DIV0|COALESCE|IFF)\s*\(", new_sql, re.I))
    parts = [p.strip() for p in clean_sql.split(".") if p.strip()]
    if not has_sql_calc and (clean_sql == m_bare or clean_sql == m_leaf or (len(parts) <= 2 and parts[-1] == m_leaf)):
        raise HTTPException(
            status_code=400,
            detail=f"Self-referencing SQL expression is not allowed: '{new_sql}' only references metric '{m_name_clean}'. Provide a real SQL expression (e.g. COUNT(BU.BU)).",
        )

    target_dom = None
    target_metric: Optional[DomainMetric] = None
    m_cf = m_name_clean.casefold()

    domains_to_check = []
    if req.domain:
        d = ontology_store.get_domain(req.domain)
        if d:
            domains_to_check.append(d)
    if req.project_id:
        p_doms = _get_project_domains_for_validation(req.project_id)
        if req.domain:
            # The named domain must belong to the project (one domain per model).
            allowed_ids = {d.id for d in p_doms}
            domains_to_check = [d for d in domains_to_check if d.id in allowed_ids]
        domains_to_check.extend(p_doms)
    else:
        fed = ontology_store.get_federated_ontology()
        domains_to_check.extend(list(fed.domains.values()))

    seen_doms = set()
    for dom in domains_to_check:
        if dom.domain in seen_doms:
            continue
        seen_doms.add(dom.domain)
        for m in dom.metrics:
            if m.name.casefold() == m_cf or (m.logical_name and m.logical_name.casefold() == m_cf):
                target_dom = dom
                target_metric = m
                break
        if target_metric is not None:
            break

    if target_dom is None or target_metric is None:
        raise HTTPException(
            status_code=404,
            detail=f"Metric '{m_name_clean}' not found in ontology.",
        )

    tm_bare = target_metric.name.strip().replace('"', '').replace("'", "").replace("`", "").casefold()
    tm_leaf = tm_bare.split(".")[-1]
    c_name = getattr(target_metric, "concept", "") or ""
    c_clean = c_name.strip().replace('"', '').replace("'", "").casefold()
    self_refs = {tm_bare, tm_leaf, m_bare, m_leaf}
    if c_clean:
        self_refs.add(f"{c_clean}.{tm_leaf}")
        self_refs.add(f"{c_clean}.{m_leaf}")
        self_refs.add(f"{c_clean}.{tm_bare}")
    if not has_sql_calc and clean_sql in self_refs:
        raise HTTPException(
            status_code=400,
            detail=f"Self-referencing SQL expression is not allowed: '{new_sql}' only references metric '{target_metric.name}'. Provide a real SQL expression (e.g. COUNT(BU.BU)).",
        )

    updated_metrics = []
    for m in target_dom.metrics:
        if m.name.casefold() == target_metric.name.casefold():
            updated_metrics.append(m.model_copy(update={"sql_expression": new_sql}))
        else:
            updated_metrics.append(m)

    updated_dom = target_dom.model_copy(update={"metrics": updated_metrics})
    try:
        ontology_store.add_or_update_domain(
            updated_dom,
            original=target_dom.domain,
            enforce_bi_formula_readonly=False,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to update metric SQL: {exc}")

    return {
        "success": True,
        "domain": target_dom.domain,
        "metric_name": target_metric.name,
        "sql_expression": new_sql,
        "dax_expression": target_metric.dax_expression,
    }


def _build_metrics_from_project_snapshots_or_view(project_id: str, dep_info: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build reconciliation metrics from the project's latest successful deployed model (snapshot) or semantic view."""
    from semabridge.ontology.project_models import project_models, ProjectModel
    from semabridge.ontology.per_model import build_model_domain
    from semabridge.repository.model_repository import ModelRepository

    view_name = dep_info.get("semantic_view") or dep_info.get("view_name") or ""
    metrics_list: List[Dict[str, Any]] = []
    seen: Set[Any] = set()

    # 1. Try from project models and snapshots
    try:
        pms = project_models(project_id, repo=ModelRepository())
    except Exception as exc:
        logger.debug("project_models lookup failed for %s: %s", project_id, exc)
        pms = []

    models_with_blob = [pm for pm in pms if pm.blob]
    if not models_with_blob:
        try:
            head = ModelRepository().get_head(project_id)
            if head and head.sml_blob:
                models_with_blob = [
                    ProjectModel(
                        model_id=project_id,
                        model_name=dep_info.get("model_name") or project_id,
                        snapshot_id=head.snapshot_id,
                        blob=head.sml_blob,
                        semantic_view=view_name,
                    )
                ]
        except Exception as exc:
            logger.debug("get_head lookup failed for %s: %s", project_id, exc)

    for pm in models_with_blob:
        try:
            dom = build_model_domain(project_id, pm)
            concept_map = {c.name: c for c in getattr(dom, "concepts", [])}
            for c in getattr(dom, "concepts", []):
                if getattr(c, "logical_name", None):
                    concept_map[c.logical_name] = c

            sv_dom = getattr(dom, "semantic_view_name", None) or view_name
            for m in getattr(dom, "metrics", []):
                seen_key = (sv_dom.split(".")[-1].casefold() if sv_dom else dom.domain, m.name)
                if seen_key in seen:
                    continue
                seen.add(seen_key)
                c = concept_map.get(m.concept)
                dims = []
                if c:
                    for a in getattr(c, "attributes", []):
                        if not a.is_hidden and not re.search(r"INT|DEC|FLOAT|NUM", a.data_type or "", re.I):
                            dim_name = f"{c.logical_name or c.name}.{a.logical_name or a.name}"
                            dims.append(dim_name)

                target_view = getattr(m, "semantic_view_name", None) or sv_dom or (c.physical_table if c else m.concept) or ""
                target_kind = "semantic_view" if (sv_dom or getattr(m, "semantic_view_name", None)) else "table"

                metrics_list.append({
                    "name": m.name,
                    "logical_name": m.logical_name or m.name,
                    "label": m.label or m.name,
                    "domain": dom.domain,
                    "domain_id": dom.id,
                    "model_id": getattr(dom, "source_model_id", None),
                    "dax_expression": m.dax_expression or "",
                    "sql_expression": m.sql_expression or "",
                    "target_table_or_view": target_view,
                    "target_kind": target_kind,
                    "concept": m.concept,
                    "dimensions": dims,
                })
        except Exception as exc:
            logger.debug("Failed building domain from model %s: %s", pm.model_name, exc)

    if metrics_list:
        return metrics_list

    # 2. Try DDL parsing if available
    ddl = dep_info.get("ddl")
    target_view = view_name or "SEMANTIC_VIEW"
    if ddl and isinstance(ddl, str):
        try:
            from semabridge.connectors.snowflake_emitter_parts.semantic_view_items import SemanticViewDDL
            from semabridge.ontology.models import strip_ddl_clauses

            sv = SemanticViewDDL(ddl)
            sv_dims: List[str] = []
            for d in sv.items("DIMENSIONS"):
                d_id = f"{d.alias}.{d.name}" if d.alias and d.name and "." not in d.name else d.name
                if d_id and d_id not in sv_dims:
                    sv_dims.append(d_id)

            for m in sv.items("METRICS"):
                m_name = m.name
                if m_name and m_name not in seen:
                    seen.add(m_name)
                    clean_sql = strip_ddl_clauses(m.expr)
                    metrics_list.append({
                        "name": m_name,
                        "logical_name": m_name,
                        "label": m_name,
                        "domain": project_id,
                        "domain_id": project_id,
                        "model_id": None,
                        "dax_expression": "",
                        "sql_expression": clean_sql,
                        "target_table_or_view": target_view,
                        "target_kind": "semantic_view",
                        "concept": m.alias or "",
                        "dimensions": sv_dims,
                        "is_private": bool(m.private),
                    })
        except Exception as exc:
            logger.debug("Failed extracting metrics from SemanticViewDDL: %s", exc)

    if metrics_list:
        return metrics_list

    # 3. Try DESCRIBE SEMANTIC VIEW in Snowflake
    if view_name:
        try:
            from semabridge.api.routers.ai_router import execute_semantic_query, ExecuteQueryRequest
            desc_resp = execute_semantic_query(
                ExecuteQueryRequest(
                    sql=f"DESCRIBE SEMANTIC VIEW {view_name}",
                    target="SNOWFLAKE",
                    project_id=project_id,
                )
            )
            rows = desc_resp.rows or []
            cols = [str(c).upper() for c in (desc_resp.columns or [])]
            kind_idx = cols.index("KIND") if "KIND" in cols else -1
            name_idx = cols.index("NAME") if "NAME" in cols else 0
            expr_idx = cols.index("EXPRESSION") if "EXPRESSION" in cols else -1

            dims = []
            metrics_raw = []
            for r in rows:
                k = str(r[kind_idx]).upper() if kind_idx >= 0 and kind_idx < len(r) else ""
                n = str(r[name_idx]).strip().replace('"', '') if name_idx < len(r) else ""
                e = str(r[expr_idx]).strip() if expr_idx >= 0 and expr_idx < len(r) else n
                if "DIMENSION" in k:
                    dims.append(n)
                elif "METRIC" in k or not k:
                    metrics_raw.append((n, e))

            for n, e in metrics_raw:
                if n and n not in seen:
                    seen.add(n)
                    metrics_list.append({
                        "name": n,
                        "logical_name": n,
                        "label": n,
                        "domain": project_id,
                        "domain_id": project_id,
                        "model_id": None,
                        "dax_expression": "",
                        "sql_expression": e,
                        "target_table_or_view": view_name,
                        "target_kind": "semantic_view",
                        "concept": "",
                        "dimensions": dims,
                    })
        except Exception as exc:
            logger.debug("DESCRIBE SEMANTIC VIEW failed for %s: %s", view_name, exc)

    return metrics_list


_CLOSING_BALANCE_MAX_RE = re.compile(
    r"\bFILTER\s*\(.*?\[([^\]]+)\]\s*=\s*MAX\s*\([^)]*\[([^\]]+)\]\s*\)",
    re.IGNORECASE | re.DOTALL,
)
_LASTNONBLANK_RE = re.compile(r"\bLASTNONBLANK\s*\(", re.IGNORECASE)
_MEASURE_REF_RE = re.compile(r"(?<![A-Za-z0-9_\]])\[([^\]]+)\]")


def _enrich_closing_balance_advisories(metrics_list: List[Dict[str, Any]]) -> None:
    """Attach closing_balance_non_additive_semantics to closing-balance metrics and transitive dependents."""
    if not metrics_list:
        return
    from semabridge.converter.dax_ast_parser import (
        ADVISORY_CATEGORY_CLOSING_BALANCE_NON_ADDITIVE,
        ADVISORY_NOTE_CLOSING_BALANCE_NON_ADDITIVE,
    )

    flagged_keys: set[str] = set()
    for m in metrics_list:
        cats = list(m.get("advisory_categories") or [])
        notes = list(m.get("advisory_notes") or [])
        dax = str(m.get("dax_expression") or "")
        is_direct = ADVISORY_CATEGORY_CLOSING_BALANCE_NON_ADDITIVE in cats or bool(m.get("non_additive_dimension"))
        if not is_direct and dax:
            max_match = _CLOSING_BALANCE_MAX_RE.search(dax)
            if max_match and max_match.group(1).strip().casefold() == max_match.group(2).strip().casefold():
                is_direct = True
            elif _LASTNONBLANK_RE.search(dax):
                is_direct = True
        if is_direct:
            if ADVISORY_CATEGORY_CLOSING_BALANCE_NON_ADDITIVE not in cats:
                cats.append(ADVISORY_CATEGORY_CLOSING_BALANCE_NON_ADDITIVE)
                notes.append(ADVISORY_NOTE_CLOSING_BALANCE_NON_ADDITIVE)
            m["advisory_categories"] = cats
            m["advisory_notes"] = notes
            for k in (m.get("name"), m.get("logical_name"), m.get("label")):
                if k:
                    flagged_keys.add(str(k).strip().casefold())

    changed = True
    while changed:
        changed = False
        for m in metrics_list:
            cats = list(m.get("advisory_categories") or [])
            if ADVISORY_CATEGORY_CLOSING_BALANCE_NON_ADDITIVE in cats:
                continue
            dax = str(m.get("dax_expression") or "")
            refs = {r.strip().casefold() for r in _MEASURE_REF_RE.findall(dax)} if dax else set()
            if refs & flagged_keys:
                notes = list(m.get("advisory_notes") or [])
                cats.append(ADVISORY_CATEGORY_CLOSING_BALANCE_NON_ADDITIVE)
                notes.append(ADVISORY_NOTE_CLOSING_BALANCE_NON_ADDITIVE)
                m["advisory_categories"] = cats
                m["advisory_notes"] = notes
                for k in (m.get("name"), m.get("logical_name"), m.get("label")):
                    if k:
                        flagged_keys.add(str(k).strip().casefold())
                changed = True


@router.get("/project-metrics", response_model=Dict[str, Any])
def get_project_reconciliation_metrics(
    project_id: Optional[str] = None,
    view: Optional[str] = None,
) -> Dict[str, Any]:
    """List metrics with DAX expressions, Snowflake SQL expressions, deployed view names, and dimensions."""
    from semabridge.ontology.store import ontology_store
    from semabridge.repository.model_repository import ModelRepository

    raw_pid = (project_id or "").strip() or None
    canonical_pid = raw_pid
    if raw_pid:
        try:
            from semabridge.api.services.project_shared import resolve_canonical_project_id
            c = resolve_canonical_project_id(raw_pid)
            if c:
                canonical_pid = c
        except Exception:
            pass

    resolved_view = None
    dep_info: Dict[str, Any] = {}
    if canonical_pid:
        repo = ModelRepository()
        try:
            if view:
                resolved_view = repo.validate_project_view(canonical_pid, view)
            else:
                deployments = repo.list_project_deployments(canonical_pid, include_unmanaged=True)
                latest = next((d for d in deployments if d.get("is_latest")), None)
                resolved_view = latest["semantic_view"] if latest else None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        try:
            dep_info = repo.get_project_deployment_info(canonical_pid)
        except Exception:
            dep_info = {}

    if resolved_view:
        dep_info["semantic_view"] = resolved_view
        dep_info["view_name"] = resolved_view.strip().split(".")[-1].strip('"')

    domains = _get_project_domains_for_validation(canonical_pid) if canonical_pid else list(
        ontology_store.get_federated_ontology().domains.values()
    )
    if canonical_pid and not domains and raw_pid != canonical_pid:
        domains = _get_project_domains_for_validation(raw_pid)

    if canonical_pid and not domains:
        try:
            from semabridge.ontology.per_model import sync_project_model_domains
            sync_project_model_domains(canonical_pid, ontology_store)
            domains = _get_project_domains_for_validation(canonical_pid)
        except Exception as ex:
            logger.debug("Auto-refresh of ontology domains for project %s failed: %s", canonical_pid, ex)

    # A domain without its own view only inherits the project's deployed view
    # when the project has a single view (multi-model: one view per model).
    own_views = {str(getattr(d, "semantic_view_name", "") or "").split(".")[-1].casefold() for d in domains}
    own_views.discard("")
    view_name = resolved_view or ("" if len(own_views) > 1 else (dep_info.get("semantic_view") or dep_info.get("view_name") or ""))

    metrics_list = []
    seen = set()
    for dom in domains:
        concept_map = {c.name: c for c in getattr(dom, "concepts", [])}
        for c in getattr(dom, "concepts", []):
            if getattr(c, "logical_name", None):
                concept_map[c.logical_name] = c

        sv_dom = getattr(dom, "semantic_view_name", None) or view_name
        for m in getattr(dom, "metrics", []):
            # Same-named metrics of different models (views) are separate rows.
            seen_key = (sv_dom.split(".")[-1].casefold() if sv_dom else dom.domain, m.name)
            if seen_key in seen:
                continue
            seen.add(seen_key)
            c = concept_map.get(m.concept)
            dims = []
            if c:
                for a in getattr(c, "attributes", []):
                    if not a.is_hidden and not re.search(r"INT|DEC|FLOAT|NUM", a.data_type or "", re.I):
                        dim_name = f"{c.logical_name or c.name}.{a.logical_name or a.name}"
                        dims.append(dim_name)

            target_view = getattr(m, "semantic_view_name", None) or sv_dom or (c.physical_table if c else m.concept) or ""
            target_kind = "semantic_view" if (sv_dom or getattr(m, "semantic_view_name", None)) else "table"

            from semabridge.ai.metric_execution.service import is_comparable_against_source
            is_comp, comp_reason = is_comparable_against_source(m)

            metrics_list.append({
                "name": m.name,
                "logical_name": m.logical_name or m.name,
                "label": m.label or m.name,
                "domain": dom.domain,
                "domain_id": dom.id,
                "model_id": getattr(dom, "source_model_id", None),
                "dax_expression": m.dax_expression or "",
                "sql_expression": m.sql_expression or "",
                "target_table_or_view": target_view,
                "target_kind": target_kind,
                "concept": m.concept,
                "dimensions": dims,
                "origin": getattr(m, "origin", None),
                "is_synthesized": getattr(m, "is_synthesized", None),
                "non_additive_dimension": getattr(m, "non_additive_dimension", None),
                "advisory_categories": list(getattr(m, "advisory_categories", None) or []),
                "advisory_notes": list(getattr(m, "advisory_notes", None) or []),
                "source_comparable": is_comp,
                "non_comparable_reason": comp_reason,
            })

    if not metrics_list and canonical_pid:
        metrics_list = _build_metrics_from_project_snapshots_or_view(canonical_pid, dep_info)

    _enrich_closing_balance_advisories(metrics_list)

    all_dims = []
    seen_dims = set()
    for dom in domains:
        for c in getattr(dom, "concepts", []):
            c_name = c.logical_name or c.name
            for a in getattr(c, "attributes", []):
                if not getattr(a, "is_hidden", False) and not re.search(r"INT|DEC|FLOAT|NUM", getattr(a, "data_type", "") or "", re.I):
                    qname = f"{c_name}.{a.logical_name or a.name}"
                    if qname not in seen_dims:
                        seen_dims.add(qname)
                        all_dims.append({
                            "qualified_name": qname,
                            "table": c_name,
                            "column": a.logical_name or a.name,
                            "label": f"{c_name} → {a.logical_name or a.name}",
                        })

    return {
        "project_id": canonical_pid or project_id,
        "view": resolved_view,
        "semantic_view": resolved_view,
        "count": len(metrics_list),
        "metrics": metrics_list,
        "dimensions": all_dims,
    }


# ─── SML SYNCHRONIZATION & GOLDEN DATASET WORKFLOW ───────────────────────────

class SyncSmlRequest(BaseModel):
    project_id: Optional[str] = None
    force: bool = False


@router.post("/sync-sml", response_model=Dict[str, Any])
def sync_sml_endpoint(
    req: SyncSmlRequest,
    request: Request,
) -> Dict[str, Any]:
    """Synchronize Semantic Modeling Layer (SML) definitions with ontology domains and project configurations."""
    import time
    from semabridge.api.services.project_shared import resolve_canonical_project_id
    from semabridge.ontology.per_model import sync_project_model_domains
    from semabridge.ontology.store import DomainOntologyStore

    if not req.project_id or not str(req.project_id).strip() or str(req.project_id).strip().lower() == "default":
        raise HTTPException(status_code=422, detail="A valid project_id is required; implicit 'default' is not allowed.")
    canonical_pid = resolve_canonical_project_id(req.project_id) or req.project_id

    store = DomainOntologyStore()
    try:
        report = sync_project_model_domains(canonical_pid, store)
    except Exception as exc:
        logger.warning("Error syncing SML domains for %s: %s", canonical_pid, exc)
        raise HTTPException(status_code=500, detail=f"SML synchronization failed: {str(exc)}")

    # Persist last_sml_sync in project configuration metadata
    try:
        from semabridge.api.services.project_config_store import get_project_config, save_project_config
        cfg = get_project_config(canonical_pid) or {}
        cfg["last_sml_sync"] = {
            "timestamp": time.time(),
            "status": "SYNCHRONIZED",
            "domains": list(report.keys()) if isinstance(report, dict) else [],
        }
        save_project_config(canonical_pid, cfg, reason="sml_sync")
    except Exception as ex:
        logger.debug("Could not record last_sml_sync in project config: %s", ex)

    return {
        "success": True,
        "status": "SYNCHRONIZED",
        "project_id": canonical_pid,
        "domains_synced": len(report) if isinstance(report, dict) else 1,
        "report": report if isinstance(report, dict) else {},
        "timestamp": time.time(),
    }


class GoldenDatasetUploadRequest(BaseModel):
    project_id: str
    name: Optional[str] = "Golden Dataset"
    raw_content: str
    metric_column: Optional[str] = None
    dimension_columns: List[str] = Field(default_factory=list)


@router.post("/golden-dataset/upload", response_model=Dict[str, Any])
def upload_golden_dataset_endpoint(req: GoldenDatasetUploadRequest) -> Dict[str, Any]:
    """Upload, parse, validate, version, and persist a reference golden dataset."""
    from semabridge.reconciliation.golden_dataset_service import (
        parse_and_validate_dataset,
        save_golden_dataset,
    )

    parsed = parse_and_validate_dataset(
        raw_content=req.raw_content,
        metric_column=req.metric_column,
        dimension_columns=req.dimension_columns,
    )
    if not parsed.get("success"):
        raise HTTPException(status_code=400, detail=parsed.get("error", "Failed to parse dataset."))

    saved = save_golden_dataset(
        project_id=req.project_id,
        name=req.name or "Golden Dataset",
        parsed_data=parsed,
        raw_content=req.raw_content,
    )
    return saved


class GoldenDatasetReconcileRequest(BaseModel):
    project_id: str
    metric_name: str
    dimension_keys: List[str] = Field(default_factory=list)
    dataset_id: Optional[str] = None
    raw_content: Optional[str] = None
    golden_rows: Optional[List[Dict[str, Any]]] = None
    target_view: Optional[str] = None
    target_platform: Optional[str] = "SNOWFLAKE"
    metric_column: Optional[str] = None
    slice_column: Optional[str] = None
    tolerance_pct: float = 0.01
    null_policy: str = "STRICT_NULL"
    filename: Optional[str] = None
    upload_timestamp: Optional[str] = None


@router.post("/golden-dataset/reconcile", response_model=Dict[str, Any])
def reconcile_golden_dataset_endpoint(
    req: GoldenDatasetReconcileRequest,
    request: Request,
) -> Dict[str, Any]:
    """Reconcile reference golden dataset rows against live warehouse results with deployment gates."""
    from semabridge.reconciliation.golden_dataset_service import (
        get_golden_dataset,
        parse_and_validate_dataset,
        reconcile_golden_dataset_end_to_end,
    )

    rows = req.golden_rows or []
    if not rows and req.raw_content:
        parsed = parse_and_validate_dataset(
            raw_content=req.raw_content,
            metric_column=req.metric_column or req.metric_name,
            dimension_columns=req.dimension_keys,
        )
        if not parsed.get("success"):
            raise HTTPException(status_code=400, detail=parsed.get("error", "Failed to parse dataset."))
        rows = parsed.get("rows", [])

    if not rows and req.dataset_id:
        saved = get_golden_dataset(req.project_id, req.dataset_id)
        if saved:
            rows = saved.get("rows", [])

    if not rows:
        raise HTTPException(
            status_code=400,
            detail="No golden rows provided. Provide golden_rows, raw_content, or a valid dataset_id.",
        )

    from semabridge.api.services.project_ownership_service import assert_project_access, require_request_user_id
    user_id = require_request_user_id(request)
    if req.project_id:
        assert_project_access(req.project_id, user_id, log_prefix="GoldenDatasetAuth")

    res = reconcile_golden_dataset_end_to_end(
        project_id=req.project_id,
        metric_name=req.metric_name,
        dimension_keys=req.dimension_keys,
        golden_rows=rows,
        target_view=req.target_view,
        target_platform=req.target_platform,
        metric_column=req.metric_column,
        slice_column=req.slice_column,
        tolerance_pct=req.tolerance_pct,
        null_policy=req.null_policy,
        owner_id=user_id,
        filename=req.filename,
        upload_timestamp=req.upload_timestamp,
    )
    return res


@router.get("/golden-dataset/{dataset_id}", response_model=Dict[str, Any])
def get_golden_dataset_endpoint(project_id: str, dataset_id: str) -> Dict[str, Any]:
    """Retrieve saved golden dataset metadata and rows."""
    from semabridge.reconciliation.golden_dataset_service import get_golden_dataset
    dataset = get_golden_dataset(project_id, dataset_id)
    if not dataset:
        raise HTTPException(status_code=404, detail=f"Golden dataset '{dataset_id}' not found.")
    return dataset


@router.post("/time-window/reconcile", response_model=Dict[str, Any])
def reconcile_time_window_endpoint(
    req: TimeWindowReconcileRequest,
    request: Request,
) -> Dict[str, Any]:
    """Dynamically execute period-by-period DAX vs warehouse SQL parity comparisons."""
    from semabridge.reconciliation.time_window_service import reconcile_time_window_parity_end_to_end

    from semabridge.api.services.project_ownership_service import assert_project_access, require_request_user_id
    user_id = require_request_user_id(request)
    if req.project_id:
        assert_project_access(req.project_id, user_id, log_prefix="GoldenDatasetAuth")

    tgt_plat = (req.target_platform or "").strip().upper()
    if not tgt_plat:
        from semabridge.ai.project_connection import _project_meta
        meta = _project_meta(req.project_id) if req.project_id else {}
        plat_cands = [
            str(meta.get("target_type") or "").strip().upper(),
            str(meta.get("target_platform") or "").strip().upper(),
        ]
        target_dict = meta.get("target") or (meta.get("targets")[0] if isinstance(meta.get("targets"), list) and meta.get("targets") else {})
        if isinstance(target_dict, dict):
            plat_cands.append(str(target_dict.get("platform") or target_dict.get("type") or "").strip().upper())
        resolved_plat = next((p for p in plat_cands if p in ("SNOWFLAKE", "DATABRICKS")), None)
        if not resolved_plat:
            raise HTTPException(
                status_code=400,
                detail=f"Target warehouse platform is not configured for project '{req.project_id}' and was not specified in the request.",
            )
        tgt_plat = resolved_plat

    tol = req.tolerance_pct if req.tolerance_pct is not None else 0.01
    if tol < 0.0 or tol > 100.0:
        raise HTTPException(status_code=422, detail=f"Tolerance percentage must be between 0.0 and 100.0% (received {tol}).")

    return reconcile_time_window_parity_end_to_end(
        project_id=req.project_id,
        metric_name=req.metric_name,
        date_dimension=req.date_dimension,
        granularity=req.granularity,
        start_date=req.start_date,
        end_date=req.end_date,
        target_platform=tgt_plat,
        target_view=req.target_view,
        tolerance_pct=tol,
        null_policy=req.null_policy or "STRICT_NULL",
        owner_id=user_id,
        target_kind=req.target_kind,
    )



