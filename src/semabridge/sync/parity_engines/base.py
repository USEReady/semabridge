"""Base contract and result structures for Cross-Platform Parity Engines."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
import re
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class EngineResult:
    """Result of metric compilation and execution on a single engine."""

    platform: str  # snowflake | databricks | fabric | mock
    query_text: str  # The compiled query shown to the user
    status: str  # SUCCESS | NO_VALUE | EXECUTION_FAILED | NOT_CONFIGURED | SKIPPED
    value: Optional[Decimal] = None  # Normalized Decimal (4 places) or None
    raw_value: Optional[Any] = None
    execution_ms: float = 0.0
    error: Optional[str] = None
    columns: List[str] = field(default_factory=list)
    rows: List[Any] = field(default_factory=list)
    project_id: str = ""
    view: str = ""
    logical_model_id: str = ""
    logical_model_name: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "platform": self.platform,
            "query_text": self.query_text,
            "status": self.status,
            "value": str(self.value) if self.value is not None else None,
            "raw_value": self.raw_value,
            "execution_ms": round(self.execution_ms, 2),
            "error": self.error,
            "columns": self.columns,
            "row_count": len(self.rows),
            "project_id": self.project_id,
            "view": self.view,
            "logical_model_id": self.logical_model_id,
            "logical_model_name": self.logical_model_name,
        }


@dataclass
class ParityResult:
    """Overall cross-platform parity verdict and per-engine results."""

    metric_name: str
    mode: str  # "live" | "mock"
    tolerance_pct: float  # The threshold actually applied
    verdict: str  # PASS | FAIL | NOT_COMPARABLE
    compared_count: int  # Number of engines that produced a valid numeric value
    results: List[EngineResult] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "metric_name": self.metric_name,
            "mode": self.mode,
            "tolerance_pct": self.tolerance_pct,
            "verdict": self.verdict,
            "compared_count": self.compared_count,
            "results": [r.to_dict() for r in self.results],
        }


def _resolve_warehouse_executor_config(
    project_id: Optional[str],
    connector: str,
    owner_id: Optional[str] = None,
    config: Any = None,
) -> Any:
    """Convert an optional dict config (e.g. {'account_id': ...}) into a typed warehouse config or None."""
    if config is None:
        return None
    if not isinstance(config, dict):
        return config
    acc_id = str(config.get("account_id") or "").strip()
    if acc_id:
        try:
            from semabridge.ai.project_connection import _build_from_account, _project_meta
            from semabridge.core.settings import reload_settings

            cfg = reload_settings()
            conn = connector.upper()
            base = cfg.snowflake if conn == "SNOWFLAKE" else cfg.databricks
            meta = _project_meta(project_id) if project_id else {}
            built = _build_from_account(acc_id, conn, base, meta)
            if built is not None:
                return built
        except Exception:
            pass
    return None


def _resolve_platform_deployed_view(project_id: Optional[str], platform: str) -> str:
    """Resolve the deployed semantic/metric view strictly for the given platform."""
    if not project_id or not platform:
        return ""
    norm_plat = platform.strip().lower()
    try:
        from semabridge.repository.model_repository import ModelRepository

        repo = ModelRepository()
        deps = repo.list_project_deployments(project_id, include_unmanaged=True) or []
        matching = [
            d for d in deps
            if (d.get("platform") or d.get("target_platform") or "").strip().lower() == norm_plat
            and d.get("semantic_view")
        ]
        if not matching:
            return ""
        latest = next((d for d in matching if d.get("is_latest")), None) or matching[0]
        return str(latest["semantic_view"]).strip()
    except Exception:
        return ""


def _normalize_dim_token(dim: str) -> Tuple[str, str]:
    """Return (full_normalized, column_only_normalized) for a dimension reference."""
    cleaned = str(dim or "").strip().strip('"').strip("'").replace("]", "").replace("[", ".")
    cleaned = ".".join(p.strip().strip('"').strip("'") for p in cleaned.split(".") if p.strip())
    norm = cleaned.casefold()
    col = norm.split(".")[-1] if norm else ""
    return norm, col


_DAX_TIME_INTEL_RE = None


def _extract_dax_context_requirements(
    dax_expr: Optional[str],
    metrics_by_key: Optional[Dict[str, Dict[str, Any]]] = None,
    visited: Optional[set] = None,
) -> Tuple[List[str], List[str]]:
    """Extract (exact_column_dims, date_table_dims) required by a DAX expression.

    Inspects DAX time-intelligence functions (e.g. SAMEPERIODLASTYEAR, DATEADD, TOTALYTD),
    SELECTEDVALUE('Table'[Col]) calls, and transitively referenced [Measure] expressions.
    """
    import re

    expr = str(dax_expr or "")
    if not expr.strip():
        return [], []

    exact_dims: List[str] = []
    date_dims: List[str] = []
    seen_exact: set[str] = set()
    seen_date: set[str] = set()

    def _add_exact(tbl: str, col: str) -> None:
        tok = f"{tbl.strip()}.{col.strip()}"
        k = tok.casefold()
        if k not in seen_exact:
            seen_exact.add(k)
            exact_dims.append(tok)

    def _add_date(tbl: str, col: str) -> None:
        tok = f"{tbl.strip()}.{col.strip()}"
        k = tok.casefold()
        if k not in seen_date:
            seen_date.add(k)
            date_dims.append(tok)

    time_intel_funcs = (
        r"SAMEPERIODLASTYEAR|DATEADD|DATESYTD|DATESMTD|DATESQTD|PARALLELPERIOD|"
        r"PREVIOUSMONTH|PREVIOUSYEAR|PREVIOUSQUARTER|PREVIOUSDAY|"
        r"NEXTMONTH|NEXTYEAR|NEXTQUARTER|TOTALYTD|TOTALMTD|TOTALQTD|"
        r"OPENINGBALANCEMONTH|CLOSINGBALANCEMONTH|OPENINGBALANCEYEAR|CLOSINGBALANCEYEAR|"
        r"DATESINPERIOD|DATESBETWEEN"
    )
    for m in re.finditer(
        rf"\b(?:{time_intel_funcs})\s*\([^)]*?'([^']+)'\s*\[([^\]]+)\]",
        expr,
        re.I,
    ):
        _add_date(m.group(1), m.group(2))

    for m in re.finditer(r"\bSELECTEDVALUE\s*\(\s*'([^']+)'\s*\[([^\]]+)\]", expr, re.I):
        _add_exact(m.group(1), m.group(2))

    if metrics_by_key is not None:
        v = visited if visited is not None else set()
        for ref in re.findall(r"(?<!')\[([^\]]+)\]", expr):
            rk = ref.strip().casefold()
            if not rk or rk in v:
                continue
            ref_m = metrics_by_key.get(rk)
            if ref_m and ref_m.get("dax_expression"):
                v.add(rk)
                sub_exact, sub_date = _extract_dax_context_requirements(
                    ref_m.get("dax_expression"), metrics_by_key, v
                )
                for d in sub_exact:
                    t, c = d.split(".", 1)
                    _add_exact(t, c)
                for d in sub_date:
                    t, c = d.split(".", 1)
                    _add_date(t, c)

    return exact_dims, date_dims


def resolve_missing_required_dimensions(
    project_id: Optional[str],
    metric_name: str,
    provided_filters: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Return required dimensions or date context declared by the model that are absent from provided_filters.

    Reads the model's metric definition (sql_expression, dax_expression, description,
    non_additive_by / required_dimensions) without hardcoding any metric or dimension names.
    """
    pid = str(project_id or "").strip()
    m_req = str(metric_name or "").strip()
    if not pid or not m_req:
        return []

    try:
        from semabridge.api.routers.reconciliation_router import get_project_reconciliation_metrics
        from semabridge.ai.bi_truth_service import _is_window_metric

        data = get_project_reconciliation_metrics(pid)
        all_metrics = data.get("metrics", []) or []
        req_fold = m_req.casefold()
        matched_metric: Optional[Dict[str, Any]] = None
        metrics_by_key: Dict[str, Dict[str, Any]] = {}
        for m in all_metrics:
            candidates = [m.get("name"), m.get("logical_name"), m.get("label"), m.get("raw_name")]
            for c in candidates:
                ck = str(c or "").strip().casefold()
                if ck:
                    metrics_by_key.setdefault(ck, m)
            if matched_metric is None and any(str(c or "").strip().casefold() == req_fold for c in candidates if c):
                matched_metric = m
        if not matched_metric:
            return []

        required_exact: List[str] = []
        required_date: List[str] = []
        seen_norm: set[str] = set()

        def _add_exact_dim(d: str) -> None:
            d_clean = str(d or "").strip()
            if not d_clean:
                return
            d_norm, _ = _normalize_dim_token(d_clean)
            if d_norm and d_norm not in seen_norm:
                seen_norm.add(d_norm)
                required_exact.append(d_clean)

        _, win_dims = _is_window_metric(
            matched_metric.get("sql_expression"),
            matched_metric.get("description"),
            matched_metric.get("name"),
        )
        for d in win_dims:
            _add_exact_dim(d)

        for key in ("non_additive_by", "required_dimensions"):
            extra = matched_metric.get(key)
            if isinstance(extra, (list, tuple)):
                for d in extra:
                    _add_exact_dim(str(d))

        dax_exact, dax_date = _extract_dax_context_requirements(
            matched_metric.get("dax_expression"),
            metrics_by_key=metrics_by_key,
            visited={req_fold},
        )
        for d in dax_exact:
            _add_exact_dim(d)
        for d in dax_date:
            d_norm, _ = _normalize_dim_token(d)
            if d_norm and d_norm not in seen_norm:
                seen_norm.add(d_norm)
                required_date.append(d)

        if not required_exact and not required_date:
            return []

        provided_tokens: set[str] = set()
        provided_tables: set[str] = set()
        for fk, fv in (provided_filters or {}).items():
            if fv is None:
                continue
            fk_norm, fk_col = _normalize_dim_token(str(fk))
            if fk_norm:
                provided_tokens.add(fk_norm)
                if "." in fk_norm:
                    provided_tables.add(fk_norm.split(".", 1)[0])
            if fk_col:
                provided_tokens.add(fk_col)

        missing: List[str] = []
        for d in required_exact:
            d_norm, d_col = _normalize_dim_token(d)
            if d_norm not in provided_tokens and d_col not in provided_tokens:
                missing.append(d)
        for d in required_date:
            d_norm, d_col = _normalize_dim_token(d)
            d_tbl = d_norm.split(".", 1)[0] if "." in d_norm else ""
            if (
                d_norm not in provided_tokens
                and d_col not in provided_tokens
                and (not d_tbl or d_tbl not in provided_tables)
            ):
                missing.append(f"{d} (date context)")
        return missing
    except Exception as exc:
        raise RuntimeError(
            f"Failed resolving required dimensions for '{project_id}/{metric_name}': {exc}"
        ) from exc


