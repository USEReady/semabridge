"""REST API Router for BI-Truth Test Suite."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

from semabridge.ai.bi_truth_service import (
    add_manual_truth_case,
    clear_truth_cases,
    generate_golden_questions_from_pbix_dir,
    generate_truth_cases,
    import_truth_cases_from_content,
    list_truth_cases,
    list_truth_runs,
    run_truth_suite,
    set_batch_truth_case_status,
    set_truth_case_status,
)

router = APIRouter(prefix="/api/bi-truth", tags=["bi_truth_suite"])


class GenerateTruthRequest(BaseModel):
    project_id: Optional[str] = None
    domain: Optional[str] = None
    pbix_dir: Optional[str] = None
    limit: int = 50


class UpdateTruthCaseRequest(BaseModel):
    status: str  # draft | approved | rejected
    question: Optional[str] = None


class BatchUpdateTruthCasesRequest(BaseModel):
    status: str  # draft | approved | rejected
    project_id: Optional[str] = None
    case_ids: Optional[list[str]] = None


class CreateManualTruthCaseRequest(BaseModel):
    question: str
    project_id: Optional[str] = None
    domain: Optional[str] = None
    metric_name: Optional[str] = None
    expected_sql: Optional[str] = None
    expected_dax: Optional[str] = None
    status: str = "approved"


class ImportDocTextRequest(BaseModel):
    content: str
    filename: Optional[str] = "input.csv"
    project_id: Optional[str] = None
    domain: Optional[str] = None
    status: str = "approved"


class RunTruthSuiteRequest(BaseModel):
    project_id: Optional[str] = None


@router.post("/generate", response_model=Dict[str, Any])
def generate_cases(req: GenerateTruthRequest) -> Dict[str, Any]:
    try:
        if req.pbix_dir:
            added = generate_golden_questions_from_pbix_dir(
                pbix_dir=req.pbix_dir,
                limit=req.limit,
                project_id=req.project_id,
            )
        else:
            added = generate_truth_cases(project_id=req.project_id, domain=req.domain, limit=req.limit)
        return {"added_count": len(added), "cases": added}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate test cases: {str(e)}")


@router.get("/cases", response_model=Dict[str, Any])
def get_cases(project_id: Optional[str] = None) -> Dict[str, Any]:
    cases = list_truth_cases(project_id=project_id)
    return {"count": len(cases), "cases": cases}


@router.post("/cases", response_model=Dict[str, Any])
def create_case(req: CreateManualTruthCaseRequest) -> Dict[str, Any]:
    try:
        new_case = add_manual_truth_case(
            project_id=req.project_id,
            domain=req.domain,
            question=req.question,
            metric_name=req.metric_name,
            expected_sql=req.expected_sql,
            expected_dax=req.expected_dax,
            status=req.status,
        )
        return {"success": True, "case": new_case}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/cases/import-text", response_model=Dict[str, Any])
def import_cases_text(req: ImportDocTextRequest) -> Dict[str, Any]:
    added = import_truth_cases_from_content(
        content=req.content,
        filename=req.filename or "input.csv",
        project_id=req.project_id,
        domain=req.domain,
        status=req.status,
    )
    return {"success": True, "added_count": len(added), "cases": added}


@router.post("/cases/upload", response_model=Dict[str, Any])
async def upload_cases_file(
    file: UploadFile = File(...),
    project_id: Optional[str] = Form(default=None),
    domain: Optional[str] = Form(default=None),
    status: str = Form(default="approved"),
) -> Dict[str, Any]:
    raw_bytes = await file.read()
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1", errors="ignore")

    added = import_truth_cases_from_content(
        content=text,
        filename=file.filename or "upload.csv",
        project_id=project_id,
        domain=domain,
        status=status,
    )
    return {"success": True, "added_count": len(added), "cases": added}


@router.patch("/cases/{case_id}", response_model=Dict[str, Any])
def update_case(case_id: str, req: UpdateTruthCaseRequest) -> Dict[str, Any]:
    updated = set_truth_case_status(case_id, req.status, question=req.question)
    if not updated:
        raise HTTPException(status_code=404, detail="Truth test case not found.")
    return {"success": True, "case": updated}


@router.post("/cases/batch-status", response_model=Dict[str, Any])
def batch_update_cases(req: BatchUpdateTruthCasesRequest) -> Dict[str, Any]:
    updated_count = set_batch_truth_case_status(
        status=req.status,
        project_id=req.project_id,
        case_ids=req.case_ids,
    )
    return {"success": True, "updated_count": updated_count}


@router.delete("/cases", response_model=Dict[str, Any])
def delete_cases(project_id: Optional[str] = None) -> Dict[str, Any]:
    cleared = clear_truth_cases(project_id=project_id)
    return {"cleared_count": cleared}


@router.post("/run", response_model=Dict[str, Any])
def execute_truth_suite(req: RunTruthSuiteRequest, request: Request) -> Dict[str, Any]:
    if req.project_id and _platform_kit_target(req.project_id):
        # This path asks Cortex and runs Snowflake SQL; Databricks projects use /databricks/run.
        raise HTTPException(status_code=409, detail="Databricks projects run BI-Truth from the Databricks view of "
                                                    "this page (/api/bi-truth/databricks/run).")
    uid = getattr(request.state, "user_id", None)
    return run_truth_suite(project_id=req.project_id, owner_id=str(uid) if uid else None)


# --- Databricks (TruthKit platforms) -------------------------------------------------------------------
# Availability: TargetFeatures.bi_truth. Access: the usual project access. Genie
# parity additionally needs Ask AI access; semantic parity never does.

_KIT_PLATFORMS = ("databricks",)


class DatabricksTruthRequest(BaseModel):
    project_id: str
    model_key: str = ""
    limit: int = 60
    port: Optional[int] = None          # the Power BI Desktop port, when several files are open
    case_ids: Optional[list[str]] = None
    reference: str = "desktop"          # desktop | manual | baseline: where the expected answers come from
    background: bool = True             # run on a thread and report progress (False: wait for the result)


class ManualValuesRequest(BaseModel):
    project_id: str
    model_key: str = ""
    rows: list[Dict[str, Any]]          # [{value}] for a total; [{dim, value}] per group for a breakdown
    note: str = ""                      # where the values were read, e.g. a report page


class BaselineApprovalRequest(BaseModel):
    project_id: str
    model_key: str = ""
    run_id: str
    case_ids: list[str]
    allow_target_snapshot: bool = False  # freeze the metric view's answer when there is no Power BI answer


def _baseline_lookup(project_id: str, model_key: str):
    """case -> its active baseline (read once per call)."""
    from semabridge.ai.bi_truth import baselines, suite

    active = baselines.active_map("databricks", project_id, model_key)
    return lambda case: active.get(suite.key_of(case))


def _reference_engine(kind: str, port: Optional[int], project_id: str, model_key: str):
    from semabridge.ai.bi_truth.reference import BaselineReferenceEngine, ManualReferenceEngine, PowerBIDaxEngine

    if kind == "desktop":
        return PowerBIDaxEngine(port)
    if kind == "manual":
        return ManualReferenceEngine()
    if kind == "baseline":
        return BaselineReferenceEngine(_baseline_lookup(project_id, model_key))
    raise HTTPException(status_code=400, detail=f"Unknown reference '{kind}' (desktop | manual | baseline).")


def _platform_kit_target(project_id: str) -> Optional[str]:
    from semabridge.api.services.target_features import stored_target_type

    target = stored_target_type(project_id)
    return target if target in _KIT_PLATFORMS else None


def _kit_context(project_id: str, request: Request):
    """(kit, user_id) after access and feature checks."""
    from semabridge.api.ai_wiring import truth_kit_for
    from semabridge.api.controllers.mappings_controller import _assert_project_access
    from semabridge.api.services.project_ownership_service import require_request_user_id
    from semabridge.api.services.target_features import require_target_feature
    from semabridge.ai.errors import TargetNotReady

    user_id = require_request_user_id(request)
    _assert_project_access(project_id, user_id)
    if not _platform_kit_target(project_id):
        raise HTTPException(status_code=409, detail="This BI-Truth view is for Databricks projects.")
    require_target_feature(project_id, "bi_truth")
    try:
        kit = truth_kit_for(project_id)
    except TargetNotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if kit is None:
        raise HTTPException(status_code=409, detail="BI-Truth is not available for this project's platform.")
    return kit, user_id


class RunMeasureRequest(BaseModel):
    model_key: str = ""
    measure: str                                   # the Power BI measure name
    occurrence_id: Optional[str] = None            # "<view>/<name>"; default: its first verified occurrence


@router.post("/databricks/run-measure", response_model=Dict[str, Any])
def databricks_run_measure(project_id: str, request: Request, body: RunMeasureRequest) -> Dict[str, Any]:
    """Run one deployed, verified measure's total in Databricks (read-only): the query
    is built from the verified occurrence (never from client text) and runs through
    BI-Truth's SQL client with its READ guard."""
    from semabridge.ontology.measure_health import run_measure_sql
    from semabridge.ontology.targets import item_key
    from semabridge.ontology.targets.databricks import DatabricksOntologyAdapter

    kit, _user = _kit_context(project_id, request)
    facts = DatabricksOntologyAdapter().facts(project_id, body.model_key)
    item = facts.items.get(item_key("measure", "", body.measure))
    sql = run_measure_sql(item, body.occurrence_id) if item is not None else None
    if sql is None:
        raise HTTPException(status_code=409, detail="This measure has no deployed, verified metric view to run.")
    result = kit.runner.run_sql(sql)
    return {"measure": body.measure, "query": sql, "columns": list(result.columns or []),
            "rows": [dict(r) for r in (result.rows or [])][:100], "error": result.error or None,
            "truncated": bool(result.truncated)}


