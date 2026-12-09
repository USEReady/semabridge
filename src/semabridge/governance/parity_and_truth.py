"""Universal Endpoint-Driven Parity, Cross-Platform View Diff, Stored-Number BI-Truth & Evidence."""

from __future__ import annotations

import io
import uuid
import xml.sax.saxutils as saxutils
import zipfile
from typing import Any, Dict, List, Mapping, Optional

from sqlalchemy import delete, select

from semabridge.governance.compare_values import (
    DEFAULT_FLOOR, DEFAULT_TOLERANCE_PCT, Comparison, Verdict, compare_values,
)
from semabridge.advisor.formula_check import has_sir_formula_drift
from semabridge.sir import SIRModel, compute_merkle_snapshot, unresolved_metric_ids
from semabridge.sir.metrics import UnresolvedExpr
from semabridge.spi import EndpointRegistry, SqlExecutorFn, endpoint_registry
from semabridge.store import ControlPlaneStore, EvidenceApprovalRow, ProjectRole, TruthCaseRow
from semabridge.verifier import verify_model_symbolically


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
    active_names = proj["active_names"] or {}
    view_fqn = proj["deployed_view_fqn"] or f"{model.model_id}_view"

    target_kind = (
        "metric_view"
        if proj["target_plugin"] == "databricks"
        else ("semantic_view" if proj["target_plugin"] == "snowflake" else "bi_model")
    )

    checks: List[Dict[str, Any]] = []
    for m in model.metrics:
        if not m.is_deployable:
            continue
        deployed_metric = active_names.get(m.metric_id, m.metric_id)
        qual_metric = (
            tgt.qualify_metric_ref(model, m.metric_id, deployed_metric)
            if hasattr(tgt, "qualify_metric_ref")
            else deployed_metric
        )
        checks.append(
            {
                "metric_id": m.metric_id,
                "source_name": m.source_name,
                "target_kind": target_kind,
                "source_query": src.build_metric_query(model.name, [m.source_name]),
                "target_query": tgt.build_metric_query(view_fqn, [qual_metric]),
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
        status = (
            "missing_on_one_side" if not (lm and rm)
            else ("not_comparable" if (isinstance(lm.expr, UnresolvedExpr) or isinstance(rm.expr, UnresolvedExpr))
                  else ("diverged" if has_sir_formula_drift(lm, rm, "", "", lambda s: s) else "equivalent"))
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


def clear_bi_truth_cases(store: ControlPlaneStore, *, project_id: str, actor: str, tenant_id: str = "default") -> Dict[str, Any]:
    """Delete all stored BI-Truth cases for a project."""
    store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
    with store.session(tenant_id) as sess:
        res = sess.execute(delete(TruthCaseRow).where(TruthCaseRow.project_id == project_id, TruthCaseRow.tenant_id == tenant_id))
        return {"project_id": project_id, "deleted_count": int(res.rowcount or 0)}


def generate_bi_truth_cases(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    source_values: Optional[Mapping[str, float]] = None,
    tenant_id: str = "default",
    registry: Optional[EndpointRegistry] = None,
    replace: bool = True,
) -> List[Dict[str, Any]]:
    """Generate BI-Truth benchmark questions and persist evaluated BI baseline numbers."""
    reg = registry or endpoint_registry
    proj = store.get_project_dict(store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id=tenant_id))
    snap = store.get_latest_snapshot(project_id, tenant_id)
    if snap is None:
        raise ValueError(f"Project '{project_id}' has no synced SIR snapshot.")
    model = SIRModel.model_validate_json(snap.sir_json)
    tgt = reg.get(proj["target_plugin"])

    # Compute deterministic baseline numbers (live source_values when provided, else symbolic baseline)
    sym_report = verify_model_symbolically(model)
    sym_vals = {
        r.metric_id: float(r.scalar_value)
        for r in sym_report.metric_results
        if r.scalar_value is not None
    }
    provided = dict(source_values or {})
    view_fqn = proj["deployed_view_fqn"] or f"{model.model_id}_view"
    active_names = proj["active_names"] or {}

    unresolved = unresolved_metric_ids(getattr(snap, "drop_ledger_json", None))
    created: List[Dict[str, Any]] = []
    with store.session(tenant_id) as sess:
        if replace:
            sess.execute(delete(TruthCaseRow).where(TruthCaseRow.project_id == project_id, TruthCaseRow.tenant_id == tenant_id))
        for m in model.metrics:
            if not m.is_deployable or m.metric_id in unresolved:
                continue
            cid = f"tc-{uuid.uuid4().hex[:10]}"
            deployed_m = active_names.get(m.metric_id, m.metric_id)
            qual = (
                tgt.qualify_metric_ref(model, m.metric_id, deployed_m)
                if hasattr(tgt, "qualify_metric_ref")
                else (f"{m.home_table_id.upper()}.{deployed_m}" if proj["target_plugin"] == "snowflake" else deployed_m)
            )
            q_sql = tgt.build_metric_query(view_fqn, [qual])
            baseline = provided.get(m.metric_id, sym_vals.get(m.metric_id))
            question = f"What is the total {m.presentation.label or m.source_name}?"
            row = TruthCaseRow(
                case_id=cid, tenant_id=tenant_id, project_id=project_id, metric_id=m.metric_id,
                question=question, expected_source_value=baseline, expected_sql=q_sql, status="approved",
            )
            sess.add(row)
            created.append({"case_id": cid, "metric_id": m.metric_id, "question": question, "expected_source_value": baseline, "expected_sql": q_sql, "status": "approved"})
    return created


def evaluate_bi_truth_suite(
    store: ControlPlaneStore,
    *,
    project_id: str,
    actor: str,
    target_executor: Optional[SqlExecutorFn] = None,
    tolerance: Optional[float] = None,
    tolerance_pct: float = DEFAULT_TOLERANCE_PCT,
    floor: float = DEFAULT_FLOOR,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Compare stored BI baseline numbers against target warehouse numbers (persists results: EDITOR)."""
    store.require_role(project_id, actor, ProjectRole.EDITOR, tenant_id)
    snap = store.get_latest_snapshot(project_id, tenant_id)
    sym_map: Dict[str, float] = {}
    if snap and target_executor is None:
        sym = verify_model_symbolically(SIRModel.model_validate_json(snap.sir_json))
        sym_map = {r.metric_id: float(r.scalar_value) for r in sym.metric_results if r.scalar_value is not None}

    results: List[Dict[str, Any]] = []
    with store.session(tenant_id) as sess:
        cases = sess.scalars(
            select(TruthCaseRow)
            .where(TruthCaseRow.project_id == project_id, TruthCaseRow.tenant_id == tenant_id, TruthCaseRow.status == "approved")
            .order_by(TruthCaseRow.created_at.desc())
        ).all()
        eff_floor = tolerance if tolerance is not None else floor
        for c in cases:
            actual: Optional[float] = None
            actual_rc: Optional[int] = None
            try:
                if target_executor is not None:
                    rows = target_executor(c.expected_sql)
                    actual_rc = len(rows)
                    if rows:
                        first_val = next(iter(rows[0].values()))
                        actual = float(first_val) if first_val is not None else None
                else:
                    actual = sym_map.get(c.metric_id)
                    actual_rc = 1 if actual is not None else None
                comp = compare_values(
                    c.expected_source_value, actual, tolerance_pct=tolerance_pct, floor=eff_floor,
                    expected_row_count=1 if c.expected_source_value is not None else None, actual_row_count=actual_rc,
                )
            except Exception as exc:
                comp = Comparison(
                    verdict=Verdict.ERROR, expected=c.expected_source_value, actual=None,
                    variance_pct=None, used_absolute_rule=False, reason=f"Target query failed: {exc}",
                )
            c.last_target_value = actual
            c.last_passed = comp.passed
            results.append({
                "case_id": c.case_id, "metric_id": c.metric_id, "question": c.question,
                "expected_source_value": c.expected_source_value, "target_value": actual,
                "expected_sql": c.expected_sql, "created_at": c.created_at.isoformat() if c.created_at else "",
                "passed": comp.passed, "verdict": comp.verdict.value, "reason": comp.reason, "used_absolute_rule": comp.used_absolute_rule,
            })
    passed_cnt = sum(1 for r in results if r["passed"])
    return {
        "project_id": project_id,
        "total_cases": len(results),
        "passed_cases": passed_cnt,
        "accuracy_pct": round((passed_cnt / len(results)) * 100.0, 2) if results else None,
        "status": "no_cases" if not results else ("passed" if passed_cnt == len(results) else "failed"),
        "results": results,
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