def resolve_stored_placeholder_reason(
    project_id: Optional[str],
    metric_name: Optional[str],
    *,
    view_name: Optional[str] = None,
) -> Optional[str]:
    """Return a stored decline/placeholder reason from ontology or local DB metadata (no warehouse call)."""
    if not project_id or not metric_name:
        return None
    target_fold = str(metric_name).strip().casefold()
    if not target_fold:
        return None

    # 1. Check ontology_store (stored at translate/load time)
    try:
        from semabridge.ontology.store import ontology_store

        for dom in ontology_store.domains_for(project_id):
            for m in getattr(dom, "metrics", []) or []:
                if str(getattr(m, "name", "") or "").strip().casefold() != target_fold:
                    continue
                cats = [str(c).strip().lower() for c in (getattr(m, "advisory_categories", None) or [])]
                notes = [str(n).strip() for n in (getattr(m, "advisory_notes", None) or []) if str(n).strip()]
                if "translation_declined" in cats or "placeholder" in cats:
                    detail = "; ".join(notes) if notes else "translation declined"
                    return f"Target metric '{metric_name}' is a deployed NULL placeholder ({detail})."
                for note in notes:
                    if re.match(r"^(?:declined:|not applicable:|placeholder:|CAST\s*\(\s*NULL\b)", note, re.I):
                        return f"Target metric '{metric_name}' is a deployed NULL placeholder ({note})."
                if getattr(m, "is_placeholder", False):
                    reason = getattr(m, "sync_failure_reason", None) or ("; ".join(notes) if notes else "")
                    if reason:
                        return f"Target metric '{metric_name}' is a deployed NULL placeholder ({reason})."
                    return f"Target metric '{metric_name}' is a deployed NULL placeholder and is not a measurement."
    except Exception:
        pass

    # 2. Check local DB baseline/snapshot metadata (no warehouse round-trip)
    try:
        import json
        from sqlalchemy import select
        from semabridge.repository.model_repository import ModelRepository, _deserialize_sml_blob
        from semabridge.repository.orm.project_models import DriftBaselineRow

        repo = ModelRepository()
        norm_pid = project_id[5:] if project_id.startswith("proj-") else project_id
        cand_pids = list(dict.fromkeys([project_id, norm_pid, f"proj-{norm_pid}"]))
        with repo._session() as session:
            b_rows = session.execute(
                select(DriftBaselineRow)
                .where(DriftBaselineRow.project_id.in_(cand_pids))
                .order_by(DriftBaselineRow.updated_at.desc())
                .limit(10)
            ).scalars().all()
            for row in b_rows:
                if view_name and row.view_name and view_name.replace('"', "").upper() not in row.view_name.replace('"', "").upper():
                    continue
                data = json.loads(row.payload_json) if isinstance(row.payload_json, str) else (row.payload_json or {})
                for k, expr in (data.get("metrics") or {}).items():
                    if str(k).strip().casefold() == target_fold:
                        expr_s = str(expr or "").strip()
                        if re.match(r"^(?:CAST\s*\(\s*NULL\b|NULL\b)", expr_s, re.I):
                            desc = str((data.get("descriptions") or {}).get(k) or "").strip()
                            if desc:
                                return f"Target metric '{metric_name}' is a deployed NULL placeholder ({desc})."
                            return f"Target metric '{metric_name}' is a deployed NULL placeholder and is not a measurement."
                        return None
    except Exception:
        pass
    return None


