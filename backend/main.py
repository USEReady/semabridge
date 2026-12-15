"""
FastAPI backend for the PBIX to Databricks Migration System.
Exposes real-time SSE pipeline execution, PBIX upload & inspection,
Databricks connection testing, Code Flow Explorer introspection,
.env settings management, and validation report downloads.
"""

import asyncio
import io
import json
import logging
import os
import re
import sys
import threading
import uuid
import zipfile
from typing import Any, Optional

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOADS_DIR = os.path.join(BACKEND_DIR, "uploads")
FRONTEND_DIST = os.path.join(ROOT_DIR, "frontend", "dist")

if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from backend import bulk_migrator, code_explorer, env_settings, factory_packager, pipeline_runner  # noqa: E402
from report_converter.publisher import restore_dashboard_snapshot  # noqa: E402
import export_pbix_dashboard as epd  # noqa: E402
import load_pbix_databricks as lpd  # noqa: E402

env_settings.load_env_into_process()

logging.basicConfig(
    level=getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("pbix-databricks-api")

app = FastAPI(
    title="PBIX to Databricks Migration API",
    version="1.0.0",
    description="End-to-end Power BI (.pbix) to Databricks Unity Catalog & Lakeview migration backend.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class InspectRequest(BaseModel):
    pbix_path: str


class ConnectionTestRequest(BaseModel):
    server_hostname: Optional[str] = None
    http_path: Optional[str] = None
    catalog: Optional[str] = None
    auth_type: Optional[str] = None
    access_token: Optional[str] = None
    staging_volume: Optional[str] = None


class StartMigrationRequest(BaseModel):
    pbix_path: str
    catalog: Optional[str] = None
    schema_name: str
    scope: str = "full"  # full | data_only | dashboard_only | extract_only
    publish_dashboard: bool = True
    selected_tables: Optional[list[str]] = None
    server_hostname: Optional[str] = None
    http_path: Optional[str] = None
    auth_type: Optional[str] = None
    access_token: Optional[str] = None
    staging_volume: Optional[str] = None


class EnvUpdateRequest(BaseModel):
    updates: dict[str, str]
    custom: Optional[list[dict[str, str]]] = None
    sync_databricks_json: bool = False


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "service": "pbix-databricks-migration-api",
        "naming_source": lpd.NAMING_SOURCE,
    }


@app.get("/api/overview")
def get_overview():
    return pipeline_runner.compute_overview_metrics()


# ---------------------------------------------------------------------------
# Settings / .env Management
# ---------------------------------------------------------------------------
@app.get("/api/settings/env")
def get_env_settings():
    return env_settings.get_settings_for_ui()


@app.put("/api/settings/env")
def update_env_settings(payload: EnvUpdateRequest):
    logger.info("Updating .env settings (%d keys)", len(payload.updates))
    return env_settings.save_settings(
        updates=payload.updates,
        custom=payload.custom,
        sync_databricks_json=payload.sync_databricks_json,
    )


@app.delete("/api/settings/env/secret/{key}")
def clear_env_secret(key: str):
    return env_settings.clear_secret(key)


# ---------------------------------------------------------------------------
# Databricks Connection Test
# ---------------------------------------------------------------------------
@app.post("/api/databricks/test-connection")
def test_databricks_connection(payload: ConnectionTestRequest):
    cfg = env_settings.get_effective_databricks_config(payload.model_dump())
    if not cfg.get("server_hostname") or not cfg.get("http_path"):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": "Workspace hostname and SQL Warehouse HTTP path are required."},
        )
    try:
        conn = lpd.connect(cfg)
        cur = conn.cursor()
        try:
            cur.execute("SELECT current_catalog(), current_user()")
            row = cur.fetchone()
        finally:
            cur.close()
            conn.close()
        return {
            "ok": True,
            "workspace": cfg["server_hostname"],
            "catalog": row[0] if row else cfg.get("catalog"),
            "user": row[1] if row and len(row) > 1 else None,
            "auth_type": cfg["auth_type"],
            "message": "Successfully connected to Databricks SQL Warehouse.",
        }
    except SystemExit as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    except Exception as exc:
        logger.warning("Databricks connection test failed: %s", type(exc).__name__)
        return JSONResponse(status_code=400, content={"ok": False, "error": f"{type(exc).__name__}: {exc}"})


