"""Universal Endpoint-Driven Parity, Cross-Platform View Diff & Evidence (BI-Truth lives in ``bi_truth``)."""

from __future__ import annotations

import io
import uuid
import xml.sax.saxutils as saxutils
import zipfile
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from semabridge.advisor.formula_check import has_sir_formula_drift
from semabridge.governance.compare_values import (
    DEFAULT_FLOOR, DEFAULT_TOLERANCE_PCT, Comparison, Verdict, compare_values,
)
from semabridge.governance.truth_suite import (
    clear_bi_truth_cases,
    evaluate_bi_truth_suite,
    generate_bi_truth_cases,
)
from semabridge.sir import SIRModel, compute_merkle_snapshot, unresolved_metric_ids
from semabridge.sir.metrics import UnresolvedExpr
from semabridge.spi import (
    DeployedNames,
    EndpointRegistry,
    SemanticEndpointPlugin,
    SqlExecutorFn,
    bound_config,
    deployed_names_of,
    endpoint_registry,
)
from semabridge.store import ControlPlaneStore, EvidenceApprovalRow, ProjectRole, TruthCaseRow


PARITY_ABS_FLOOR = 1e-6
DEFAULT_PARITY_REL_TOL = 1e-4  # 0.01 %


def within_parity_tolerance(source: float, target: float, rel_tol: float = DEFAULT_PARITY_REL_TOL) -> bool:
    """The one numeric parity rule: equal within ``PARITY_ABS_FLOOR`` or within ``rel_tol`` of the source."""
    delta = abs(target - source)
    denom = abs(source) if abs(source) > 1e-12 else 1.0
    return delta <= PARITY_ABS_FLOOR or delta / denom <= rel_tol


def project_deployed_names(
    plugin: SemanticEndpointPlugin, model: SIRModel, proj: Dict[str, Any], tenant_id: str = "default"
) -> DeployedNames:
    """The target's deployed names for a project (recorded active names win); BI targets get bare ids."""
    tcfg = bound_config({}, proj["target_config"], tenant_id)
    names = deployed_names_of(plugin, model, tcfg, proj["active_names"] or None)
    if names is not None:
        return names
    active = proj["active_names"] or {}
    return DeployedNames(
        view_fqn=f"{model.model_id}_view",
        target_namespace="",
        view_kind="bi_model",
        metric_refs={m.metric_id: active.get(m.metric_id, m.metric_id) for m in model.metrics if m.is_deployable},
    )


def deployed_view_ref(proj: Dict[str, Any], names: DeployedNames) -> str:
    return proj["deployed_view_fqn"] or names.view_fqn


def build_parity_preview(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    tenant_id: str = "default",
    registry: Optional[EndpointRegistry] = None,
) -> Dict[str, Any]:
    """Generate exact target SQL queries that actually run (MEASURE() vs SEMANTIC_VIEW())."""
    reg = registry or endpoint_registry
    proj = store.get_project_dict(store.require_role(project_id, actor, tenant_id=tenant_id))
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError(f"Project '{project_id}' has no synced SIR snapshot yet.")

    model = SIRModel.model_validate_json(snap.sir_json)
    tgt = reg.get(proj["target_plugin"])
    src = reg.get(proj["source_plugin"])
    names = project_deployed_names(tgt, model, proj, tenant_id=tenant_id)
    view_fqn: Optional[str] = (proj.get("deployed_view_fqn") or "").strip() or None
    target_kind = names.view_kind or "bi_model"

    checks: List[Dict[str, Any]] = []
    for m in model.metrics:
        if not m.is_deployable:
            continue
        qual_metric = names.metric_refs.get(m.metric_id, m.metric_id)
        checks.append(
            {
                "metric_id": m.metric_id,
                "source_name": m.source_name,
                "target_kind": target_kind,
                "source_query": src.build_metric_query(model.name, [m.source_name]),
                "target_query": tgt.build_metric_query(view_fqn, [qual_metric]) if view_fqn else "",
            }
        )
    return {
        "project_id": project_id,
        "target_plugin": proj["target_plugin"],
        "target_kind": target_kind,
        "deployed_view": view_fqn,
        "checks": checks,
    }