@router.get("/databricks/readiness", response_model=Dict[str, Any])
def databricks_readiness(project_id: str, request: Request, model_key: str = "",
                         port: Optional[int] = None) -> Dict[str, Any]:
    """Read-only: the model's deployed context, Power BI reachability, Ask AI access."""
    from semabridge.ai.bi_truth.reference import PowerBIDaxEngine
    from semabridge.ai.bi_truth.suite import context_dict
    from semabridge.api.ai_wiring import ai_parity_permission
    from semabridge.reconciliation.dax_executor import discover_local_pbi_ports

    from semabridge.ai.bi_truth.reference import _driver_available, best_port, port_matches

    kit, user_id = _kit_context(project_id, request)
    ctx = kit.source.context(project_id, model_key)
    ok, detail = PowerBIDaxEngine(port).status()
    allowed, why = ai_parity_permission(project_id, user_id)
    ports = [p["port"] for p in discover_local_pbi_ports()]
    matches = []
    if ports and _driver_available()[0]:
        # Which open Desktop file is this model: compare its measure names (local, read-only).
        labels = {c.get("measure_label") for c in kit.source.build_cases(ctx, limit=100000)
                  if not c.get("column_aggregation")}          # generated SUM_OF_... are not Power BI measures
        matches = port_matches(ports, labels)
    from semabridge.ai.bi_truth import baselines, suite

    cases = suite.model_cases(project_id, model_key, "databricks")
    with_values = sum(1 for c in cases if (c.get("manual_reference") or {}).get("rows"))
    active = baselines.active_map("databricks", project_id, model_key)
    with_baseline = sum(1 for c in cases if suite.key_of(c) in active)
    return {"context": context_dict(ctx),
            "power_bi": {"usable": ok, "detail": detail, "ports": ports, "port_matches": matches,
                         "suggested_port": best_port(matches)},
            "references": {
                "desktop": {"usable": ok, "detail": detail},
                "manual": {"usable": True, "detail": f"{with_values} question(s) have entered Power BI values",
                           "count": with_values},
                "baseline": {"usable": True, "detail": f"{with_baseline} question(s) have an approved baseline",
                             "count": with_baseline},
            },
            "ai": {"allowed": allowed, "reason": why, "has_space": bool(ctx.ai_space_id)}}


