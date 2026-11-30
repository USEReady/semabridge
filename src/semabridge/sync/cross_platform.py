"""Cross-Platform Deployment & Multi-Target Parity (Snowflake, Databricks, Fabric)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def preview_cross_platform_definitions(
    *,
    project_id: Optional[str] = None,
    domain: Optional[str] = None,
    metric: Optional[str] = None,
    targets: Optional[List[str]] = None,
    version_tag: str = "v1.0.0",
) -> Dict[str, Any]:
    """Generate platform-specific semantic definitions and flag gaps for Snowflake, Databricks, and Fabric."""
    from semabridge.ontology.store import ontology_store, project_key

    selected = [t.lower().strip() for t in (targets or ["snowflake", "databricks", "fabric"])]
    fed = ontology_store.get_federated_ontology()

    pkey = project_key(project_id) if project_id else None
    doms = [
        d for d in fed.domains.values()
        if (not domain or d.domain == domain)
        and (not pkey or project_key(getattr(d, "source_project_id", None)) == pkey or getattr(d, "source_project_id", None) == project_id)
    ]
    if not doms and project_id:
        try:
            doms = ontology_store.domains_for(project_id) or []
        except Exception:
            doms = []

    all_metrics = [m for d in doms for m in d.metrics]
    if metric:
        target_name = metric.strip().casefold()
        filtered = [
            m for m in all_metrics
            if m.name.casefold() == target_name
            or (getattr(m, "logical_name", None) or "").casefold() == target_name
            or (getattr(m, "label", None) or "").casefold() == target_name
        ]
        metrics = filtered if filtered else all_metrics
    else:
        metrics = all_metrics

    previews: Dict[str, Dict[str, Any]] = {}

    if "snowflake" in selected:
        lines = [f"-- Version: {version_tag} ({datetime.now(timezone.utc).isoformat()})"]
        gaps: List[str] = []
        for m in metrics:
            if not m.sql_expression:
                gaps.append(f"{m.name}: missing SQL expression")
                continue
            lines.append(f"  {m.name} AS {m.sql_expression} COMMENT = '{(m.description or '').replace(chr(39), '')}'")
        previews["snowflake"] = {
            "version_tag": version_tag,
            "metric_count": len(metrics),
            "gaps": gaps,
            "definition": "\n".join(lines),
        }

    if "databricks" in selected:
        lines = [f"-- Databricks Unity Catalog Metric View ({version_tag})"]
        gaps = []
        for m in metrics:
            if not m.sql_expression:
                gaps.append(f"{m.name}: requires SQL expression for Databricks Metric View")
                continue
            lines.append(f"  - name: {m.name}\n    expr: {m.sql_expression}")
        previews["databricks"] = {
            "version_tag": version_tag,
            "metric_count": len(metrics),
            "gaps": gaps,
            "definition": "\n".join(lines),
        }

    if "fabric" in selected:
        lines = [f"// Power BI / Fabric TMDL ({version_tag})"]
        gaps = []
        for m in metrics:
            if not m.dax_expression:
                gaps.append(f"{m.name}: missing DAX expression")
                continue
            lines.append(f"measure '{m.name}' = {m.dax_expression}")
        previews["fabric"] = {
            "version_tag": version_tag,
            "metric_count": len(metrics),
            "gaps": gaps,
            "definition": "\n".join(lines),
        }

    return {
        "project_id": project_id,
        "domain": domain,
        "metric": metric,
        "version_tag": version_tag,
        "targets": selected,
        "metrics": [
            {
                "name": m.name,
                "label": getattr(m, "label", m.name) or m.name,
                "sql_expression": m.sql_expression,
                "dax_expression": getattr(m, "dax_expression", None),
                "concept": getattr(m, "concept", None),
            }
            for m in all_metrics
        ],
        "previews": previews,
    }


def check_cross_platform_parity(
    *,
    metric_name: Optional[str] = None,
    engines: Optional[List[str]] = None,
    project_id: Optional[str] = None,
    view: Optional[str] = None,
    tolerance_pct: Optional[float] = None,
    mode: str = "live",
    filters: Optional[Dict[str, Any]] = None,
    owner_id: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
    sql_snowflake: Optional[str] = None,
    sql_databricks: Optional[str] = None,
    snowflake_account_id: Optional[str] = None,
    databricks_account_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Run metric query across configured engine targets and compare results via bi_truth_comparison."""
    from semabridge.ai.bi_truth_comparison import (
        DEFAULT_FLOOR,
        DEFAULT_TOLERANCE_PCT,
        Verdict,
        compare_metric_execution,
    )
    from semabridge.sync.parity_engines import EngineResult, get_engine_adapter

    # 1. Resolve tolerance
    eff_tol = tolerance_pct
    if eff_tol is None and config and "tolerance_pct" in config:
        try:
            eff_tol = float(config["tolerance_pct"])
        except (ValueError, TypeError):
            pass
    if eff_tol is None:
        eff_tol = DEFAULT_TOLERANCE_PCT

    target_engines = [e.lower().strip() for e in (engines or ["snowflake", "databricks"])]

    sf_sql = (sql_snowflake or "").strip().rstrip(";")
    db_sql = ((sql_databricks or sql_snowflake) or "").strip().rstrip(";")

    if not metric_name and not sf_sql and not db_sql:
        return {
            "parity_passed": False,
            "verdict": Verdict.NOT_COMPARABLE.value,
            "status": "not compared",
            "mode": mode,
            "metric_name": "",
            "tolerance_pct": eff_tol,
            "compared_count": 0,
            "error": "No metric or SQL statement provided. Please select a metric or enter a query.",
            "results": [],
            "snowflake": {
                "success": False,
                "target": "SNOWFLAKE",
                "error": "No query or metric provided",
                "rows": [],
                "row_count": 0,
            },
            "databricks": {
                "success": False,
                "target": "DATABRICKS",
                "error": "No query or metric provided",
                "rows": [],
                "row_count": 0,
            },
        }

    # 2. Execute on each engine through its adapter
    results: List[EngineResult] = []
    for eng in target_engines:
        adapter = get_engine_adapter(eng, mode=mode)
        if not adapter:
            results.append(
                EngineResult(
                    platform=eng,
                    query_text="",
                    status="NOT_CONFIGURED",
                    error=f"Unsupported parity engine: {eng}",
                )
            )
            continue

        custom_q = None
        if eng == "snowflake" and sf_sql:
            custom_q = sf_sql
        elif eng == "databricks" and db_sql:
            custom_q = db_sql

        eng_res = adapter.run(
            project_id=project_id or "",
            view=view or "",
            metric=metric_name or "metric",
            filters=filters,
            owner_id=owner_id,
            config=config,
            custom_query=custom_q,
        )
        results.append(eng_res)

    # 3. Compare successful results pairwise via bi_truth_comparison
    successful = [r for r in results if r.status == "SUCCESS" and r.value is not None]
    compared_count = len(successful)
    diverging: List[str] = []

    if compared_count < 2:
        verdict = Verdict.NOT_COMPARABLE.value
        is_pass = False
        status_str = "not compared"
    else:
        all_passed = True
        for i in range(len(successful)):
            for j in range(i + 1, len(successful)):
                r1, r2 = successful[i], successful[j]
                cmp_res = compare_metric_execution(
                    source_val=r1.raw_value,
                    target_val=r2.raw_value,
                    tolerance_pct=eff_tol,
                    floor=DEFAULT_FLOOR,
                )
                if cmp_res.verdict != Verdict.PASS:
                    all_passed = False
                    diverging.append(f"{r1.platform} vs {r2.platform}: {cmp_res.reason}")

        if all_passed:
            verdict = Verdict.PASS.value
            is_pass = True
            status_str = "passed"
        else:
            verdict = Verdict.FAIL.value
            is_pass = False
            status_str = "failed"

    # 4. Standardized legacy dicts for backward compatibility with frontend
    def _to_legacy_dict(eng_name: str) -> Dict[str, Any]:
        match = next((r for r in results if r.platform == eng_name), None)
        if not match:
            return {
                "success": False,
                "target": eng_name.upper(),
                "error": f"{eng_name} was not executed",
                "rows": [],
                "row_count": 0,
            }
        return {
            "success": match.status == "SUCCESS",
            "target": eng_name.upper(),
            "columns": match.columns,
            "rows": match.rows,
            "row_count": len(match.rows),
            "error": match.error,
        }

    res_dict: Dict[str, Any] = {
        "parity_passed": is_pass,
        "verdict": verdict,
        "status": status_str,
        "mode": mode,
        "metric_name": metric_name or "",
        "tolerance_pct": eff_tol,
        "compared_count": compared_count,
        "results": [r.to_dict() for r in results],
        "diverging_pairs": diverging,
        "snowflake": _to_legacy_dict("snowflake"),
        "databricks": _to_legacy_dict("databricks"),
        "fabric": _to_legacy_dict("fabric"),
    }

    errors = [r.error for r in results if r.error]
    if errors and not is_pass:
        res_dict["error"] = "; ".join(errors)

    return res_dict