def resolve_deployed_placeholder_reason(
    project_id: Optional[str],
    view_name: Optional[str],
    metric_name: str,
    *,
    platform: str = "snowflake",
    config: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Return a non-empty reason if ``metric_name`` is deployed as a CAST(NULL AS ...) placeholder."""
    if not view_name or not metric_name:
        return None
    try:
        from semabridge.governance.drift.adapters.registry import get_adapter

        adapter = get_adapter(str(platform or "snowflake").lower(), mode="live")
        ddl = None
        if config:
            try:
                ddl = adapter.fetch_definition_text(view_name, connection_config=config)
            except Exception:
                ddl = None
        if not ddl and project_id:
            from semabridge.ai.project_connection import resolve_project_warehouse_config

            wh_cfg = resolve_project_warehouse_config(project_id, connector=str(platform or "SNOWFLAKE").upper())
            if wh_cfg:
                ddl = adapter.fetch_definition_text(view_name, connection_config=wh_cfg)
        if not ddl:
            return None
        vdef = adapter.parse_definition(ddl, view_name=view_name)
        target_fold = str(metric_name).strip().casefold()
        for obj in getattr(vdef, "objects", []) or []:
            if getattr(obj, "kind", None) != "METRIC":
                continue
            if str(getattr(obj, "name", "") or "").strip().casefold() != target_fold:
                continue
            expr = str(getattr(obj, "expression", "") or "").strip()
            if re.match(r"^(?:CAST\s*\(\s*NULL\b|NULL\b)", expr, re.I):
                cmt = str(getattr(obj, "comment", None) or getattr(obj, "description", None) or "").strip()
                if cmt:
                    return f"Target metric '{metric_name}' is a deployed NULL placeholder ({cmt})."
                return f"Target metric '{metric_name}' is a deployed NULL placeholder and is not a measurement."
            return None
    except Exception as exc:
        raise RuntimeError(
            f"Failed resolving deployed placeholder reason for '{view_name}.{metric_name}': {exc}"
        ) from exc
    return None


def classify_executed_value(
    platform: str,
    query_text: str,
    rows: List[Any],
    raw_value: Any,
    norm_value: Optional[Decimal],
    execution_ms: float,
    columns: List[str],
    *,
    view_is_empty: bool = False,
    empty_view_name: str = "",
    missing_required_dimensions: Optional[List[str]] = None,
    placeholder_reason: Optional[str] = None,
    project_id: Optional[str] = None,
    view_name: Optional[str] = None,
    metric_name: Optional[str] = None,
) -> EngineResult:
    """Classify an executed query result into SUCCESS or NO_VALUE with a specific reason."""
    if raw_value is None and not placeholder_reason and project_id and metric_name:
        placeholder_reason = resolve_stored_placeholder_reason(
            project_id, metric_name, view_name=view_name
        )
    if placeholder_reason:
        return EngineResult(
            platform=platform,
            query_text=query_text,
            status="NO_VALUE",
            value=None,
            raw_value=None,
            execution_ms=execution_ms,
            error=placeholder_reason,
            columns=columns,
            rows=[],
        )
    if view_is_empty:
        return EngineResult(
            platform=platform,
            query_text=query_text,
            status="NO_VALUE",
            value=None,
            raw_value=None,
            execution_ms=execution_ms,
            error=f"The view '{empty_view_name}' exists, but holds no rows.",
            columns=columns,
            rows=[],
        )
    if missing_required_dimensions:
        dims_str = ", ".join(str(d) for d in missing_required_dimensions)
        return EngineResult(
            platform=platform,
            query_text=query_text,
            status="NO_VALUE",
            value=None,
            raw_value=None,
            execution_ms=execution_ms,
            error=(
                f"{platform}: metric requires dimension(s) [{dims_str}] which are missing "
                "from the query context (not valid at aggregate grain)."
            ),
            columns=columns,
            rows=rows,
        )
    if norm_value is not None:
        return EngineResult(
            platform=platform,
            query_text=query_text,
            status="SUCCESS",
            value=norm_value,
            raw_value=raw_value,
            execution_ms=execution_ms,
            error=None,
            columns=columns,
            rows=rows,
        )
    if not rows:
        reason = f"{platform}: query executed but returned 0 rows."
    elif raw_value is None:
        reason = f"{platform}: query executed but returned NULL."
    else:
        reason = f"{platform}: query executed but returned non-numeric value ({raw_value!r})."
    return EngineResult(
        platform=platform,
        query_text=query_text,
        status="NO_VALUE",
        value=None,
        raw_value=raw_value,
        execution_ms=execution_ms,
        error=reason,
        columns=columns,
        rows=rows,
    )


class ParityEngineAdapter(ABC):
    """Abstract contract for engine-specific parity compilation and execution."""

    platform: str

    @abstractmethod
    def compile(
        self,
        view: str,
        metric: str,
        filters: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Compile the engine-specific query text for the metric and view."""
        ...

    @abstractmethod
    def run(
        self,
        project_id: str,
        view: str,
        metric: str,
        filters: Optional[Dict[str, Any]] = None,
        timeout: int = 60,
        owner_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        custom_query: Optional[str] = None,
    ) -> EngineResult:
        """Execute the metric query against the platform and return standardized EngineResult."""
        ...

    @abstractmethod
    def is_configured(
        self,
        project_id: str,
        owner_id: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        """Check if project has necessary credentials/pointers for this platform.
        
        Returns (True, '') if configured, or (False, reason) if not.
        """
        ...