def _exec_single_scalar(plugin: Any, sql: str, proj: Mapping[str, Any], settings: Any, creds: Any, tenant_id: str) -> Any:
    if not sql or not hasattr(plugin, "execute_query"):
        return None
    acc_cfg, acc_creds = settings.resolve_account_credentials(proj.get("target_account_id", ""), tenant_id)
    eff = acc_creds if acc_creds.auth_mode != "none" else creds
    rows = plugin.execute_query(sql, {**acc_cfg, **proj["target_config"]}, eff)
    return next(iter(rows[0].values())) if rows else None


def compare_deployed_projects(
    store: ControlPlaneStore, *, left_project_id: str, right_project_id: str, actor: str,
    tenant_id: str = "default", registry: Optional[EndpointRegistry] = None,
    include_live: bool = False, settings: Optional[Any] = None, actor_creds: Optional[Any] = None,
) -> Dict[str, Any]:
    """Compare two deployed projects (e.g. Snowflake vs Databricks from one BI source) measure by measure."""
    reg = registry or endpoint_registry
    left_proj = store.get_project_dict(store.require_role(left_project_id, actor, tenant_id=tenant_id))
    right_proj = store.get_project_dict(store.require_role(right_project_id, actor, tenant_id=tenant_id))
    left_snap = store.get_latest_snapshot(left_project_id, tenant_id)
    right_snap = store.get_latest_snapshot(right_project_id, tenant_id)
    if not left_snap or not right_snap:
        raise ValueError("Both projects must have at least one synced snapshot to compare.")
    left_model, right_model = SIRModel.model_validate_json(left_snap.sir_json), SIRModel.model_validate_json(right_snap.sir_json)
    left_map, right_map = left_model.metric_map(), right_model.metric_map()
    left_hashes, right_hashes = compute_merkle_snapshot(left_model).metric_hashes, compute_merkle_snapshot(right_model).metric_hashes
    left_tgt, right_tgt = reg.get(left_proj["target_plugin"]), reg.get(right_proj["target_plugin"])
    left_fqn, right_fqn = (left_proj.get("deployed_view_fqn") or "").strip(), (right_proj.get("deployed_view_fqn") or "").strip()

    rows: List[Dict[str, Any]] = []
    for mid in sorted(set(left_map) | set(right_map)):
        lm, rm = left_map.get(mid), right_map.get(mid)
        # UnresolvedExpr is filtered out above, so has_sir_formula_drift always takes the SIR AST path here.
        status = (
            "missing_on_one_side" if not (lm and rm)
            else ("not_comparable" if (isinstance(lm.expr, UnresolvedExpr) or isinstance(rm.expr, UnresolvedExpr))
                  else ("diverged" if has_sir_formula_drift(lm, rm, lm.source_formula, rm.source_formula, lambda s: s) else "equivalent"))
        )
        lq, rq = (left_tgt.build_metric_query(left_fqn, [mid]) if (lm and left_fqn) else ""), (right_tgt.build_metric_query(right_fqn, [mid]) if (rm and right_fqn) else "")
        row: Dict[str, Any] = {"metric_id": mid, "status": status, "left_query": lq, "right_query": rq, "left_deployed": bool(left_fqn), "right_deployed": bool(right_fqn)}
        if status == "equivalent" and left_hashes.get(mid) != right_hashes.get(mid):
            row.update(metadata_differs=True, metadata_note="presentation_or_schema_diff")
        if not left_fqn or not right_fqn:
            row["reason"] = "not_deployed"
        if include_live and settings is not None and lq and rq:
            lv, rv = _exec_single_scalar(left_tgt, lq, left_proj, settings, actor_creds, tenant_id), _exec_single_scalar(right_tgt, rq, right_proj, settings, actor_creds, tenant_id)
            comp = compare_values(lv, rv)
            row.update(left_value=lv, right_value=rv, live_verdict=comp.verdict.value, live_reason=comp.reason)
        rows.append(row)
    return {
        "left_project": left_proj["name"], "right_project": right_proj["name"], "left_deployed": bool(left_fqn), "right_deployed": bool(right_fqn),
        "equivalent_count": sum(1 for r in rows if r["status"] == "equivalent"), "metadata_diff_count": sum(1 for r in rows if r.get("metadata_differs")),
        "not_comparable_count": sum(1 for r in rows if r["status"] == "not_comparable"), "total_metrics": len(rows), "comparisons": rows,
    }