@app.post("/api/databricks/discover")
def discover_databricks_objects(payload: ConnectionTestRequest):
    cfg = env_settings.get_effective_databricks_config(payload.model_dump())
    if not cfg.get("server_hostname") or not cfg.get("http_path"):
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": "Workspace hostname and SQL Warehouse HTTP path are required."},
        )
    try:
        conn = lpd.connect(cfg)
        cur = conn.cursor()
        try:
            cur.execute("SHOW CATALOGS")
            catalogs = [r[0] for r in cur.fetchall() if r and r[0]]
            target_cat = cfg.get("catalog") or (catalogs[0] if catalogs else "main")
            schemas = []
            try:
                cur.execute(f"SHOW SCHEMAS IN {lpd.q(target_cat)}")
                schemas = [r[0] for r in cur.fetchall() if r and r[0]]
            except Exception:
                pass
            volumes = []
            try:
                cur.execute(f"SHOW VOLUMES IN {lpd.q(target_cat)}.{lpd.q('default')}")
                volumes = [f"/Volumes/{target_cat}/default/{r[1] if len(r) > 1 else r[0]}" for r in cur.fetchall() if r]
            except Exception:
                pass
        finally:
            cur.close()
            conn.close()
        return {"ok": True, "catalogs": catalogs, "schemas": schemas, "volumes": volumes}
    except Exception as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": f"{type(exc).__name__}: {exc}"})


# ---------------------------------------------------------------------------
# PBIX Upload & Inspection
# ---------------------------------------------------------------------------
@app.post("/api/pbix/upload")
async def upload_pbix(file: UploadFile = File(...)):
    if not file.filename or not file.filename.lower().endswith((".pbix", ".pbit")):
        raise HTTPException(status_code=400, detail="Only .pbix and .pbit files are supported.")

    os.makedirs(UPLOADS_DIR, exist_ok=True)
    max_mb = int(os.environ.get("MAX_UPLOAD_MB", "250") or "250")
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(file.filename))
    upload_id = uuid.uuid4().hex[:10]
    dest_path = os.path.join(UPLOADS_DIR, f"{upload_id}_{safe_name}")

    total_bytes = 0
    with open(dest_path, "wb") as out:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_mb * 1024 * 1024:
                out.close()
                os.remove(dest_path)
                raise HTTPException(status_code=413, detail=f"File exceeds {max_mb} MB limit.")
            out.write(chunk)

    if not zipfile.is_zipfile(dest_path):
        os.remove(dest_path)
        raise HTTPException(status_code=400, detail="Invalid PBIX archive (not a valid ZIP container).")

    logger.info("Uploaded PBIX %s (%d bytes)", safe_name, total_bytes)
    return {
        "upload_id": upload_id,
        "file_name": file.filename,
        "pbix_path": dest_path,
        "file_size_bytes": total_bytes,
    }