@router.post("/databricks/generate", response_model=Dict[str, Any])
def databricks_generate(req: DatabricksTruthRequest, request: Request) -> Dict[str, Any]:
    from semabridge.ai.bi_truth import suite

    kit, _ = _kit_context(req.project_id, request)
    return suite.generate(kit, req.project_id, req.model_key, "databricks", limit=max(1, min(int(req.limit), 200)))


@router.get("/databricks/cases", response_model=Dict[str, Any])
def databricks_cases(project_id: str, request: Request, model_key: str = "") -> Dict[str, Any]:
    from semabridge.ai.bi_truth import suite

    _kit_context(project_id, request)
    cases = suite.model_cases(project_id, model_key, "databricks")
    return {"count": len(cases), "cases": cases}


@router.post("/databricks/run", response_model=Dict[str, Any])
def databricks_run(req: DatabricksTruthRequest, request: Request) -> Dict[str, Any]:
    from semabridge.ai.bi_truth import suite
    from semabridge.api.ai_wiring import ai_parity_permission
    from semabridge.target_backends.databricks.bi_truth.cases import dax_count, sql_count

    import uuid
    from datetime import datetime, timezone

    from semabridge.ai.bi_truth import jobs

    kit, user_id = _kit_context(req.project_id, request)
    engine = _reference_engine(req.reference, req.port, req.project_id, req.model_key)
    kwargs = dict(ai_permission=ai_parity_permission(req.project_id, user_id), dax_count=dax_count,
                  sql_count=sql_count, case_ids=req.case_ids,
                  baseline_for=_baseline_lookup(req.project_id, req.model_key))
    if not req.background:
        return suite.run(kit, engine, req.project_id, req.model_key, "databricks", **kwargs)

    run_id = f"trun-{uuid.uuid4().hex[:8]}"
    placeholder = {"id": run_id, "platform": "databricks", "project_id": str(req.project_id),
                   "model_key": req.model_key or "", "status": "running",
                   "ran_at": datetime.now(timezone.utc).isoformat(), "context": {}, "results": [], "summary": {},
                   "reference": {"engine": engine.name, "kind": engine.kind, "power_bi": engine.power_bi},
                   "total": 0, "passed": 0, "accuracy_pct": 0.0}

    def work(progress):
        suite.save_run(placeholder)
        suite.run(kit, engine, req.project_id, req.model_key, "databricks", run_id=run_id, progress=progress, **kwargs)

    def failed(exc):
        suite.save_run(dict(placeholder, status="failed", error=f"{type(exc).__name__}: {exc}"))

    try:
        job = jobs.start(f"{req.project_id}|{req.model_key or ''}", run_id, work, failed)
    except jobs.Busy as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"job": job, "run_id": run_id}


