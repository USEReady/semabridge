"""Exact-AST Blast Radius Simulator (Zero Regex Guessing).

Traverses typed SIR column, table, join, and metric lineage directly + transitively
and reports every downstream consumer:
1. Direct & transitive SIR metrics
2. BI report pages & visuals (Power BI visuals / Tableau worksheets)
3. Deployed AI agents (Databricks AI/BI Genie spaces & Snowflake Cortex Analyst views)
4. Approved BI-Truth benchmark questions
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from semabridge.sir import SIRModel, collect_lineage


@dataclass(frozen=True)
class ConsumerImpact:
    name: str
    consumer_type: str  # "metric" | "bi_visual" | "native_ai_agent" | "bi_truth"
    impact_level: str  # "direct" | "transitive"
    detail: str


@dataclass(frozen=True)
class BlastRadiusResult:
    target_object: str
    object_type: str  # "column" | "table" | "metric"
    change_type: str  # "drop" | "modify" | "rename"
    severity: str  # "safe" | "moderate" | "high" | "critical"
    impacted_consumers: Tuple[ConsumerImpact, ...] = field(default_factory=tuple)
    edges: Tuple[Dict[str, str], ...] = field(default_factory=tuple)


def simulate_blast_radius(
    model: SIRModel,
    *,
    object_type: str,
    target_id: str,
    table_id: Optional[str] = None,
    change_type: str = "drop",
    native_ai_agent: str = "",
    deployed_view_fqn: str = "",
    truth_cases: Sequence[Mapping[str, Any]] = (),
) -> BlastRadiusResult:
    otype = object_type.strip().lower()
    tid_norm = target_id.strip().lower()
    tbl_norm = (table_id or "").strip().lower()

    direct_metrics: Set[str] = set()
    downstream_adj: Dict[str, List[str]] = {}
    edges: List[Dict[str, str]] = []
    impacts: List[ConsumerImpact] = []

    metric_map = model.metric_map()
    for m in model.metrics:
        dep_metrics, dep_cols, dep_tables, _ = collect_lineage(m.expr)
        for up_m in dep_metrics:
            downstream_adj.setdefault(up_m, []).append(m.metric_id)

        if otype == "metric" and (m.metric_id.lower() == tid_norm or m.source_name.lower() == tid_norm):
            direct_metrics.add(m.metric_id)
        elif otype == "table" and (m.home_table_id.lower() == tid_norm or any(t.lower() == tid_norm for t in dep_tables)):
            direct_metrics.add(m.metric_id)
            edges.append({"from": target_id, "to": m.metric_id, "kind": "table_feeds_metric"})
        elif otype == "column":
            matched = any(
                c.lower() == tid_norm and (not tbl_norm or t.lower() == tbl_norm)
                for t, c in dep_cols
            )
            if matched:
                direct_metrics.add(m.metric_id)
                edges.append({"from": target_id, "to": m.metric_id, "kind": "column_feeds_metric"})

    all_impacted_metrics: Set[str] = set(direct_metrics)
    queue: deque[str] = deque(sorted(direct_metrics))
    while queue:
        cur = queue.popleft()
        m_obj = metric_map.get(cur)
        lvl = "direct" if cur in direct_metrics else "transitive"
        impacts.append(
            ConsumerImpact(
                name=m_obj.source_name if m_obj else cur,
                consumer_type="metric",
                impact_level=lvl,
                detail=f"{lvl.capitalize()} metric dependency ({cur}).",
            )
        )
        for child_id in downstream_adj.get(cur, ()):
            if child_id not in all_impacted_metrics:
                all_impacted_metrics.add(child_id)
                edges.append({"from": cur, "to": child_id, "kind": "metric_derives_metric"})
                queue.append(child_id)

    # 1b. Relationships / Joins impacted by dropping or altering a table or join-key column
    if otype in {"table", "column"}:
        for j in model.joins:
            hit_join = False
            if otype == "table" and (j.from_table_id.lower() == tid_norm or j.to_table_id.lower() == tid_norm):
                hit_join = True
            elif otype == "column":
                for k in j.keys:
                    if (
                        (k.from_column_id.lower() == tid_norm and (not tbl_norm or j.from_table_id.lower() == tbl_norm))
                        or (k.to_column_id.lower() == tid_norm and (not tbl_norm or j.to_table_id.lower() == tbl_norm))
                    ):
                        hit_join = True
                        break
            if hit_join:
                j_label = f"{j.from_table_id} → {j.to_table_id}"
                key_desc = ", ".join(f"{k.from_column_id}={k.to_column_id}" for k in j.keys)
                impacts.append(
                    ConsumerImpact(
                        name=f"Relationship: {j_label}",
                        consumer_type="relationship",
                        impact_level="direct",
                        detail=f"{j.cardinality.value} join on ({key_desc}) breaks if '{target_id}' changes.",
                    )
                )
                edges.append({"from": target_id, "to": j.join_id, "kind": "breaks_join"})

        # 1c. Exposed semantic dimensions (slicing/filtering columns in the deployed semantic view)
        tbl_map = {t.table_id.lower(): t for t in model.tables}
        if otype == "table" and tid_norm in tbl_map:
            tbl_obj = tbl_map[tid_norm]
            visible_cols = [c.source_name for c in tbl_obj.columns if not c.presentation.is_hidden]
            if visible_cols:
                preview = ", ".join(visible_cols[:6]) + (f" (+{len(visible_cols) - 6} more)" if len(visible_cols) > 6 else "")
                impacts.append(
                    ConsumerImpact(
                        name=f"{tbl_obj.source_name} ({len(visible_cols)} exposed dimension(s))",
                        consumer_type="dimension",
                        impact_level="direct",
                        detail=f"Removes slicing/filtering dimensions from the semantic view: {preview}.",
                    )
                )
                edges.append({"from": target_id, "to": f"{tbl_obj.table_id}:dimensions", "kind": "exposes_dimensions"})
        elif otype == "column":
            tbl_obj = tbl_map.get(tbl_norm) if tbl_norm else next(
                (t for t in model.tables if any(c.column_id.lower() == tid_norm for c in t.columns)), None
            )
            col_obj = next((c for c in tbl_obj.columns if c.column_id.lower() == tid_norm), None) if tbl_obj else None
            if tbl_obj and col_obj and not col_obj.presentation.is_hidden:
                impacts.append(
                    ConsumerImpact(
                        name=f"Dimension: {tbl_obj.source_name}.{col_obj.source_name}",
                        consumer_type="dimension",
                        impact_level="direct",
                        detail=f"Slicing/filtering by '{tbl_obj.source_name}.{col_obj.source_name}' in semantic queries will break.",
                    )
                )
                edges.append({"from": target_id, "to": f"{tbl_obj.table_id}.{col_obj.column_id}", "kind": "exposes_dimension"})

    # 2. BI Report Pages & Visuals (Power BI visuals / Tableau worksheets)
    for vb in model.visual_bindings:
        hit_fields: List[str] = []
        direct_vis = False
        for vf in vb.fields:
            if otype == "table" and (vf.table_id or "").lower() == tid_norm:
                hit_fields.append(vf.field_id)
                direct_vis = True
            elif otype == "column" and vf.field_kind == "column" and vf.field_id.lower() == tid_norm:
                hit_fields.append(vf.field_id)
                direct_vis = True
            elif vf.field_id in all_impacted_metrics:
                hit_fields.append(vf.field_id)
        if hit_fields:
            label = f"{vb.report_name} · {vb.page_name} · {vb.visual_title or vb.visual_type}"
            impacts.append(
                ConsumerImpact(
                    name=label,
                    consumer_type="bi_visual",
                    impact_level="direct" if direct_vis else "transitive",
                    detail=f"Visual binds to: {', '.join(sorted(set(hit_fields)))}",
                )
            )
            for hf in set(hit_fields):
                edges.append({"from": hf, "to": label, "kind": "visualizes"})

    # 3. The target platform's native AI agent (e.g. Genie Space / Cortex Analyst) over the deployed view
    if native_ai_agent and deployed_view_fqn and (all_impacted_metrics or otype in {"table", "column"}):
        agent_lbl = f"{native_ai_agent} ({deployed_view_fqn})"
        impacts.append(
            ConsumerImpact(
                name=agent_lbl,
                consumer_type="native_ai_agent",
                impact_level="transitive",
                detail=f"{native_ai_agent} answers natural-language questions against '{deployed_view_fqn}'.",
            )
        )
        for mid in sorted(all_impacted_metrics) or [target_id]:
            edges.append({"from": mid, "to": agent_lbl, "kind": "queried_by_native_ai"})

    # 4. Approved BI-Truth Benchmark Questions
    for tc in truth_cases:
        if str(tc.get("status") or "approved").lower() == "rejected":
            continue
        tc_metric = str(tc.get("metric_id") or "").strip()
        if tc_metric in all_impacted_metrics:
            q_txt = str(tc.get("question") or tc_metric)
            impacts.append(
                ConsumerImpact(
                    name=q_txt,
                    consumer_type="bi_truth",
                    impact_level="transitive",
                    detail=f"BI-Truth benchmark evaluates metric '{tc_metric}'.",
                )
            )
            edges.append({"from": tc_metric, "to": q_txt, "kind": "benchmarked_by"})

    count = len(impacts)
    severity = "safe" if count == 0 else ("critical" if change_type == "drop" and count >= 3 else ("high" if count >= 2 else "moderate"))
    return BlastRadiusResult(
        target_object=target_id,
        object_type=otype,
        change_type=change_type,
        severity=severity,
        impacted_consumers=tuple(impacts),
        edges=tuple(edges),
    )