@app.post("/api/pbix/inspect")
def inspect_pbix(payload: InspectRequest):
    if not os.path.exists(payload.pbix_path):
        raise HTTPException(status_code=404, detail="PBIX file not found.")
    try:
        return pipeline_runner.inspect_pbix_archive(payload.pbix_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to inspect PBIX: {exc}")


# ---------------------------------------------------------------------------
# Migrations & Real-Time SSE
# ---------------------------------------------------------------------------
@app.get("/api/migrations")
def list_migrations():
    return {"runs": pipeline_runner.list_runs()}


@app.post("/api/migrations")
def start_migration(payload: StartMigrationRequest):
    if not os.path.exists(payload.pbix_path):
        raise HTTPException(status_code=404, detail="PBIX file not found. Please upload again.")
    if payload.scope not in ("full", "data_only", "dashboard_only", "extract_only"):
        raise HTTPException(status_code=400, detail="Invalid migration scope.")

    effective_cfg = env_settings.get_effective_databricks_config({
        "server_hostname": payload.server_hostname,
        "http_path": payload.http_path,
        "catalog": payload.catalog,
        "auth_type": payload.auth_type,
        "access_token": payload.access_token,
        "staging_volume": payload.staging_volume,
    })

    clean_schema = re.sub(r"[^A-Za-z0-9_]", "_", payload.schema_name.strip()).upper()
    if not clean_schema:
        raise HTTPException(status_code=400, detail="A valid target schema name is required.")

    run = pipeline_runner.create_migration_run(
        pbix_path=payload.pbix_path,
        catalog=effective_cfg["catalog"] or "databricks_poc",
        schema=clean_schema,
        scope=payload.scope,
        target_config=effective_cfg,
        publish_dashboard=payload.publish_dashboard,
        selected_tables=payload.selected_tables,
    )

    t = threading.Thread(
        target=pipeline_runner.execute_migration_background,
        args=(run["run_id"], effective_cfg),
        daemon=True,
    )
    t.start()
    return run


@app.get("/api/migrations/{run_id}")
def get_migration(run_id: str):
    run = pipeline_runner.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Migration run not found.")
    return run


@app.delete("/api/migrations/{run_id}")
def delete_migration(run_id: str):
    if not pipeline_runner.delete_run(run_id):
        raise HTTPException(status_code=404, detail="Migration run not found.")
    return {"deleted": True, "run_id": run_id}


@app.post("/api/migrations/{run_id}/cancel")
def cancel_migration(run_id: str):
    ok = pipeline_runner.cancel_run(run_id)
    return {"cancelled": ok, "run_id": run_id}


class RetryMigrationRequest(BaseModel):
    scope: Optional[str] = None
    publish_dashboard: Optional[bool] = None


@app.post("/api/migrations/{run_id}/retry")
def retry_migration(run_id: str, payload: Optional[RetryMigrationRequest] = None):
    old = pipeline_runner.get_run(run_id)
    if not old:
        raise HTTPException(status_code=404, detail="Migration run not found.")
    if old.get("status") == "Running":
        raise HTTPException(status_code=409, detail="Migration is currently running.")
    if not os.path.exists(old["pbix_path"]):
        raise HTTPException(status_code=404, detail="Original PBIX file no longer exists on disk.")

    scope = (payload.scope if payload and payload.scope else old["scope"])
    if scope not in ("full", "data_only", "dashboard_only", "extract_only"):
        raise HTTPException(status_code=400, detail="Invalid migration scope.")
    publish_dash = (
        payload.publish_dashboard
        if payload and payload.publish_dashboard is not None
        else old.get("publish_dashboard", True)
    )

    effective_cfg = env_settings.get_effective_databricks_config({
        "server_hostname": old.get("workspace_host"),
        "catalog": old.get("catalog"),
    })
    new_run = pipeline_runner.create_migration_run(
        pbix_path=old["pbix_path"],
        catalog=old["catalog"],
        schema=old["schema"],
        scope=scope,
        target_config=effective_cfg,
        publish_dashboard=publish_dash,
        selected_tables=old.get("selected_tables"),
    )
    t = threading.Thread(
        target=pipeline_runner.execute_migration_background,
        args=(new_run["run_id"], effective_cfg),
        daemon=True,
    )
    t.start()
    return new_run


@app.get("/api/migrations/{run_id}/events")
async def stream_migration_events(run_id: str):
    run = pipeline_runner.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Migration run not found.")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    pipeline_runner.subscribe(run_id, loop, queue)

    async def event_generator():
        try:
            yield f"data: {json.dumps(run, default=str)}\n\n"
            while True:
                try:
                    snap = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps(snap, default=str)}\n\n"
                    if snap.get("status") in ("Completed", "Failed", "Cancelled"):
                        break
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    curr = pipeline_runner.get_run(run_id)
                    if curr and curr.get("status") in ("Completed", "Failed", "Cancelled"):
                        yield f"data: {json.dumps(curr, default=str)}\n\n"
                        break
        finally:
            pipeline_runner.unsubscribe(run_id, queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.get("/api/migrations/{run_id}/artifacts/sql")
def get_migration_sql_artifacts(run_id: str):
    run = pipeline_runner.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Migration run not found.")
    return pipeline_runner.get_sql_artifacts(run["schema"])


class DatasetSqlTestRequest(BaseModel):
    sql: str


class DatasetSqlUpdateRequest(BaseModel):
    query: str
    push_to_databricks: bool = False


@app.post("/api/migrations/{run_id}/datasets/test-sql")
def test_dataset_sql(run_id: str, payload: DatasetSqlTestRequest):
    run = pipeline_runner.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Migration run not found.")
    cfg = env_settings.get_effective_databricks_config({
        "server_hostname": run.get("workspace_host"),
        "catalog": run.get("catalog"),
    })
    if not cfg.get("server_hostname") or not cfg.get("http_path"):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Databricks connection not configured."})
    clean_sql = payload.sql.strip().rstrip(";")
    try:
        conn = lpd.connect(cfg)
        cur = conn.cursor()
        try:
            cur.execute(f"SELECT * FROM ({clean_sql}) AS _migrato_preview LIMIT 5")
            cols = [d[0] for d in (cur.description or [])]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            cur.close()
            conn.close()
        return {"ok": True, "columns": cols, "rows": rows, "row_count": len(rows)}
    except Exception as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": f"{type(exc).__name__}: {exc}"})


@app.put("/api/migrations/{run_id}/datasets/{dataset_name}")
def update_dataset_sql(run_id: str, dataset_name: str, payload: DatasetSqlUpdateRequest):
    run = pipeline_runner.get_run(run_id)
    if not run or not run.get("dashboard"):
        raise HTTPException(status_code=404, detail="Dashboard artifacts not found for this run.")

    dash = run["dashboard"]
    lvdash_obj = dash.get("lvdash_json") or {}
    updated = False
    for ds_list in (dash.get("datasets") or [], lvdash_obj.get("datasets") or []):
        for ds in ds_list:
            if ds.get("name") == dataset_name:
                ds["query"] = payload.query
                ds.pop("queryLines", None)
                updated = True
    if not updated:
        raise HTTPException(status_code=404, detail=f"Dataset '{dataset_name}' not found.")

    lvdash_path = dash.get("lvdash_path")
    if lvdash_path and os.path.exists(os.path.dirname(lvdash_path)):
        with open(lvdash_path, "w", encoding="utf-8") as f:
            json.dump(lvdash_obj, f, indent=2)

    def _save_ds(r):
        r["dashboard"] = dash

    snap = pipeline_runner._mutate_run(run_id, _save_ds)

    pushed_url = None
    if payload.push_to_databricks and lvdash_path and os.path.exists(lvdash_path):
        cfg = env_settings.get_effective_databricks_config({
            "server_hostname": run.get("workspace_host"),
            "catalog": run.get("catalog"),
        })
        tmp_cfg = os.path.join(pipeline_runner.DATA_DIR, f"_tmp_upd_{run_id}.json")
        with open(tmp_cfg, "w", encoding="utf-8") as tf:
            json.dump(cfg, tf)
        try:
            pushed_url, dash_id = epd.push_dashboard_to_databricks(
                lvdash_path, run["schema"], config_path=tmp_cfg, publish=run.get("publish_dashboard", False)
            )
            def _save_dep(r):
                dep = r.get("deployment") or {}
                dep["dashboard_url"] = pushed_url
                dep["dashboard_id"] = dash_id
                dep["creation_status"] = "Updated"
                r["deployment"] = dep
            snap = pipeline_runner._mutate_run(run_id, _save_dep)
        finally:
            if os.path.exists(tmp_cfg):
                os.remove(tmp_cfg)

    return {"ok": True, "run": snap, "dashboard_url": pushed_url}


@app.get("/api/migrations/{run_id}/report/json")
def download_json_report(run_id: str):
    run = pipeline_runner.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Migration run not found.")
    payload = {
        "run_id": run["run_id"],
        "pbix_name": run["pbix_name"],
        "catalog": run["catalog"],
        "schema": run["schema"],
        "scope": run["scope"],
        "status": run["status"],
        "created_at": run["created_at"],
        "finished_at": run["finished_at"],
        "duration_ms": run["duration_ms"],
        "validation_report": run.get("validation_report"),
        "transfer": run.get("transfer"),
        "deployment": run.get("deployment"),
        "errors": run.get("errors"),
    }
    return Response(
        content=json.dumps(payload, indent=2, default=str),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="migration_report_{run_id}.json"'},
    )


@app.get("/api/migrations/{run_id}/report/csv")
def download_csv_report(run_id: str):
    run = pipeline_runner.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Migration run not found.")
    csv_text = pipeline_runner.build_csv_report(run)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="migration_report_{run_id}.csv"'},
    )


