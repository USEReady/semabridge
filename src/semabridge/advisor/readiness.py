"""Pure SIR-native readiness, coverage, and conflict analysis engine."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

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

_DAX_COL_REF_RE = re.compile(r"(?:'([^']+)'|([A-Za-z_][A-Za-z0-9_]*))\[([^\]]+)\]")


def normalize_identifier(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(name or "").strip())
    return cleaned.strip("_").upper()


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


def _resolve_target_table(
    table_name: str,
    target_columns: Dict[str, Set[str]],
    norm_table_map: Dict[str, str],
) -> Tuple[Optional[str], str, List[str]]:
    upper = table_name.upper()
    if upper in target_columns:
        return upper, "exact", []
    norm = normalize_identifier(table_name)
    if norm in norm_table_map:
        return norm_table_map[norm], "normalised", []
    suffix_matches = sorted(t for t in target_columns if normalize_identifier(t).endswith(f"_{norm}"))
    if len(suffix_matches) == 1:
        return suffix_matches[0], "suffix", []
    if len(suffix_matches) > 1:
        return None, "ambiguous", suffix_matches
    return None, "missing", []


def _match_column(col_name: str, target_cols: Set[str], norm_cols: Set[str]) -> bool:
    return col_name.upper() in target_cols or normalize_identifier(col_name) in norm_cols


def _extract_sir_parts(
    sir_model: Optional[SIRModel],
) -> Tuple[Dict[str, List[str]], List[Dict[str, Any]], Dict[Tuple[str, str], List[str]]]:
    """Extract (tables->cols, metrics, visual_col_requirers) from a canonical SIRModel."""
    tables: Dict[str, List[str]] = {}
    metrics: List[Dict[str, Any]] = []
    visual_reqs: Dict[Tuple[str, str], List[str]] = defaultdict(list)

    if sir_model is None:
        return tables, metrics, visual_reqs

    id_to_name = {t.table_id: t.source_name for t in sir_model.tables}
    for tbl in sir_model.tables:
        cols = [c.source_name for c in tbl.columns if c.source_name]
        tables[tbl.source_name] = cols

    for msr in sir_model.metrics:
        metrics.append({
            "metric_id": msr.metric_id,
            "name": msr.source_name,
            "table": id_to_name.get(msr.home_table_id, msr.home_table_id),
            "expression": msr.source_formula or "",
            "is_deployable": msr.is_deployable,
        })

    for vb in sir_model.visual_bindings:
        v_label = f"Report visual: {vb.page_name or vb.visual_id}"
        for vf in vb.fields:
            if vf.table_id and vf.column_id:
                t_name = id_to_name.get(vf.table_id, vf.table_id)
                visual_reqs[(t_name.lower(), vf.column_id.lower())].append(v_label)

    return tables, metrics, visual_reqs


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
        open_conflicts=sum(1 for m in models for c in m.conflicts if not c.resolved),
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
    cross_model_index: Dict[str, List[Tuple[str, str, str]]] = defaultdict(list)

    for raw in entries:
        sir_model: Optional[SIRModel] = raw.get("sir_model")
        tables_map, metrics_list, visual_reqs = _extract_sir_parts(sir_model)
        m_id = str(raw.get("id") or (sir_model.model_id if sir_model else ""))
        m_name = str(raw.get("name") or (sir_model.name if sir_model else "Unnamed Model"))
        parsed.append({
            "raw": raw,
            "id": m_id,
            "name": m_name,
            "tables": tables_map,
            "metrics": metrics_list,
            "visual_reqs": visual_reqs,
        })
        for msr in metrics_list:
            k = normalize_identifier(msr["name"])
            if k:
                cross_model_index[k].append((m_id, m_name, msr["expression"]))

    assessments: List[ModelAssessment] = []

    for item in parsed:
        raw = item["raw"]
        m_id = item["id"]
        m_name = item["name"]
        tables_map: Dict[str, List[str]] = item["tables"]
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

        for tbl_name, cols in sorted(tables_map.items(), key=lambda x: x[0].lower()):
            resolved_tgt, match_rule, ambig_cands = _resolve_target_table(tbl_name, target_schema_columns, norm_table_map)
            if not resolved_tgt:
                missing_tables.append(tbl_name)
                table_results.append(TableReadiness(
                    name=tbl_name,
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
                status="present",
                match_rule=match_rule,  # type: ignore[arg-type]
                column_count=len(cols),
                present_columns=present_c,
                missing_columns=missing_c,
            ))

        norm_m = normalize_identifier(m_name)
        matched_obj = norm_target_objs.get(f"{norm_m}_SEMANTIC_VIEW") or norm_target_objs.get(norm_m)
        deployed_map = (
            deployed_metrics_by_model.get(m_name.lower())
            or deployed_metrics_by_model.get(m_id.lower())
            or {}
        )
        target_exists = bool(matched_obj or deployed_map)
        fqn = (
            f"{target_database.upper()}.{target_schema.upper()}.{matched_obj}"
            if matched_obj and target_database and target_schema
            else expected_target_view_name(m_name, target_database, target_schema)
        )

        conflicts: List[ConflictItem] = []
        all_measures: List[MeasureReadiness] = []
        deployed_count = 0

        drop_ledger = raw.get("drop_ledger")
        unresolved_ids = unresolved_metric_ids(drop_ledger)
        unresolved_names = unresolved_metric_names(drop_ledger)
        for msr in metrics_list:
            m_norm = normalize_identifier(msr["name"])
            tgt_expr = deployed_map.get(m_norm)
            is_deployable = bool(msr.get("is_deployable", True))
            is_unresolved = (
                msr.get("metric_id") in unresolved_ids
                or msr["name"] in unresolved_names
                or not is_deployable
            )
            is_synced = (tgt_expr is not None) and not is_unresolved
            if is_synced:
                deployed_count += 1

            has_conflict = False
            if is_synced and tgt_expr and msr["expression"]:
                if normalize_expression(msr["expression"]) != normalize_expression(tgt_expr):
                    src_tok = set(re.findall(r"[A-Z0-9_]+", normalize_expression(msr["expression"])))
                    tgt_tok = set(re.findall(r"[A-Z0-9_]+", normalize_expression(tgt_expr)))
                    overlap = len(src_tok & tgt_tok) / max(len(src_tok | tgt_tok), 1)
                    if overlap < 0.45:
                        has_conflict = True
                        conflicts.append(ConflictItem(
                            id=_make_conflict_id(m_id, "Formula Drift", msr["name"]),
                            type="Formula Drift",
                            item=msr["name"],
                            detail="Deployed target metric formula diverges from source SIR definition.",
                            source_expression=msr["expression"],
                            target_expression=tgt_expr,
                        ))

            peers = [
                (pid, pname, pexpr)
                for pid, pname, pexpr in cross_model_index.get(m_norm, [])
                if pid != m_id and normalize_expression(pexpr) != normalize_expression(msr["expression"])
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
                is_deployable=is_deployable,
                referenced_columns=refs_by_metric.get(msr["name"], []),
            ))

        total_m = len(all_measures)
        sync_pct = round((deployed_count / total_m) * 100) if total_m > 0 else (100 if target_exists else 0)
        views = _optional_count(raw.get("views_window"))
        users = _optional_count(raw.get("users_window"))
        priority_score = round(_usage_score(views, users) + (total_m * 4.0) + (len(tables_map) * 2.0), 2)
        existing_proj = existing_projects.get(m_name.lower()) or existing_projects.get(m_id.lower())
        blocked = bool(missing_tables or missing_columns or raw.get("definition_error"))

        assessments.append(ModelAssessment(
            id=m_id,
            name=m_name,
            priority_score=priority_score,
            views_window=views,
            users_window=users,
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
        m.suggested = idx <= cutoff and (bool(m.views_window) or m.total_measures > 0 or len(m.tables) > 0)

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
        summary=_build_summary(assessments),
        models=assessments,
    )

