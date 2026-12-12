"""Pure SIR-native readiness, coverage, and conflict analysis engine."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from semabridge.advisor.formula_check import (
    compare_sir_formulas,
    extract_target_metric_entry,
    has_sir_formula_drift,
    not_comparable_detail,
)
from semabridge.advisor.sir_parts import (
    extract_sir_parts as _extract_sir_parts,
    match_column as _match_column,
    normalize_identifier,
    resolve_target_table as _resolve_target_table,
)
from semabridge.advisor.models import (
    ConflictItem,
    MeasureReadiness,
    MissingColumnDetail,
    ModelAssessment,
    TableReadiness,
    WorkspaceAssessment,
    WorkspaceSummary,
)
from semabridge.sir.drop_ledger import unresolved_metric_ids, unresolved_metric_names
from semabridge.sir.graph import SIRModel
from semabridge.sir.types import TableKind

_DAX_COL_REF_RE = re.compile(r"(?:'([^']+)'|([A-Za-z_][A-Za-z0-9_]*))\[([^\]]+)\]")


def normalize_expression(expr: str) -> str:
    return re.sub(r"\s+", " ", str(expr or "").strip()).upper()


def expected_target_view_name(model_name: str, database: str, schema: str) -> str:
    view = f"{normalize_identifier(model_name)}_SEMANTIC_VIEW"
    parts = [p.upper() for p in (database, schema, view) if p]
    return ".".join(parts)


def _extract_dax_refs(expression: str) -> List[Tuple[str, str]]:
    refs: List[Tuple[str, str]] = []
    seen: Set[Tuple[str, str]] = set()
    for q_tbl, b_tbl, col in _DAX_COL_REF_RE.findall(expression or ""):
        tbl = (q_tbl or b_tbl or "").strip()
        col_c = col.strip()
        if tbl and col_c and (tbl, col_c) not in seen:
            seen.add((tbl, col_c))
            refs.append((tbl, col_c))
    return refs


def _make_conflict_id(model_id: str, conflict_type: str, item: str) -> str:
    raw = f"{model_id}:{conflict_type}:{item}".encode("utf-8")
    return "cf-" + hashlib.sha1(raw).hexdigest()[:10]


def _optional_count(value: Any) -> Optional[int]:
    """Usage counts are optional: None means the source does not track usage (not zero usage)."""
    return None if value is None else int(value)


def _usage_score(views: Optional[int], users: Optional[int]) -> float:
    """Usage boosts priority only when tracked; untracked usage neither boosts nor penalises a model."""
    return (views or 0) * 1.0 + (users or 0) * 12.0


def _build_summary(models: List[ModelAssessment]) -> WorkspaceSummary:
    suggested = [m for m in models if m.suggested]
    sug_total = sum(m.total_measures for m in suggested)
    sug_synced = sum(m.deployed_measures for m in suggested)
    all_total = sum(m.total_measures for m in models)
    all_synced = sum(m.deployed_measures for m in models)
    blocked = [m for m in models if m.missing_tables or m.missing_columns]
    unused = [m for m in models if not m.suggested and m.views_window == 0]  # unknown (None) usage is never "unused"

    return WorkspaceSummary(
        suggested_total=sug_total,
        suggested_synced=sug_synced,
        suggested_pending=sug_total - sug_synced,
        suggested_pct=round((sug_synced / sug_total) * 100) if sug_total else 0,
        all_total=all_total,
        all_synced=all_synced,
        all_pending=all_total - all_synced,
        all_unused=len(unused),
        all_pct=round((all_synced / all_total) * 100) if all_total else 0,
        blocked_models=len(blocked),
        missing_tables_total=sum(len(m.missing_tables) for m in models),
        missing_columns_total=sum(len(m.missing_columns) for m in models),
        open_conflicts=sum(1 for m in models for c in m.conflicts if not c.resolved and c.type != "Not Comparable"),
        not_comparable_count=sum(1 for m in models for c in m.conflicts if not c.resolved and c.type == "Not Comparable"),
        usage_tracked=any(m.usage_tracked for m in models),
    )


def analyze_sir_workspace(
    *,
    assessment_id: str,
    source_platform: str,
    workspace_id: str,
    workspace_name: str,
    source_account_id: str,
    target_platform: str,
    target_database: str,
    target_schema: str,
    target_warehouse: Optional[str],
    target_account_id: str,
    usage_window_days: int,
    entries: List[Dict[str, Any]],
    target_schema_columns: Dict[str, Set[str]],
    target_objects: Set[str],
    deployed_metrics_by_model: Dict[str, Dict[str, str]],
    existing_projects: Dict[str, str],
    existing_deployed_fqns: Optional[Dict[str, str]] = None,
    deployed_table_aliases_by_model: Optional[Dict[str, Dict[str, str]]] = None,
    warnings: Optional[List[str]] = None,
) -> WorkspaceAssessment:
    """Analyze extracted SIRModels against live target schema and deployed state."""
    norm_table_map = {normalize_identifier(t): t for t in target_schema_columns}
    norm_col_sets = {
        t: {normalize_identifier(c) for c in cols}
        for t, cols in target_schema_columns.items()
    }
    norm_target_objs = {normalize_identifier(o): o for o in target_objects}

    parsed: List[Dict[str, Any]] = []
    cross_model_index: Dict[str, List[Tuple[str, str, str, Any]]] = defaultdict(list)

    for raw in entries:
        sir_model: Optional[SIRModel] = raw.get("sir_model")
        tables_map, table_kinds, metrics_list, visual_reqs = _extract_sir_parts(sir_model)
        m_id = str(raw.get("id") or (sir_model.model_id if sir_model else ""))
        m_name = str(raw.get("name") or (sir_model.name if sir_model else "Unnamed Model"))
        parsed.append({
            "raw": raw, "id": m_id, "name": m_name,
            "tables": tables_map, "table_kinds": table_kinds, "metrics": metrics_list, "visual_reqs": visual_reqs,
        })
        for msr in metrics_list:
            k = normalize_identifier(msr["name"])
            if k:
                cross_model_index[k].append((m_id, m_name, msr["expression"], msr.get("sir_metric")))

    assessments: List[ModelAssessment] = []

    for item in parsed:
        raw = item["raw"]
        m_id = item["id"]
        m_name = item["name"]
        tables_map: Dict[str, List[str]] = item["tables"]
        table_kinds: Dict[str, str] = item.get("table_kinds", {})
        metrics_list: List[Dict[str, Any]] = item["metrics"]
        col_reqs: Dict[Tuple[str, str], List[str]] = defaultdict(list, item["visual_reqs"])

        refs_by_metric: Dict[str, List[str]] = {}
        for msr in metrics_list:
            refs = _extract_dax_refs(msr["expression"])
            refs_by_metric[msr["name"]] = [f"{t}.{c}" for t, c in refs]
            for t_ref, c_ref in refs:
                col_reqs[(t_ref.lower(), c_ref.lower())].append(msr["name"])

        table_results: List[TableReadiness] = []
        missing_tables: List[str] = []
        missing_columns: List[MissingColumnDetail] = []

        alias_map = (
            (deployed_table_aliases_by_model or {}).get(m_name.lower())
            or (deployed_table_aliases_by_model or {}).get(m_id.lower())
            or {}
        )
        for tbl_name, cols in sorted(tables_map.items(), key=lambda x: x[0].lower()):
            t_kind = table_kinds.get(tbl_name, TableKind.PHYSICAL.value)
            if t_kind not in (TableKind.PHYSICAL.value, TableKind.SQL_QUERY.value):
                table_results.append(TableReadiness(
                    name=tbl_name, status="non_physical", table_kind=t_kind, column_count=len(cols),
                ))
                continue
            resolved_tgt, match_rule, ambig_cands = _resolve_target_table(
                tbl_name, target_schema_columns, norm_table_map, alias_map=alias_map
            )
            if not resolved_tgt:
                missing_tables.append(tbl_name)
                table_results.append(TableReadiness(
                    name=tbl_name,
                    table_kind=t_kind,
                    status="ambiguous" if match_rule == "ambiguous" else "missing",
                    match_rule="ambiguous" if match_rule == "ambiguous" else None,
                    ambiguous_candidates=ambig_cands,
                    column_count=len(cols),
                    missing_columns=list(cols),
                ))
                continue

            t_cols = target_schema_columns[resolved_tgt]
            n_cols = norm_col_sets[resolved_tgt]
            present_c: List[str] = []
            missing_c: List[str] = []
            for col in cols:
                if _match_column(col, t_cols, n_cols):
                    present_c.append(col)
                else:
                    missing_c.append(col)
                    reqs = col_reqs.get((tbl_name.lower(), col.lower()), [])
                    missing_columns.append(MissingColumnDetail(
                        table=tbl_name,
                        column=col,
                        required_by=reqs or [f"Table schema ({tbl_name})"],
                    ))

            table_results.append(TableReadiness(
                name=tbl_name,
                target_table=resolved_tgt,
                table_kind=t_kind,
                status="present",
                match_rule=match_rule,  # type: ignore[arg-type]
                column_count=len(cols),
                present_columns=present_c,
                missing_columns=missing_c,
            ))

        norm_m = normalize_identifier(m_name)
        fqn_map = existing_deployed_fqns or {}
        recorded_fqn = fqn_map.get(m_name.lower()) or fqn_map.get(m_id.lower()) or ""
        matched_obj = (
            norm_target_objs.get(f"{norm_m}_SEMANTIC_VIEW")
            or norm_target_objs.get(f"{norm_m}_SEMANTIC")
            or norm_target_objs.get(f"{norm_m}_METRIC_VIEW")
            or norm_target_objs.get(norm_m)
        )
        deployed_map = (
            deployed_metrics_by_model.get(m_name.lower())
            or deployed_metrics_by_model.get(m_id.lower())
            or {}
        )
        target_exists = bool(recorded_fqn or matched_obj or deployed_map)
        fqn = (
            recorded_fqn
            or (
                f"{target_database.upper()}.{target_schema.upper()}.{matched_obj}"
                if matched_obj and target_database and target_schema
                else expected_target_view_name(m_name, target_database, target_schema)
            )
        )

        conflicts: List[ConflictItem] = []
        all_measures: List[MeasureReadiness] = []
        deployed_count = 0

        drop_ledger = raw.get("drop_ledger")
        unresolved_ids = unresolved_metric_ids(drop_ledger)
        unresolved_names = unresolved_metric_names(drop_ledger)
        for msr in metrics_list:
            m_norm = normalize_identifier(msr["name"])
            tgt_entry = deployed_map.get(m_norm)
            tgt_expr, tgt_sir_metric = extract_target_metric_entry(tgt_entry)
            is_deployable = bool(msr.get("is_deployable", True))
            in_drop_ledger = (
                msr.get("metric_id") in unresolved_ids
                or msr["name"] in unresolved_names
            )
            is_unresolved = in_drop_ledger or not is_deployable
            is_synced = (tgt_entry is not None) and not in_drop_ledger
            if is_synced:
                deployed_count += 1

            has_conflict = False
            comp_status = "comparable" if not is_unresolved else "not_comparable"
            if is_synced and comp_status == "comparable":
                cmp_res = compare_sir_formulas(
                    msr.get("sir_metric"), tgt_sir_metric, msr["expression"], tgt_expr, normalize_expression
                )
                if cmp_res == "not_comparable":
                    comp_status = "not_comparable"
                    conflicts.append(ConflictItem(
                        id=_make_conflict_id(m_id, "Not Comparable", msr["name"]),
                        type="Not Comparable",
                        item=msr["name"],
                        detail=not_comparable_detail(tgt_sir_metric, msr.get("sir_metric"), tgt_expr),
                        source_expression=msr["expression"],
                        target_expression=tgt_expr,
                    ))
                elif cmp_res == "drift":
                    has_conflict = True
                    conflicts.append(ConflictItem(
                        id=_make_conflict_id(m_id, "Formula Drift", msr["name"]),
                        type="Formula Drift",
                        item=msr["name"],
                        detail="Deployed target metric SIR expression diverges from source SIR definition.",
                        source_expression=msr["expression"],
                        target_expression=tgt_expr,
                    ))

            # AST comparison when both SIRMetrics exist; normalize_expression only for string-only test fixtures.
            peers = [
                (pid, pname, pexpr)
                for pid, pname, pexpr, psir in cross_model_index.get(m_norm, [])
                if pid != m_id
                and has_sir_formula_drift(msr.get("sir_metric"), psir, msr["expression"], pexpr, normalize_expression)
            ]
            if peers:
                has_conflict = True
                peer_names = ", ".join(sorted({p[1] for p in peers})[:3])
                conflicts.append(ConflictItem(
                    id=_make_conflict_id(m_id, "Cross-Model Overlap", msr["name"]),
                    type="Cross-Model Overlap",
                    item=msr["name"],
                    detail=f"Also defined with different logic in: {peer_names}.",
                    source_expression=msr["expression"],
                    target_expression=peers[0][2],
                ))

            all_measures.append(MeasureReadiness(
                name=msr["name"],
                table=msr["table"],
                expression=msr["expression"],
                status="synced" if (is_synced and is_deployable) else "pending",
                target_expression=tgt_expr,
                has_conflict=has_conflict,
                comparison_status=comp_status,
                is_deployable=is_deployable,
                referenced_columns=refs_by_metric.get(msr["name"], []),
            ))

        total_m = len(all_measures)
        sync_pct = round((deployed_count / total_m) * 100) if total_m > 0 else (100 if target_exists else 0)
        views = _optional_count(raw.get("views_window"))
        users = _optional_count(raw.get("users_window"))
        # Unnormalized heuristic: users (audience breadth * 12) + views (query frequency * 1)
        # + measures (semantic complexity * 4) + tables (schema footprint * 2).
        priority_score = round(_usage_score(views, users) + (total_m * 4.0) + (len(tables_map) * 2.0), 2)
        existing_proj = existing_projects.get(m_name.lower()) or existing_projects.get(m_id.lower())
        blocked = bool(missing_tables or missing_columns or raw.get("definition_error"))

        assessments.append(ModelAssessment(
            id=m_id,
            name=m_name,
            priority_score=priority_score,
            views_window=views,
            users_window=users,
            usage_tracked=(views is not None or users is not None),
            last_viewed=str(raw.get("last_viewed") or "Unknown"),
            usage_source=str(raw.get("usage_source") or "sir_metadata"),
            total_measures=total_m,
            deployed_measures=deployed_count,
            sync_pct=sync_pct,
            all_measures=all_measures,
            tables=table_results,
            missing_tables=missing_tables,
            missing_columns=missing_columns,
            conflicts=conflicts,
            target_view_name=fqn,
            target_exists=target_exists,
            existing_project_id=existing_proj,
            ready_to_sync=not blocked,
            definition_error=raw.get("definition_error"),
        ))

    assessments.sort(key=lambda m: (-m.priority_score, m.name.lower()))
    cutoff = max(1, min(len(assessments), max(3, (len(assessments) * 6 + 9) // 10))) if assessments else 0
    for idx, m in enumerate(assessments, start=1):
        m.rank = idx
        m.suggested = idx <= cutoff

    return WorkspaceAssessment(
        assessment_id=assessment_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        source_platform=source_platform,
        workspace_id=workspace_id,
        workspace_name=workspace_name,
        source_account_id=source_account_id,
        target_platform=target_platform,
        target_database=target_database.upper(),
        target_schema=target_schema.upper(),
        target_warehouse=target_warehouse,
        target_account_id=target_account_id,
        usage_window_days=usage_window_days,
        target_tables_discovered=len(target_schema_columns),
        target_views_discovered=len(target_objects),
        warnings=list(warnings or []),
        usage_tracked=any(m.usage_tracked for m in assessments),
        summary=_build_summary(assessments),
        models=assessments,
    )