@router.get("/databricks/jobs/{job_id}", response_model=Dict[str, Any])
def databricks_job(job_id: str, project_id: str, request: Request) -> Dict[str, Any]:
    """Progress of a background run. 404 after a server restart: the run was interrupted."""
    from semabridge.ai.bi_truth import jobs

    _kit_context(project_id, request)
    job = jobs.get(job_id)
    if job is None or not str(job.get("scope", "")).startswith(f"{project_id}|"):
        raise HTTPException(status_code=404, detail="This run is no longer known (the server restarted?).")
    return {"job": job}


class NewCaseRequest(BaseModel):
    project_id: str
    model_key: str = ""
    spec: Dict[str, Any]                # {measure_label, kind, dimension?, period?, question?, view_fqn?}


class EditCaseRequest(BaseModel):
    project_id: str
    model_key: str = ""
    question: Optional[str] = None
    spec: Optional[Dict[str, Any]] = None


class CaseStatusRequest(BaseModel):
    project_id: str
    model_key: str = ""
    case_ids: list[str]
    status: str                         # draft | approved | rejected | retired


@router.get("/databricks/catalog", response_model=Dict[str, Any])
def databricks_catalog(project_id: str, request: Request, model_key: str = "") -> Dict[str, Any]:
    """The deployed views' measures and fields in Power BI terms, for writing questions."""
    kit, _ = _kit_context(project_id, request)
    ctx = kit.source.context(project_id, model_key)
    views = kit.source.catalog(ctx) if hasattr(kit.source, "catalog") else []
    return {"views": views}


@router.post("/databricks/cases", response_model=Dict[str, Any])
def databricks_add_case(req: NewCaseRequest, request: Request) -> Dict[str, Any]:
    from semabridge.ai.bi_truth import suite

    kit, _ = _kit_context(req.project_id, request)
    try:
        return {"case": suite.add_case(kit, req.project_id, req.model_key, "databricks", req.spec)}
    except suite.CaseError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))


@router.patch("/databricks/cases/{case_id}", response_model=Dict[str, Any])
def databricks_edit_case(case_id: str, req: EditCaseRequest, request: Request) -> Dict[str, Any]:
    from semabridge.ai.bi_truth import suite

    kit, _ = _kit_context(req.project_id, request)
    try:
        return {"case": suite.edit_case(kit, req.project_id, req.model_key, "databricks", case_id,
                                        question=req.question, spec=req.spec)}
    except suite.CaseError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))


@router.post("/databricks/cases/status", response_model=Dict[str, Any])
def databricks_case_status(req: CaseStatusRequest, request: Request) -> Dict[str, Any]:
    from semabridge.ai.bi_truth import suite

    _kit_context(req.project_id, request)
    try:
        return suite.set_statuses(req.project_id, req.model_key, "databricks", req.case_ids, req.status)
    except suite.CaseError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))


