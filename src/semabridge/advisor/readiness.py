"""Pure workspace readiness, measure coverage, and conflict analysis engine."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from semabridge.advisor.models import (
    ConflictItem,
    MeasureReadiness,
    MissingColumnDetail,
    ModelAssessment,
    TableReadiness,
    WorkspaceAssessment,
    WorkspaceSummary,
)

_DAX_COL_REF_RE = re.compile(r"(?:'([^']+)'|([A-Za-z_][A-Za-z0-9_]*))\[([^\]]+)\]")
_AUTO_TABLE_PREFIXES = ("datetabletemplate_", "localdatetable_")
_INTERNAL_COL_PREFIXES = ("rownumber-", "rownumber_")


def normalize_identifier(name: str) -> str:
    """Normalize a BI or SQL identifier for fuzzy cross-platform matching."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(name or "").strip())
    return cleaned.strip("_").upper()


def normalize_expression(expr: str) -> str:
    """Collapse whitespace and case for lightweight formula drift comparison."""
    return re.sub(r"\s+", " ", str(expr or "").strip()).upper()


def expected_semantic_view_name(model_name: str, database: str, schema: str) -> str:
    """Build the canonical Snowflake Semantic View FQN for a Fabric model."""
    view = f"{normalize_identifier(model_name)}_SEMANTIC_VIEW"
    return f"{database.upper()}.{schema.upper()}.{view}"


def _extract_dax_column_refs(expression: str) -> List[Tuple[str, str]]:
    refs: List[Tuple[str, str]] = []
    seen: Set[Tuple[str, str]] = set()
    for quoted_tbl, bare_tbl, col in _DAX_COL_REF_RE.findall(expression or ""):
        tbl = (quoted_tbl or bare_tbl or "").strip()
        col_clean = col.strip()
        if tbl and col_clean and (tbl, col_clean) not in seen:
            seen.add((tbl, col_clean))
            refs.append((tbl, col_clean))
    return refs


def parse_tmsl_definition(definition: Dict[str, Any]) -> Tuple[Dict[str, List[str]], List[Dict[str, str]]]:
    """Extract (tables -> columns, all measures) from a Fabric TMSL definition."""
    model = definition.get("model") if isinstance(definition.get("model"), dict) else definition
    raw_tables = model.get("tables") if isinstance(model, dict) else []
    if not isinstance(raw_tables, list):
        raw_tables = []

    tables: Dict[str, List[str]] = {}
    measures: List[Dict[str, str]] = []

    for tbl in raw_tables:
        if not isinstance(tbl, dict):
            continue
        t_name = str(tbl.get("name") or "").strip()
        if not t_name:
            continue
        if t_name.lower().startswith(_AUTO_TABLE_PREFIXES):
            continue
        if tbl.get("isHidden") and t_name.lower().startswith("localdate"):
            continue

        cols: List[str] = []
        for col in tbl.get("columns") or []:
            if not isinstance(col, dict):
                continue
            c_name = str(col.get("name") or "").strip()
            if not c_name or c_name.lower().startswith(_INTERNAL_COL_PREFIXES):
                continue
            if str(col.get("type") or "").lower() == "rownumber":
                continue
            # Calculated columns are computed in DAX/SQL, not required physically in source
            if str(col.get("type") or "").lower() == "calculated":
                continue
            cols.append(c_name)
        tables[t_name] = cols

        for msr in tbl.get("measures") or []:
            if not isinstance(msr, dict):
                continue
            m_name = str(msr.get("name") or "").strip()
            if not m_name:
                continue
            raw_expr = msr.get("expression") or ""
            expr_str = "\n".join(raw_expr) if isinstance(raw_expr, list) else str(raw_expr)
            measures.append({
                "name": m_name,
                "table": t_name,
                "expression": expr_str.strip(),
            })

    return tables, measures


def parse_semantic_view_metrics(ddl: str) -> Dict[str, str]:
    """Extract metric_name -> expression pairs from Snowflake Semantic View DDL."""
    if not ddl:
        return {}
    metrics: Dict[str, str] = {}
    match = re.search(r"\bMETRICS\s*\((.*)\)", ddl, flags=re.IGNORECASE | re.DOTALL)
    body = match.group(1) if match else ddl
    for m in re.finditer(
        r"(?:[A-Za-z0-9_\"']+\.)?\"?([A-Za-z0-9_]+)\"?\s+AS\s+([^,\n]+)",
        body,
        flags=re.IGNORECASE,
    ):
        name = m.group(1).strip()
        expr = m.group(2).strip().rstrip(")")
        if name:
            metrics[normalize_identifier(name)] = expr
    return metrics