def auto_compare_overlapping_projects(
    store: ControlPlaneStore,
    *,
    actor: str,
    overlap_threshold: float = 0.5,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Scan all synced projects visible to ``actor`` and auto-compare every pair with >= overlap_threshold."""
    threshold = max(0.0, min(1.0, float(overlap_threshold)))
    projects = store.list_projects(user_id=actor, tenant_id=tenant_id)
    loaded: List[tuple[Dict[str, Any], SIRModel, Dict[str, str], Dict[str, Any]]] = []
    for p in projects:
        snap = store.get_latest_snapshot(p["project_id"], tenant_id)
        if not snap:
            continue
        model = SIRModel.model_validate_json(snap.sir_json)
        hashes = dict(compute_merkle_snapshot(model).metric_hashes)
        mmap = {m.metric_id: m for m in model.metrics if m.is_deployable}
        loaded.append((p, model, hashes, mmap))

    pairs: List[Dict[str, Any]] = []
    for i in range(len(loaded)):
        for j in range(i + 1, len(loaded)):
            p1, m1, h1, map1 = loaded[i]
            p2, m2, h2, map2 = loaded[j]
            t1, t2 = {t.table_id for t in m1.tables}, {t.table_id for t in m2.tables}
            k1, k2 = set(map1), set(map2)
            union_items = (t1 | t2) | (k1 | k2)
            if not union_items:
                continue
            overlap = len((t1 & t2) | (k1 & k2)) / len(union_items)
            if overlap < threshold:
                continue

            all_ids = sorted(set(h1) | set(h2))
            equiv, diverged_rows, missing = 0, [], 0
            for mid in all_ids:
                lh, rh = h1.get(mid), h2.get(mid)
                if lh and rh and lh == rh:
                    equiv += 1
                elif lh and rh:
                    lm, rm = map1.get(mid), map2.get(mid)
                    diverged_rows.append(
                        {
                            "metric_id": mid,
                            "source_name": (lm.source_name if lm else (rm.source_name if rm else mid)),
                            "left_formula": (lm.source_formula if lm else "") or "",
                            "right_formula": (rm.source_formula if rm else "") or "",
                        }
                    )
                else:
                    missing += 1

            pairs.append(
                {
                    "left_project_id": p1["project_id"],
                    "left_project_name": p1["name"],
                    "left_target": p1["target_plugin"],
                    "right_project_id": p2["project_id"],
                    "right_project_name": p2["name"],
                    "right_target": p2["target_plugin"],
                    "pair_kind": "cross_platform" if p1["target_plugin"] != p2["target_plugin"] else "same_target",
                    "overlap_score": round(overlap, 3),
                    "shared_tables_count": len(t1 & t2),
                    "shared_metrics_count": len(k1 & k2),
                    "equivalent_count": equiv,
                    "diverged_count": len(diverged_rows),
                    "missing_count": missing,
                    "total_metrics": len(all_ids),
                    "diverged_metrics": diverged_rows,
                }
            )

    pairs.sort(key=lambda x: (x["overlap_score"], x["diverged_count"]), reverse=True)
    return {
        "scanned_projects": len(loaded),
        "overlap_threshold": threshold,
        "pair_count": len(pairs),
        "pairs": pairs,
    }


def approve_evidence_pack(
    store: ControlPlaneStore,
    *,
    project_id: str,
    approved_by: str,
    notes: str = "",
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Persist evidence approval in the shared relational store (visible to every replica).

    ``approved_by`` is the authenticated actor and must hold EDITOR (or higher) on the project."""
    store.require_role(project_id, approved_by, ProjectRole.EDITOR, tenant_id)
    snap = store.get_latest_snapshot(project_id, tenant_id)
    snap_hash = snap.model_hash if snap else "unversioned"
    aid = f"appr-{uuid.uuid4().hex[:10]}"
    with store.session(tenant_id, approved_by) as sess:
        sess.add(
            EvidenceApprovalRow(
                approval_id=aid,
                tenant_id=tenant_id,
                project_id=project_id,
                snapshot_hash=snap_hash,
                approved_by=approved_by,
                notes=notes,
            )
        )
        store.record_audit(
            sess,
            tenant_id=tenant_id,
            project_id=project_id,
            actor=approved_by,
            action="evidence.approved",
            object_type="evidence_pack",
            object_id=aid,
            diff={"snapshot_hash": snap_hash},
        )
    return {"approval_id": aid, "project_id": project_id, "snapshot_hash": snap_hash, "approved_by": approved_by}


def list_evidence_approvals(
    store: ControlPlaneStore, project_id: str, actor: str, tenant_id: str = "default"
) -> List[Dict[str, Any]]:
    store.require_role(project_id, actor, ProjectRole.VIEWER, tenant_id)
    with store.session(tenant_id) as sess:
        rows = sess.scalars(
            select(EvidenceApprovalRow)
            .where(EvidenceApprovalRow.project_id == project_id, EvidenceApprovalRow.tenant_id == tenant_id)
            .order_by(EvidenceApprovalRow.created_at.desc())
        ).all()
        return [
            {
                "approval_id": r.approval_id,
                "project_id": r.project_id,
                "snapshot_hash": r.snapshot_hash,
                "approved_by": r.approved_by,
                "notes": r.notes,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]


def _sheet_xml(rows: List[List[Any]]) -> str:
    xml_rows: List[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            col_let = chr(ord("A") + (c_idx % 26))
            esc = saxutils.escape(str(val if val is not None else ""))
            cells.append(f'<c r="{col_let}{r_idx}" t="inlineStr"><is><t>{esc}</t></is></c>')
        xml_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData></worksheet>'
    )


def export_evidence_xlsx_bytes(
    store: ControlPlaneStore,
    project_id: str,
    actor: str,
    tenant_id: str = "default",
    registry: Optional[EndpointRegistry] = None,
) -> bytes:
    """Build a valid OOXML Excel (.xlsx) evidence workbook with zero native dependencies."""
    parity = build_parity_preview(store, project_id=project_id, actor=actor, tenant_id=tenant_id, registry=registry)
    approvals = list_evidence_approvals(store, project_id, actor, tenant_id)
    rows1 = [["Metric ID", "Source Name", "Target Kind", "Source Query", "Target Query"]] + [
        [c["metric_id"], c["source_name"], c["target_kind"], c["source_query"], c["target_query"]]
        for c in parity["checks"]
    ]
    rows2 = [["Approval ID", "Snapshot Hash", "Approved By", "Notes", "Timestamp"]] + [
        [a["approval_id"], a["snapshot_hash"], a["approved_by"], a["notes"], a["created_at"]]
        for a in approvals
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Parity Checks" sheetId="1" r:id="rId1"/>'
            '<sheet name="Approvals" sheetId="2" r:id="rId2"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
            "</Relationships>",
        )
        zf.writestr("xl/worksheets/sheet1.xml", _sheet_xml(rows1))
        zf.writestr("xl/worksheets/sheet2.xml", _sheet_xml(rows2))
    return buf.getvalue()