@app.get("/api/migrations/{run_id}/dashboard/lvdash")
def download_lvdash_json(run_id: str):
    run = pipeline_runner.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Migration run not found.")
    dash = run.get("dashboard")
    if not dash:
        raise HTTPException(status_code=404, detail="No Lakeview dashboard (.lvdash.json) generated for this run.")
    filename = f"{run['schema']}.lvdash.json"
    lvdash_path = dash.get("lvdash_path")
    if lvdash_path and os.path.exists(lvdash_path):
        return FileResponse(
            lvdash_path,
            media_type="application/json",
            filename=filename,
        )
    return Response(
        content=json.dumps(dash.get("lvdash_json") or {}, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/migrations/{run_id}/bundle.zip")
def download_migration_bundle(run_id: str):
    run = pipeline_runner.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Migration run not found.")

    sql_art = pipeline_runner.get_sql_artifacts(run["schema"])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if sql_art.get("create_tables_sql"):
            zf.writestr("01_create_tables.sql", sql_art["create_tables_sql"])
        if sql_art.get("name_mapping_csv"):
            zf.writestr("name_mapping.csv", sql_art["name_mapping_csv"])
        if sql_art.get("relationships_json") is not None:
            zf.writestr("relationships.json", json.dumps(sql_art["relationships_json"], indent=2))
        dash = run.get("dashboard") or {}
        if dash.get("lvdash_json"):
            zf.writestr(f"{run['schema']}.lvdash.json", json.dumps(dash["lvdash_json"], indent=2))
        zf.writestr(f"migration_report_{run_id}.csv", pipeline_runner.build_csv_report(run))
        zf.writestr(
            f"migration_report_{run_id}.json",
            json.dumps(
                {
                    "run_id": run["run_id"],
                    "pbix_name": run["pbix_name"],
                    "catalog": run["catalog"],
                    "schema": run["schema"],
                    "scope": run["scope"],
                    "status": run["status"],
                    "validation_report": run.get("validation_report"),
                    "transfer": run.get("transfer"),
                    "deployment": run.get("deployment"),
                    "errors": run.get("errors"),
                },
                indent=2,
                default=str,
            ),
        )
    buf.seek(0)
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="migrato_bundle_{run["schema"]}_{run_id}.zip"'},
    )


class BulkInventoryRequest(BaseModel):
    folder_path: Optional[str] = None
    pbix_paths: Optional[list[str]] = None


class PlanLockRequest(BaseModel):
    plan: dict[str, Any]
    approver: str = "local-approver"


@app.post("/api/plan/lock")
def lock_plan(payload: PlanLockRequest):
    return factory_packager.lock_migration_plan(payload.plan, approver=payload.approver)


@app.post("/api/migrations/{run_id}/rollback")
def rollback_migration_dashboard(run_id: str):
    run = pipeline_runner.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Migration run not found.")
    dep = run.get("deployment") or {}
    snap = dep.get("pre_change_snapshot")
    if not snap:
        raise HTTPException(status_code=400, detail="No pre-change dashboard snapshot available for rollback.")
    cfg = env_settings.get_effective_databricks_config({
        "server_hostname": run.get("workspace_host"),
        "catalog": run.get("catalog"),
    })
    tmp_cfg = os.path.join(pipeline_runner.DATA_DIR, f"_tmp_rb_{run_id}.json")
    with open(tmp_cfg, "w", encoding="utf-8") as tf:
        json.dump(cfg, tf)
    try:
        url = restore_dashboard_snapshot(snap, config_path=tmp_cfg)
    finally:
        if os.path.exists(tmp_cfg):
            os.remove(tmp_cfg)

    def _mark_rb(r):
        d = r.get("deployment") or {}
        d["creation_status"] = "Rolled Back"
        d["dashboard_url"] = url
        r["deployment"] = d

    updated = pipeline_runner._mutate_run(run_id, _mark_rb)
    return {"ok": True, "dashboard_url": url, "run": updated}


class BulkStageRequest(BaseModel):
    pbix_paths: list[str]
    volume_dir: str
    batch_size: int = 10
    clean_package: bool = True
    server_hostname: Optional[str] = None
    http_path: Optional[str] = None
    auth_type: Optional[str] = None
    access_token: Optional[str] = None


class BulkExecuteRequest(BaseModel):
    items: list[dict[str, str]]
    catalog: Optional[str] = None
    scope: str = "full"
    publish_dashboard: bool = False
    server_hostname: Optional[str] = None
    http_path: Optional[str] = None
    auth_type: Optional[str] = None
    access_token: Optional[str] = None
    staging_volume: Optional[str] = None


@app.post("/api/bulk/inventory")
def bulk_inventory(payload: BulkInventoryRequest):
    paths: list[str] = list(payload.pbix_paths or [])
    if payload.folder_path:
        try:
            paths.extend(bulk_migrator.scan_folder(payload.folder_path))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
    deduped = list(dict.fromkeys(paths))
    if not deduped:
        raise HTTPException(status_code=400, detail="No .pbix or .pbit files found to inventory.")
    return bulk_migrator.inventory_paths(deduped)


@app.post("/api/bulk/stage-volume")
def bulk_stage_volume(payload: BulkStageRequest):
    try:
        return bulk_migrator.stage_files_to_volume(
            file_paths=payload.pbix_paths,
            volume_dir=payload.volume_dir,
            target_overrides={
                "server_hostname": payload.server_hostname,
                "http_path": payload.http_path,
                "auth_type": payload.auth_type,
                "access_token": payload.access_token,
            },
            batch_size=payload.batch_size,
            clean_package=payload.clean_package,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/bulk/execute")
def bulk_execute(payload: BulkExecuteRequest):
    if not payload.items:
        raise HTTPException(status_code=400, detail="At least one report is required.")
    if payload.scope not in ("full", "data_only", "dashboard_only", "extract_only"):
        raise HTTPException(status_code=400, detail="Invalid migration scope.")
    return bulk_migrator.start_bulk_job(
        items=payload.items,
        catalog=payload.catalog or "",
        scope=payload.scope,
        publish_dashboard=payload.publish_dashboard,
        target_overrides={
            "server_hostname": payload.server_hostname,
            "http_path": payload.http_path,
            "catalog": payload.catalog,
            "auth_type": payload.auth_type,
            "access_token": payload.access_token,
            "staging_volume": payload.staging_volume,
        },
    )


@app.get("/api/bulk/jobs")
def get_bulk_jobs():
    return {"jobs": bulk_migrator.list_bulk_jobs()}


@app.get("/api/bulk/jobs/{job_id}")
def get_bulk_job(job_id: str):
    job = bulk_migrator.get_bulk_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Bulk job not found.")
    return job


# ---------------------------------------------------------------------------
# Code Flow Explorer
# ---------------------------------------------------------------------------
@app.get("/api/code-explorer")
def get_code_explorer():
    return {"tree": code_explorer.get_code_flow_tree()}


# ---------------------------------------------------------------------------
# Optional Built Frontend Static Serving
# ---------------------------------------------------------------------------
if os.path.isdir(FRONTEND_DIST):
    assets_dir = os.path.join(FRONTEND_DIST, "assets")
    if os.path.isdir(assets_dir):
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = os.path.join(FRONTEND_DIST, full_path)
        if full_path and os.path.isfile(candidate):
            return FileResponse(candidate)
        return FileResponse(os.path.join(FRONTEND_DIST, "index.html"))