def _make_conflict_id(model_id: str, conflict_type: str, item: str) -> str:
    raw = f"{model_id}:{conflict_type}:{item}".encode("utf-8")
    return "cf-" + hashlib.sha1(raw).hexdigest()[:10]


def _resolve_target_table(
    table_name: str,
    target_schema_columns: Dict[str, Set[str]],
    normalized_table_map: Dict[str, str],
) -> Optional[str]:
    upper = table_name.upper()
    if upper in target_schema_columns:
        return upper
    norm = normalize_identifier(table_name)
    return normalized_table_map.get(norm)


def _match_column(col_name: str, target_cols: Set[str], norm_target_cols: Set[str]) -> bool:
    return col_name.upper() in target_cols or normalize_identifier(col_name) in norm_target_cols


def _match_deployed_view(
    model_name: str,
    target_views: Dict[str, Dict[str, str]],
) -> Tuple[Optional[str], Dict[str, str]]:
    norm_model = normalize_identifier(model_name)
    candidates = [
        f"{norm_model}_SEMANTIC_VIEW",
        norm_model,
    ]
    for cand in candidates:
        if cand in target_views:
            return cand, target_views[cand]
    for view_name, metrics in target_views.items():
        norm_view = normalize_identifier(view_name)
        if norm_view == f"{norm_model}_SEMANTIC_VIEW" or norm_view == norm_model:
            return view_name, metrics
    return None, {}


