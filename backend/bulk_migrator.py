"""
Bulk Migration & Inventory/Rationalization engine.
Supports scanning a local folder or uploaded .pbix/.pbit files,
auditing shared/duplicate tables, staging files into a Unity Catalog Volume
(for Databricks Genie Code /importBI), and running batch migration jobs.
"""

import json
import os
import re
import threading
import time
import uuid
from typing import Any, Optional

from backend import env_settings, factory_packager, pipeline_runner
import load_pbix_databricks as lpd

_LOCK = threading.Lock()
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
BULK_FILE = os.path.join(DATA_DIR, "bulk_jobs.json")


def _load_jobs() -> dict[str, dict[str, Any]]:
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(BULK_FILE):
        return {}
    try:
        with open(BULK_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_jobs(jobs: dict[str, dict[str, Any]]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = BULK_FILE + f".{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(jobs, f, indent=2, default=str)
    for attempt in range(12):
        try:
            os.replace(tmp, BULK_FILE)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    with open(BULK_FILE, "w", encoding="utf-8") as f:
        json.dump(jobs, f, indent=2, default=str)
    try:
        os.remove(tmp)
    except OSError:
        pass


def inventory_paths(paths: list[str]) -> dict[str, Any]:
    """Inspect multiple .pbix/.pbit files and detect shared/duplicate tables for rationalization."""
    reports = []
    table_owners: dict[str, list[str]] = {}
    errors = []

    for p in paths:
        if not os.path.exists(p):
            errors.append({"path": p, "error": "File not found"})
            continue
        try:
            info = pipeline_runner.inspect_pbix_archive(p)
            tbl_names = [t["sanitized_name"] for t in info["tables"]]
            for tn in tbl_names:
                table_owners.setdefault(tn, []).append(info["file_name"])
            reports.append({
                "file_name": info["file_name"],
                "file_path": p,
                "file_size_bytes": info["file_size_bytes"],
                "has_datamodel": info["has_datamodel"],
                "report_format": info["report_format"],
                "tables_count": len(info["tables"]),
                "total_rows": info["total_rows"],
                "pages_count": len(info["report_pages"]),
                "supported_visuals": info["supported_visuals_count"],
                "unsupported_visuals": len(info["unsupported_visuals"]),
                "measures_count": len(info["measures"]),
                "table_names": tbl_names,
            })
        except Exception as exc:
            errors.append({"path": p, "error": f"{type(exc).__name__}: {exc}"})

    shared_tables = [
        {"table": tbl, "reports": owners}
        for tbl, owners in sorted(table_owners.items())
        if len(owners) > 1
    ]

    return {
        "reports": reports,
        "shared_tables": shared_tables,
        "errors": errors,
        "total_reports": len(reports),
        "total_tables": sum(r["tables_count"] for r in reports),
        "total_rows": sum(r["total_rows"] for r in reports),
        "total_visuals": sum(r["supported_visuals"] for r in reports),
    }


def scan_folder(folder_path: str) -> list[str]:
    if not os.path.isdir(folder_path):
        raise FileNotFoundError(f"Directory not found: {folder_path}")
    found = []
    for root, _, files in os.walk(folder_path):
        for f in sorted(files):
            if f.lower().endswith((".pbix", ".pbit")):
                found.append(os.path.join(root, f))
    return found


def stage_files_to_volume(
    file_paths: list[str],
    volume_dir: str,
    target_overrides: Optional[dict[str, Any]] = None,
    batch_size: int = 10,
    clean_package: bool = True,
) -> dict[str, Any]:
    """Chunk & upload clean .pbit + *_visual_spec.json (or raw files) to UC Volume with SHA-256 checksums."""
    import tempfile

    clean_vol = volume_dir.strip().rstrip("/")
    parts = [p for p in clean_vol.split("/") if p]
    if len(parts) < 4 or parts[0].lower() != "volumes":
        raise ValueError("Volume path must look like /Volumes/<catalog>/<schema>/<volume>[/subfolder]")

    cfg = env_settings.get_effective_databricks_config(target_overrides)
    conn = lpd.connect(cfg)
    cur = conn.cursor()
    staged = []
    failed = []
    batches = []
    bsize = max(1, min(50, int(batch_size or 10)))

    try:
        cur.execute(f"CREATE VOLUME IF NOT EXISTS {lpd.q(parts[1])}.{lpd.q(parts[2])}.{lpd.q(parts[3])}")
        with tempfile.TemporaryDirectory() as tmp_pkg_dir:
            for b_idx in range(0, len(file_paths), bsize):
                chunk = file_paths[b_idx : b_idx + bsize]
                batch_name = f"batch_{b_idx // bsize + 1:03d}"
                batch_vol = f"{clean_vol}/{batch_name}" if len(file_paths) > bsize else clean_vol
                batch_files = []
                for local_path in chunk:
                    if not os.path.exists(local_path):
                        failed.append({"file": local_path, "error": "File not found"})
                        continue
                    to_upload: list[tuple[str, str]] = []
                    if clean_package:
                        try:
                            pkg = factory_packager.build_clean_package(local_path, tmp_pkg_dir)
                            to_upload.append((pkg["clean_pbit_path"], pkg["clean_pbit_sha256"]))
                            to_upload.append((pkg["visual_spec_path"], pkg["visual_spec_sha256"]))
                        except Exception:
                            to_upload.append((local_path, factory_packager.sha256_file(local_path)))
                    else:
                        to_upload.append((local_path, factory_packager.sha256_file(local_path)))

                    for up_path, sha in to_upload:
                        fname = os.path.basename(up_path)
                        remote_path = f"{batch_vol}/{fname}"
                        try:
                            cur.execute(f"PUT '{up_path.replace(os.sep, '/')}' INTO '{remote_path}' OVERWRITE")
                            entry = {
                                "file_name": fname,
                                "remote_path": remote_path,
                                "bytes": os.path.getsize(up_path),
                                "artifact_sha256": sha,
                                "batch": batch_name,
                            }
                            staged.append(entry)
                            batch_files.append(entry)
                        except Exception as exc:
                            failed.append({"file_name": fname, "error": f"{type(exc).__name__}: {exc}"})
                batches.append({
                    "batch": batch_name,
                    "volume_dir": batch_vol,
                    "files": batch_files,
                    "genie_command": f"/importBI {batch_vol}/",
                })
    finally:
        cur.close()
        conn.close()

    return {
        "volume_dir": clean_vol,
        "staged": staged,
        "failed": failed,
        "batches": batches,
        "genie_command": batches[0]["genie_command"] if batches else f"/importBI {clean_vol}/",
    }


def start_bulk_job(
    items: list[dict[str, str]],  # [{"pbix_path": ..., "schema_name": ...}]
    catalog: str,
    scope: str,
    publish_dashboard: bool,
    target_overrides: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    job_id = uuid.uuid4().hex[:10]
    cfg = env_settings.get_effective_databricks_config(target_overrides)

    run_entries = []
    for item in items:
        pbix_path = item["pbix_path"]
        raw_schema = item.get("schema_name") or os.path.splitext(os.path.basename(pbix_path))[0]
        clean_schema = re.sub(r"[^A-Za-z0-9_]", "_", raw_schema).strip("_").upper() or "PBIX_MIGRATION"
        run = pipeline_runner.create_migration_run(
            pbix_path=pbix_path,
            catalog=catalog or cfg["catalog"] or "databricks_poc",
            schema=clean_schema,
            scope=scope,
            target_config=cfg,
            publish_dashboard=publish_dashboard,
        )
        run_entries.append({
            "run_id": run["run_id"],
            "pbix_name": run["pbix_name"],
            "schema": clean_schema,
        })

    job = {
        "job_id": job_id,
        "catalog": catalog or cfg["catalog"] or "databricks_poc",
        "scope": scope,
        "publish_dashboard": publish_dashboard,
        "runs": run_entries,
        "total": len(run_entries),
    }

    with _LOCK:
        jobs = _load_jobs()
        jobs[job_id] = job
        _save_jobs(jobs)

    # Execute runs sequentially in a background worker to avoid warehouse contention
    def _worker():
        for entry in run_entries:
            pipeline_runner.execute_migration_background(entry["run_id"], cfg)

    threading.Thread(target=_worker, daemon=True).start()
    return get_bulk_job(job_id)  # type: ignore


def get_bulk_job(job_id: str) -> Optional[dict[str, Any]]:
    with _LOCK:
        job = _load_jobs().get(job_id)
    if not job:
        return None
    hydrated_runs = []
    for entry in job["runs"]:
        r = pipeline_runner.get_run(entry["run_id"])
        if r:
            completed_nodes = sum(1 for n in r["nodes"] if n["status"] in ("Completed", "Skipped"))
            hydrated_runs.append({
                "run_id": r["run_id"],
                "pbix_name": r["pbix_name"],
                "schema": r["schema"],
                "status": r["status"],
                "duration_ms": r["duration_ms"],
                "progress_pct": round((completed_nodes / len(r["nodes"])) * 100) if r["nodes"] else 0,
                "dashboard_url": (r.get("deployment") or {}).get("dashboard_url"),
                "creation_status": (r.get("deployment") or {}).get("creation_status"),
                "errors": r.get("errors") or [],
            })
    completed = sum(1 for x in hydrated_runs if x["status"] == "Completed")
    failed = sum(1 for x in hydrated_runs if x["status"] == "Failed")
    running = sum(1 for x in hydrated_runs if x["status"] == "Running")
    return {
        **job,
        "runs": hydrated_runs,
        "completed": completed,
        "failed": failed,
        "running": running,
        "status": "Running" if running > 0 else ("Failed" if failed > 0 and completed == 0 else "Completed"),
    }


def list_bulk_jobs() -> list[dict[str, Any]]:
    with _LOCK:
        ids = list(_load_jobs().keys())
    out = [get_bulk_job(jid) for jid in reversed(ids)]
    return [x for x in out if x is not None]