@router.post("/databricks/baselines", response_model=Dict[str, Any])
def databricks_approve_baselines(req: BaselineApprovalRequest, request: Request) -> Dict[str, Any]:
    """Freeze chosen results of a run as the questions' new baseline versions."""
    from semabridge.ai.bi_truth import suite

    _, user_id = _kit_context(req.project_id, request)
    try:
        return suite.approve_baselines(req.project_id, req.model_key, "databricks", req.run_id, req.case_ids,
                                       user=str(user_id), allow_target_snapshot=req.allow_target_snapshot)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


class CertifyRequest(BaseModel):
    project_id: str
    model_key: str = ""
    run_id: str
    case_id: str
    confirm: bool = False


@router.post("/databricks/certify", response_model=Dict[str, Any])
def databricks_certify(req: CertifyRequest, request: Request) -> Dict[str, Any]:
    """Certify a question whose metric-view SQL matched Power BI as a trusted example
    query (needs ``confirm``). It reaches Genie only through the space preview and
    confirmation, and only while the measure's deployed definition is unchanged."""
    from semabridge.ai.bi_truth import suite

    if not req.confirm:
        raise HTTPException(status_code=400, detail="Certifying needs an explicit confirmation.")
    _, user_id = _kit_context(req.project_id, request)
    try:
        record = suite.certify(req.project_id, req.model_key, "databricks", req.run_id, req.case_id,
                               user=str(user_id))
    except suite.CertifyError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"certified": record}


@router.delete("/databricks/certify/{case_id}", response_model=Dict[str, Any])
def databricks_uncertify(case_id: str, project_id: str, request: Request, model_key: str = "") -> Dict[str, Any]:
    from semabridge.ai.bi_truth import suite

    _kit_context(project_id, request)
    if not suite.uncertify(project_id, model_key, "databricks", case_id):
        raise HTTPException(status_code=404, detail="Question not found for this model.")
    return {"certified": None}


@router.get("/databricks/baselines", response_model=Dict[str, Any])
def databricks_baselines(project_id: str, request: Request, model_key: str = "") -> Dict[str, Any]:
    """Every baseline version of the model (the active one per question first)."""
    from semabridge.ai.bi_truth import baselines

    _kit_context(project_id, request)
    rows = baselines.history("databricks", project_id, model_key)
    return {"count": len(rows), "baselines": rows}


@router.put("/databricks/cases/{case_id}/manual", response_model=Dict[str, Any])
def databricks_set_manual(case_id: str, req: ManualValuesRequest, request: Request) -> Dict[str, Any]:
    """Store the Power BI answer a user read from Power BI for this question."""
    from semabridge.ai.bi_truth import suite

    _, user_id = _kit_context(req.project_id, request)
    try:
        case = suite.set_manual_reference(req.project_id, req.model_key, "databricks", case_id, req.rows,
                                          note=req.note, user=str(user_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if case is None:
        raise HTTPException(status_code=404, detail="Question not found for this model.")
    return {"case": case}


@router.delete("/databricks/cases/{case_id}/manual", response_model=Dict[str, Any])
def databricks_clear_manual(case_id: str, project_id: str, request: Request, model_key: str = "") -> Dict[str, Any]:
    from semabridge.ai.bi_truth import suite

    _kit_context(project_id, request)
    case = suite.clear_manual_reference(project_id, model_key, "databricks", case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Question not found for this model.")
    return {"case": case}


@router.get("/databricks/runs", response_model=Dict[str, Any])
def databricks_runs(project_id: str, request: Request, model_key: str = "") -> Dict[str, Any]:
    from semabridge.ai.bi_truth import suite

    from semabridge.ai.bi_truth import jobs

    _kit_context(project_id, request)
    runs = suite.model_runs(project_id, model_key, "databricks")
    going = jobs.running_run_ids()
    for i, r in enumerate(runs):
        if r.get("status") == "running" and r.get("id") not in going:      # its server stopped mid-run
            runs[i] = dict(r, status="interrupted")
            suite.update_run(r["id"], {"status": "interrupted"})
    return {"count": len(runs), "runs": runs}


@router.get("/runs", response_model=Dict[str, Any])
def get_runs(project_id: Optional[str] = None) -> Dict[str, Any]:
    runs = list_truth_runs(project_id=project_id)
    return {"count": len(runs), "runs": runs}