def analyze_workspace(
    *,
    assessment_id: str,
    source_platform: str,
    workspace_id: str,
    workspace_name: str,
    target_platform: str,
    target_database: str,
    target_schema: str,
    target_warehouse: Optional[str],
    usage_window_days: int,
    raw_models: List[Dict[str, Any]],
    target_schema_columns: Dict[str, Set[str]],
    target_views: Dict[str, Dict[str, str]],
    existing_projects: Dict[str, str],
    warnings: Optional[List[str]] = None,
) -> WorkspaceAssessment:
    """Compute full priority ranking, table/column gaps, all measures, and conflicts."""
    normalized_table_map: Dict[str, str] = {
        normalize_identifier(t): t for t in target_schema_columns
    }
    normalized_col_sets: Dict[str, Set[str]] = {
        t: {normalize_identifier(c) for c in cols}
        for t, cols in target_schema_columns.items()
    }

    # First pass: parse definitions and collect cross-model measure index
    parsed_entries: List[Dict[str, Any]] = []
    cross_model_measures: Dict[str, List[Tuple[str, str, str]]] = defaultdict(list)

    for raw in raw_models:
        m_id = str(raw.get("id") or "")
        m_name = str(raw.get("name") or "Unnamed Model")
        definition = raw.get("definition") or {}
        tables_map, measures_list = parse_tmsl_definition(definition)
        parsed_entries.append({
            "raw": raw,
            "id": m_id,
            "name": m_name,
            "tables": tables_map,
            "measures": measures_list,
        })
        for msr in measures_list:
            key = normalize_identifier(msr["name"])
            if key:
                cross_model_measures[key].append((m_id, m_name, msr["expression"]))

    assessments: List[ModelAssessment] = []

    for entry in parsed_entries:
        raw = entry["raw"]
        m_id = entry["id"]
        m_name = entry["name"]
        tables_map: Dict[str, List[str]] = entry["tables"]
        measures_list: List[Dict[str, str]] = entry["measures"]

        # Track which measures reference each Table.Column
        col_requirers: Dict[Tuple[str, str], List[str]] = defaultdict(list)
        measure_refs_map: Dict[str, List[str]] = {}
        for msr in measures_list:
            refs = _extract_dax_column_refs(msr["expression"])
            measure_refs_map[msr["name"]] = [f"{t}.{c}" for t, c in refs]
            for tbl_ref, col_ref in refs:
                col_requirers[(tbl_ref.lower(), col_ref.lower())].append(msr["name"])
                # Ensure referenced table appears in table readiness even if minimal definition
                if tbl_ref not in tables_map and not tbl_ref.lower().startswith(_AUTO_TABLE_PREFIXES):
                    matched_key = next((k for k in tables_map if k.lower() == tbl_ref.lower()), None)
                    if matched_key is None:
                        tables_map[tbl_ref] = [col_ref]
                    elif col_ref not in tables_map[matched_key]:
                        tables_map[matched_key].append(col_ref)

        table_results: List[TableReadiness] = []
        missing_tables: List[str] = []
        missing_columns: List[MissingColumnDetail] = []

        for tbl_name, cols in sorted(tables_map.items(), key=lambda x: x[0].lower()):
            resolved_target = _resolve_target_table(
                tbl_name, target_schema_columns, normalized_table_map
            )
            if not resolved_target:
                missing_tables.append(tbl_name)
                table_results.append(TableReadiness(
                    name=tbl_name,
                    target_table=None,
                    status="missing",
                    column_count=len(cols),
                    present_columns=[],
                    missing_columns=list(cols),
                ))
                continue

            target_cols = target_schema_columns[resolved_target]
            norm_cols = normalized_col_sets[resolved_target]
            present_c: List[str] = []
            missing_c: List[str] = []
            for col_name in cols:
                if _match_column(col_name, target_cols, norm_cols):
                    present_c.append(col_name)
                else:
                    missing_c.append(col_name)
                    reqs = col_requirers.get((tbl_name.lower(), col_name.lower()), [])
                    missing_columns.append(MissingColumnDetail(
                        table=tbl_name,
                        column=col_name,
                        required_by=reqs or [f"Table schema ({tbl_name})"],
                    ))

            table_results.append(TableReadiness(
                name=tbl_name,
                target_table=resolved_target,
                status="present",
                column_count=len(cols),
                present_columns=present_c,
                missing_columns=missing_c,
            ))

        # Match deployed target Semantic View & compute EVERY measure's sync state
        matched_view_name, deployed_metric_map = _match_deployed_view(m_name, target_views)
        target_exists = matched_view_name is not None
        fqn = (
            f"{target_database.upper()}.{target_schema.upper()}.{matched_view_name}"
            if matched_view_name
            else expected_semantic_view_name(m_name, target_database, target_schema)
        )

        conflicts: List[ConflictItem] = []
        all_measures: List[MeasureReadiness] = []
        deployed_count = 0

        for msr in measures_list:
            m_norm = normalize_identifier(msr["name"])
            target_expr = deployed_metric_map.get(m_norm)
            is_synced = target_expr is not None
            if is_synced:
                deployed_count += 1

            has_conflict = False
            # Formula Drift check when target expression exists and differs structurally
            if is_synced and target_expr and msr["expression"]:
                src_norm = normalize_expression(msr["expression"])
                tgt_norm = normalize_expression(target_expr)
                # Flag drift when target expression is non-empty and not a direct match
                if tgt_norm and src_norm != tgt_norm and len(tgt_norm) > 3:
                    # Only flag if key aggregation / column tokens diverge (normalize common DAX<->SQL idioms)
                    src_canon = (
                        src_norm
                        .replace("DISTINCTCOUNT", "COUNT DISTINCT")
                        .replace("AVERAGE", "AVG")
                    )
                    src_tokens = set(re.findall(r"[A-Z0-9_]+", src_canon)) - {"DIVIDE", "CALCULATE"}
                    tgt_tokens = set(re.findall(r"[A-Z0-9_]+", tgt_norm)) - {"NULLIF", "0", "CASE", "WHEN", "THEN", "ELSE", "END"}
                    overlap = len(src_tokens & tgt_tokens) / max(len(src_tokens | tgt_tokens), 1)
                    if overlap < 0.45:
                        has_conflict = True
                        conflicts.append(ConflictItem(
                            id=_make_conflict_id(m_id, "Formula Drift", msr["name"]),
                            type="Formula Drift",
                            item=msr["name"],
                            detail=f"Target view '{matched_view_name}' defines a different expression than Fabric.",
                            source_expression=msr["expression"],
                            target_expression=target_expr,
                        ))

            # Cross-model overlap check across workspace models
            peers = [
                (pid, pname, pexpr)
                for pid, pname, pexpr in cross_model_measures.get(m_norm, [])
                if pid != m_id and normalize_expression(pexpr) != normalize_expression(msr["expression"])
            ]
            if peers:
                has_conflict = True
                peer_names = ", ".join(sorted({p[1] for p in peers})[:3])
                conflicts.append(ConflictItem(
                    id=_make_conflict_id(m_id, "Cross-Model Overlap", msr["name"]),
                    type="Cross-Model Overlap",
                    item=msr["name"],
                    detail=f"Also defined with different DAX logic in: {peer_names}.",
                    source_expression=msr["expression"],
                    target_expression=peers[0][2],
                ))

            all_measures.append(MeasureReadiness(
                name=msr["name"],
                table=msr["table"],
                expression=msr["expression"],
                status="synced" if is_synced else "pending",
                target_expression=target_expr,
                has_conflict=has_conflict,
                referenced_columns=measure_refs_map.get(msr["name"], []),
            ))

        total_m = len(all_measures)
        if total_m > 0:
            sync_pct = round((deployed_count / total_m) * 100)
        elif target_exists:
            sync_pct = 100
        else:
            sync_pct = 0

        views = int(raw.get("views_window") or 0)
        users = int(raw.get("users_window") or 0)
        usage_source = str(raw.get("usage_source") or "metadata_heuristic")
        last_viewed = str(raw.get("last_viewed") or "Unknown")

        # Priority score combines real usage (when available) + model business richness
        priority_score = round(
            (views * 1.0) + (users * 12.0) + (total_m * 4.0) + (len(tables_map) * 2.0),
            2,
        )

        existing_proj = (
            existing_projects.get(m_name.lower())
            or existing_projects.get(m_id.lower())
        )
        blocked = bool(missing_tables or missing_columns or raw.get("definition_error"))

        assessments.append(ModelAssessment(
            id=m_id,
            name=m_name,
            suggested=False,
            rank=1,
            priority_score=priority_score,
            views_window=views,
            users_window=users,
            last_viewed=last_viewed,
            usage_source=usage_source,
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

    # Rank models descending by priority_score, then name
    assessments.sort(key=lambda m: (-m.priority_score, m.name.lower()))
    suggested_cutoff = max(1, min(len(assessments), max(3, (len(assessments) * 6 + 9) // 10))) if assessments else 0

    for idx, m in enumerate(assessments, start=1):
        m.rank = idx
        m.suggested = idx <= suggested_cutoff and (m.views_window > 0 or m.total_measures > 0 or len(m.tables) > 0)

    summary = _build_summary(assessments)

    return WorkspaceAssessment(
        assessment_id=assessment_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        source_platform=source_platform,
        workspace_id=workspace_id,
        workspace_name=workspace_name,
        target_platform=target_platform,
        target_database=target_database.upper(),
        target_schema=target_schema.upper(),
        target_warehouse=target_warehouse,
        usage_window_days=usage_window_days,
        target_tables_discovered=len(target_schema_columns),
        target_views_discovered=len(target_views),
        warnings=list(warnings or []),
        summary=summary,
        models=assessments,
    )


def _build_summary(models: List[ModelAssessment]) -> WorkspaceSummary:
    suggested = [m for m in models if m.suggested]
    sug_synced = [m for m in suggested if m.sync_pct > 0 or m.target_exists]
    all_synced = [m for m in models if m.sync_pct > 0 or m.target_exists]
    blocked = [m for m in models if m.missing_tables or m.missing_columns]
    unused = [m for m in models if not m.suggested and m.views_window == 0]

    return WorkspaceSummary(
        suggested_total=len(suggested),
        suggested_synced=len(sug_synced),
        suggested_pending=len(suggested) - len(sug_synced),
        suggested_pct=round((len(sug_synced) / len(suggested)) * 100) if suggested else 0,
        all_total=len(models),
        all_synced=len(all_synced),
        all_pending=len(models) - len(all_synced),
        all_unused=len(unused),
        all_pct=round((len(all_synced) / len(models)) * 100) if models else 0,
        blocked_models=len(blocked),
        missing_tables_total=sum(len(m.missing_tables) for m in models),
        missing_columns_total=sum(len(m.missing_columns) for m in models),
        open_conflicts=sum(1 for m in models for c in m.conflicts if not c.resolved),
    )

