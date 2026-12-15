"""
Real-time 20-stage PBIX -> Databricks migration runner.
Reuses load_pbix_databricks.py and export_pbix_dashboard.py directly,
persists run state to backend/data/migrations.json, and broadcasts SSE events.
"""

import argparse
import asyncio
import datetime as dt
import io
import json
import math
import os
import re
import sys
import threading
import time
import uuid
import zipfile
from contextlib import redirect_stdout
from typing import Any, Callable, Optional

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
RUNS_FILE = os.path.join(DATA_DIR, "migrations.json")

if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from backend import env_settings, factory_packager  # noqa: E402
import export_pbix_dashboard as epd  # noqa: E402
import load_pbix_databricks as lpd  # noqa: E402

_LOCK = threading.Lock()
_CANCEL_FLAGS: dict[str, threading.Event] = {}
_SUBSCRIBERS: dict[str, list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]]] = {}

PIPELINE_BLUEPRINT = [
    ("pbix_upload", "PBIX Upload", "backend/main.py", "upload_pbix", True),
    ("pbix_inspection", "PBIX File Inspection", "backend/pipeline_runner.py", "inspect_pbix_archive", True),
    ("datamodel_extraction", "DataModel Extraction", "pbixray", "PBIXRay", True),
    ("table_metadata_extraction", "Table and Metadata Extraction", "load_pbix_databricks.py", "extract", True),
    ("identifier_sanitization", "Identifier Sanitization", "load_pbix_databricks.py", "physical_columns", True),
    ("dataframe_generation", "DataFrame Generation", "load_pbix_databricks.py", "convert", True),
    ("parquet_generation", "Parquet Generation", "load_pbix_databricks.py", "_write_via_volume", True),
    ("databricks_volume_upload", "Databricks Volume Upload", "load_pbix_databricks.py", "_write_via_volume (PUT)", True),
    ("uc_table_creation", "Unity Catalog Table Creation", "load_pbix_databricks.py", "ddl", True),
    ("copy_into_insert", "COPY INTO / INSERT", "load_pbix_databricks.py", "write_table", True),
    ("data_validation", "Data Validation", "load_pbix_databricks.py", "validate", True),
    ("report_layout_extraction", "Report/Layout Extraction", "export_pbix_dashboard.py", "convert_pbix_dashboard", True),
    ("visual_query_parsing", "Visual and Query Parsing", "export_pbix_dashboard.py", "_resolve_select_item", True),
    ("dax_measure_detection", "DAX Measure Detection", "export_pbix_dashboard.py", "_resolve_select_item", True),
    ("sql_query_generation", "SQL Query Generation", "export_pbix_dashboard.py", "_build_dataset_sql", True),
    ("lakeview_widget_conversion", "Lakeview Widget Conversion", "export_pbix_dashboard.py", "_make_widget", True),
    ("dashboard_json_generation", "Dashboard JSON Generation", "export_pbix_dashboard.py", "convert_pbix_dashboard", True),
    ("lakeview_dashboard_creation", "Lakeview Dashboard Creation", "export_pbix_dashboard.py", "push_dashboard_to_databricks", True),
    ("dashboard_publishing", "Dashboard Publishing", "export_pbix_dashboard.py", "push_dashboard_to_databricks (/published)", True),
    ("final_migration_report", "Final Migration Report", "backend/pipeline_runner.py", "build_final_report", True),
]


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _sanitize_json(obj: Any) -> Any:
    """Recursively replace NaN/Inf floats with None so Starlette JSONResponse never fails."""
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json(v) for v in obj]
    return obj


def _load_runs() -> dict[str, dict[str, Any]]:
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(RUNS_FILE):
        return {}
    try:
        with open(RUNS_FILE, "r", encoding="utf-8") as f:
            return _sanitize_json(json.load(f))
    except Exception:
        return {}


def _save_runs(runs: dict[str, dict[str, Any]]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    clean_runs = _sanitize_json(runs)
    tmp = RUNS_FILE + f".{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(clean_runs, f, indent=2, default=str)
    for attempt in range(12):
        try:
            os.replace(tmp, RUNS_FILE)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    # Fallback write in-place under _LOCK if another reader holds the handle
    with open(RUNS_FILE, "w", encoding="utf-8") as f:
        json.dump(clean_runs, f, indent=2, default=str)
    try:
        os.remove(tmp)
    except OSError:
        pass


def list_runs() -> list[dict[str, Any]]:
    with _LOCK:
        runs = list(_load_runs().values())
    runs.sort(key=lambda r: r.get("created_at", ""), reverse=True)
    return runs


def get_run(run_id: str) -> Optional[dict[str, Any]]:
    with _LOCK:
        return _load_runs().get(run_id)


def subscribe(run_id: str, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue) -> None:
    with _LOCK:
        _SUBSCRIBERS.setdefault(run_id, []).append((loop, queue))


def unsubscribe(run_id: str, queue: asyncio.Queue) -> None:
    with _LOCK:
        subs = _SUBSCRIBERS.get(run_id, [])
        _SUBSCRIBERS[run_id] = [(lp, q) for lp, q in subs if q is not queue]


def _broadcast(run_id: str, run_snapshot: dict[str, Any]) -> None:
    with _LOCK:
        subs = list(_SUBSCRIBERS.get(run_id, []))
    for lp, q in subs:
        try:
            lp.call_soon_threadsafe(q.put_nowait, run_snapshot)
        except Exception:
            pass


def _mutate_run(run_id: str, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    with _LOCK:
        runs = _load_runs()
        run = runs[run_id]
        mutator(run)
        _save_runs(runs)
        snap = json.loads(json.dumps(run, default=str))
    _broadcast(run_id, snap)
    return snap


def inspect_pbix_archive(pbix_path: str) -> dict[str, Any]:
    """Inspect .pbix ZIP contents, classic vs PBIR layout, DataModel presence, tables, relationships, measures."""
    if not os.path.exists(pbix_path):
        raise FileNotFoundError(f"PBIX file not found: {pbix_path}")
    file_size = os.path.getsize(pbix_path)
    with zipfile.ZipFile(pbix_path) as z:
        names = z.namelist()
        has_datamodel = "DataModel" in names or "DataModelSchema" in names
        has_classic_layout = "Report/Layout" in names
        has_pbir = any(n.startswith("Report/definition/") for n in names)
        has_connections = "Connections" in names

        report_pages = []
        unsupported_visuals = []
        supported_visuals = []
        sections = []
        if has_classic_layout:
            lay = json.loads(z.read("Report/Layout").decode("utf-16-le"))
            sections = lay.get("sections", [])
        elif has_pbir:
            sections = epd._parse_pbir_sections(z)

        for sec in sections:
            page_name = sec.get("displayName") or "Untitled"
            vis_list = []
            for vc in sec.get("visualContainers", []):
                cfg = json.loads(vc.get("config", "{}"))
                sv = cfg.get("singleVisual")
                if not sv:
                    continue
                vtype = sv.get("visualType", "unknown")
                title = epd._extract_title(sv)
                mapped = epd.VISUAL_TYPE_MAP.get(vtype)
                if not mapped and vtype in ("actionButton", "pageNavigator", "bookmarkNavigator", "basicShape", "shape", "qnaVisual", "aiNarratives"):
                    mapped = "textbox"
                elif not mapped and sv.get("prototypeQuery"):
                    mapped = epd._infer_custom_visual_type(vtype)
                entry = {"visualType": vtype, "title": title, "mappedType": mapped}
                vis_list.append(entry)
                if mapped:
                    supported_visuals.append({"page": page_name, **entry})
                else:
                    unsupported_visuals.append({"page": page_name, **entry})
            report_pages.append({"name": page_name, "visualCount": len(vis_list), "visuals": vis_list})

    tables_info = []
    date_tables = []
    measure_only_tables = []
    identifier_mappings = []
    rels = []
    measures = []
    calc_cols = []

    if has_datamodel:
        from pbixray import PBIXRay
        m = PBIXRay(pbix_path)
        schema = m.schema

        all_tbls = sorted(set(m.tables) | (set(m.tmschema_tables["Name"]) if hasattr(m, "tmschema_tables") and m.tmschema_tables is not None and not m.tmschema_tables.empty else set()))
        for t in all_tbls:
            if t.startswith(lpd.SKIP_PREFIXES):
                date_tables.append(t)
                continue
            cols_df = schema[schema.TableName == t]
            if cols_df.empty:
                measure_only_tables.append(t)
                continue
            df = m.get_table(t)
            col_map = lpd.physical_columns(list(df.columns))
            if not col_map:
                measure_only_tables.append(t)
                continue
            sf_tbl = lpd.sb_table_name(t)
            types_map = dict(zip(cols_df.ColumnName, cols_df.PandasDataType))
            cols_meta = []
            for pb_c, sf_c in col_map.items():
                dt_type = lpd.databricks_type(df[pb_c], types_map.get(pb_c, df[pb_c].dtype))
                cols_meta.append({"original": pb_c, "sanitized": sf_c, "type": dt_type})
                if pb_c != sf_c:
                    identifier_mappings.append({"table": t, "original": pb_c, "sanitized": sf_c, "kind": "column"})
            if t != sf_tbl:
                identifier_mappings.append({"table": t, "original": t, "sanitized": sf_tbl, "kind": "table"})

            sample_rows = json.loads(df.head(5).to_json(orient="records", date_format="iso"))
            tables_info.append({
                "original_name": t,
                "sanitized_name": sf_tbl,
                "rows": int(len(df)),
                "column_count": len(cols_meta),
                "columns": cols_meta,
                "preview": sample_rows,
            })

        for r in m.relationships.itertuples():
            if str(r.FromTableName).startswith(lpd.SKIP_PREFIXES) or str(r.ToTableName).startswith(lpd.SKIP_PREFIXES):
                continue
            rels.append({
                "from_table": r.FromTableName,
                "from_column": r.FromColumnName,
                "to_table": r.ToTableName,
                "to_column": r.ToColumnName,
                "active": bool(r.IsActive),
            })

        try:
            if hasattr(m, "dax_measures") and m.dax_measures is not None and not m.dax_measures.empty:
                for row in m.dax_measures.itertuples():
                    measures.append({
                        "table": getattr(row, "TableName", ""),
                        "name": getattr(row, "Name", ""),
                        "expression": getattr(row, "Expression", ""),
                    })
        except Exception:
            pass

        try:
            if hasattr(m, "dax_columns") and m.dax_columns is not None and not m.dax_columns.empty:
                for row in m.dax_columns.itertuples():
                    calc_cols.append({
                        "table": getattr(row, "TableName", ""),
                        "name": getattr(row, "ColumnName", ""),
                        "expression": getattr(row, "Expression", ""),
                    })
        except Exception:
            pass

    return _sanitize_json({
        "file_name": os.path.basename(pbix_path),
        "file_path": pbix_path,
        "file_size_bytes": file_size,
        "has_datamodel": has_datamodel,
        "is_thin_report": has_connections and sum(t["rows"] for t in tables_info) == 0,
        "report_format": "classic_layout" if has_classic_layout else ("pbir" if has_pbir else "none"),
        "tables": tables_info,
        "total_rows": sum(t["rows"] for t in tables_info),
        "date_tables_skipped": date_tables,
        "measure_only_tables_skipped": measure_only_tables,
        "identifier_mappings": identifier_mappings,
        "relationships": rels,
        "measures": measures,
        "calculated_columns": calc_cols,
        "report_pages": report_pages,
        "supported_visuals_count": len(supported_visuals),
        "unsupported_visuals": unsupported_visuals,
        "power_query_m": factory_packager.detect_power_query_m(pbix_path),
    })


def _new_nodes(pre_uploaded: bool = True) -> list[dict[str, Any]]:
    nodes = []
    for nid, title, script, fn_name, retryable in PIPELINE_BLUEPRINT:
        status = "Completed" if (nid == "pbix_upload" and pre_uploaded) else "Pending"
        nodes.append({
            "id": nid,
            "title": title,
            "script": script,
            "function": fn_name,
            "status": status,
            "start_time": _now_iso() if status == "Completed" else None,
            "end_time": _now_iso() if status == "Completed" else None,
            "duration_ms": 0 if status == "Completed" else None,
            "input": None,
            "output": None,
            "logs": [],
            "error": None,
            "retryable": retryable,
        })
    return nodes


def create_migration_run(
    pbix_path: str,
    catalog: str,
    schema: str,
    scope: str,
    target_config: dict[str, Any],
    publish_dashboard: bool = True,
    selected_tables: Optional[list[str]] = None,
) -> dict[str, Any]:
    run_id = uuid.uuid4().hex[:12]
    run = {
        "run_id": run_id,
        "pbix_path": pbix_path,
        "pbix_name": os.path.basename(pbix_path),
        "catalog": catalog,
        "schema": schema.upper(),
        "scope": scope,  # full | data_only | dashboard_only | extract_only
        "publish_dashboard": publish_dashboard,
        "selected_tables": selected_tables,
        "workspace_host": target_config.get("server_hostname", ""),
        "status": "Running",
        "created_at": _now_iso(),
        "started_at": _now_iso(),
        "finished_at": None,
        "duration_ms": None,
        "nodes": _new_nodes(pre_uploaded=True),
        "extraction": None,
        "transfer": [],
        "dashboard": None,
        "deployment": None,
        "validation_report": None,
        "errors": [],
    }
    with _LOCK:
        runs = _load_runs()
        runs[run_id] = run
        _save_runs(runs)
        _CANCEL_FLAGS[run_id] = threading.Event()
    return run


def cancel_run(run_id: str) -> bool:
    ev = _CANCEL_FLAGS.get(run_id)
    if ev:
        ev.set()
        return True
    return False


def _run_node(run_id: str, node_id: str, input_info: Any, fn: Callable[[list[str]], Any]) -> Any:
    cancel_ev = _CANCEL_FLAGS.get(run_id)
    if cancel_ev and cancel_ev.is_set():
        raise InterruptedError("Migration cancelled by user.")

    t0 = time.perf_counter()
    started = _now_iso()

    def _start(r):
        for n in r["nodes"]:
            if n["id"] == node_id:
                n["status"] = "Running"
                n["start_time"] = started
                n["input"] = input_info
                n["error"] = None
                break

    _mutate_run(run_id, _start)
    logs: list[str] = []
    try:
        result = fn(logs)
        elapsed = int((time.perf_counter() - t0) * 1000)
        ended = _now_iso()

        def _done(r):
            for n in r["nodes"]:
                if n["id"] == node_id:
                    n["status"] = "Completed"
                    n["end_time"] = ended
                    n["duration_ms"] = elapsed
                    n["logs"] = logs
                    n["output"] = result if isinstance(result, (dict, list, str, int, float, bool)) else str(type(result).__name__)
                    break

        _mutate_run(run_id, _done)
        return result
    except Exception as exc:
        elapsed = int((time.perf_counter() - t0) * 1000)
        ended = _now_iso()
        err_msg = f"{type(exc).__name__}: {exc}"

        def _fail(r):
            for n in r["nodes"]:
                if n["id"] == node_id:
                    n["status"] = "Failed"
                    n["end_time"] = ended
                    n["duration_ms"] = elapsed
                    n["logs"] = logs
                    n["error"] = err_msg
                    break
            r["errors"].append({"node_id": node_id, "error": err_msg, "time": ended})

        _mutate_run(run_id, _fail)
        raise


def _skip_nodes(run_id: str, node_ids: list[str], reason: str) -> None:
    def _skip(r):
        for n in r["nodes"]:
            if n["id"] in node_ids and n["status"] == "Pending":
                n["status"] = "Skipped"
                n["logs"] = [reason]

    _mutate_run(run_id, _skip)


def execute_migration_background(run_id: str, target_config: dict[str, Any]) -> None:
    """Background worker executing the real 20-step migration pipeline."""
    t_all = time.perf_counter()
    run = get_run(run_id)
    if not run:
        return

    pbix_path = run["pbix_path"]
    catalog = run["catalog"]
    schema = run["schema"]
    scope = run["scope"]
    publish_dash = run["publish_dashboard"]

    do_data_transfer = scope in ("full", "data_only")
    do_dashboard = scope in ("full", "dashboard_only")

    inspection = None
    tables, rels, skipped, file_name = [], [], [], os.path.basename(pbix_path)
    transfer_records = []
    validation_problems, validation_warnings = [], []
    dash_info = None
    deploy_info = None

    try:
        # 2. PBIX File Inspection
        inspection = _run_node(
            run_id,
            "pbix_inspection",
            {"pbix_path": pbix_path},
            lambda logs: (
                logs.append(f"Inspecting archive {os.path.basename(pbix_path)}"),
                inspect_pbix_archive(pbix_path),
            )[1],
        )
        _mutate_run(run_id, lambda r: r.__setitem__("extraction", inspection))

        # 3. DataModel Extraction
        if inspection["has_datamodel"]:
            _run_node(
                run_id,
                "datamodel_extraction",
                {"has_datamodel": inspection["has_datamodel"]},
                lambda logs: (
                    logs.append("Opening VertiPaq DataModel via pbixray.PBIXRay"),
                    {"tables_detected": len(inspection["tables"]), "total_rows": inspection["total_rows"]},
                )[1],
            )

            # 4. Table & Metadata Extraction + 5. Identifier Sanitization + 6. DataFrame Generation
            def _extract_step(logs):
                nonlocal tables, rels, skipped, file_name
                tables, rels, skipped, file_name = lpd.extract(pbix_path)
                sel = run.get("selected_tables")
                if sel:
                    sel_set = set(sel)
                    tables = [t for t in tables if t["pbix"] in sel_set or t["db"] in sel_set]
                    active_names = {t["db"] for t in tables}
                    rels = [r for r in rels if r["from_t"] in active_names and r["to_t"] in active_names]
                    logs.append(f"Filtered to {len(tables)} user-selected table(s)")
                out_dir = os.path.join(ROOT_DIR, "generated_databricks", schema)
                lpd.write_artifacts(out_dir, catalog, schema, tables, rels, skipped)
                logs.append(f"Extracted {len(tables)} physical tables, {len(rels)} relationships, {len(skipped)} skipped tables")
                logs.append(f"Wrote SQL + name_mapping.csv to {out_dir}")
                return {"tables": len(tables), "relationships": len(rels), "skipped": len(skipped), "artifacts_dir": out_dir}

            _run_node(run_id, "table_metadata_extraction", {"pbix": file_name}, _extract_step)
            _run_node(
                run_id,
                "identifier_sanitization",
                {"rules": lpd.NAMING_SOURCE},
                lambda logs: (
                    logs.append(f"Applied {lpd.NAMING_SOURCE} to {len(tables)} tables"),
                    {"mappings_count": len(inspection["identifier_mappings"])},
                )[1],
            )
            _run_node(
                run_id,
                "dataframe_generation",
                {"tables": [t["db"] for t in tables]},
                lambda logs: (
                    logs.append(f"Prepared {len(tables)} typed pandas DataFrames ({sum(len(t['df']) for t in tables):,} total rows)"),
                    {"table_rows": {t["db"]: int(len(t["df"])) for t in tables}},
                )[1],
            )
        else:
            _skip_nodes(
                run_id,
                ["datamodel_extraction", "table_metadata_extraction", "identifier_sanitization", "dataframe_generation"],
                "No embedded DataModel found in PBIX (thin report or live connection).",
            )

        # Data Transfer Stages (7-11)
        if do_data_transfer and inspection["has_datamodel"]:
            cfg = {
                "server_hostname": re.sub(r"^https?://", "", target_config.get("server_hostname", "")).rstrip("/"),
                "http_path": target_config.get("http_path") or "",
                "access_token": target_config.get("access_token") or "",
                "auth_type": target_config.get("auth_type") or ("pat" if target_config.get("access_token") else "databricks-oauth"),
                "catalog": catalog,
                "staging_volume": target_config.get("staging_volume") or "",
            }
            conn = lpd.connect(cfg)
            cur = conn.cursor()
            try:
                staging_vol = cfg.get("staging_volume") or None
                if staging_vol:
                    parts = [p for p in staging_vol.strip("/").split("/") if p]
                    if len(parts) == 4 and parts[0].lower() == "volumes":
                        try:
                            cur.execute(f"CREATE VOLUME IF NOT EXISTS {lpd.q(parts[1])}.{lpd.q(parts[2])}.{lpd.q(parts[3])}")
                        except Exception:
                            staging_vol = None

                # 7. Parquet Generation & 8. Volume Upload (reported per stage)
                _run_node(
                    run_id,
                    "parquet_generation",
                    {"staging_volume": staging_vol or "disabled (direct INSERT)"},
                    lambda logs: (
                        logs.append("Parquet serialization with coerce_timestamps='us' ready" if staging_vol else "Skipping Parquet (batched INSERT mode)"),
                        {"mode": "parquet_copy_into" if staging_vol else "batched_insert"},
                    )[1],
                )
                if staging_vol:
                    _run_node(
                        run_id,
                        "databricks_volume_upload",
                        {"volume": staging_vol},
                        lambda logs: (
                            logs.append(f"Staging Volume verified: {staging_vol}"),
                            {"volume": staging_vol},
                        )[1],
                    )
                else:
                    _skip_nodes(run_id, ["databricks_volume_upload"], "No staging volume configured; using batched INSERTs.")

                # 9. Unity Catalog Table Creation
                def _create_tables(logs):
                    cur.execute(f"CREATE SCHEMA IF NOT EXISTS {lpd.q(catalog)}.{lpd.q(schema)} COMMENT {lpd.lit('Power BI model: ' + file_name)}")
                    logs.append(f"Schema {catalog}.{schema} ready")
                    ddls = []
                    for t in tables:
                        stmt = lpd.ddl(catalog, schema, t)
                        cur.execute(stmt)
                        ddls.append({"table": t["db"], "ddl": stmt})
                        logs.append(f"CREATE OR REPLACE TABLE {catalog}.{schema}.{t['db']}")
                    return {"created_tables": [t["db"] for t in tables], "ddls": ddls}

                _run_node(run_id, "uc_table_creation", {"catalog": catalog, "schema": schema}, _create_tables)

                # 10. COPY INTO / INSERT
                def _load_data(logs):
                    nonlocal transfer_records
                    for t in tables:
                        t0_tbl = time.perf_counter()
                        used_mode = "COPY INTO (Parquet)" if staging_vol else "Batched INSERT"
                        try:
                            n = lpd.write_table(cur, t["df"], t["columns"], catalog, schema, t["db"], staging_volume=staging_vol)
                        except Exception as vol_exc:
                            if staging_vol:
                                logs.append(f"{t['db']}: Volume/COPY INTO failed ({vol_exc}); falling back to Batched INSERT")
                                n = lpd.write_table(cur, t["df"], t["columns"], catalog, schema, t["db"], staging_volume=None)
                                used_mode = "Batched INSERT (Fallback)"
                            else:
                                raise
                        extracted_rows = int(len(t["df"]))
                        inserted_rows = int(n)
                        rec = {
                            "source_table": t["pbix"],
                            "target_table": f"{catalog}.{schema}.{t['db']}",
                            "rows_extracted": extracted_rows,
                            "rows_uploaded": inserted_rows,
                            "rows_inserted": inserted_rows,
                            "failed_records": max(0, extracted_rows - inserted_rows),
                            "file_size_bytes": int(t["df"].memory_usage(deep=True).sum()) if "COPY INTO" in used_mode else None,
                            "duration_ms": int((time.perf_counter() - t0_tbl) * 1000),
                            "mode": used_mode,
                            "status": "Loaded",
                            "validation_status": "Pending",
                        }
                        transfer_records.append(rec)
                        logs.append(f"{t['db']}: loaded {n:,} rows ({rec['mode']})")
                    _mutate_run(run_id, lambda r: r.__setitem__("transfer", transfer_records))
                    return {"tables_loaded": len(transfer_records), "total_rows": sum(r["rows_inserted"] for r in transfer_records)}

                _run_node(run_id, "copy_into_insert", {"tables": len(tables)}, _load_data)

                # 11. Data Validation
                row_comparison = []

                def _validate_data(logs):
                    nonlocal validation_problems, validation_warnings, row_comparison
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        validation_problems, validation_warnings = lpd.validate(cur, catalog, schema, tables, rels)
                    for line in buf.getvalue().splitlines():
                        if line.strip():
                            logs.append(line.strip())
                    # Build per-table validation status
                    prob_text = "\n".join(validation_problems)
                    for rec in transfer_records:
                        tbl_short = rec["target_table"].split(".")[-1]
                        has_err = f"{tbl_short}:" in prob_text
                        rec["validation_status"] = "Failed" if has_err else "Verified"
                        row_comparison.append({
                            "table": rec["target_table"],
                            "source_rows": rec["rows_extracted"],
                            "target_rows": rec["rows_inserted"],
                            "status": rec["validation_status"],
                        })
                    _mutate_run(run_id, lambda r: r.__setitem__("transfer", transfer_records))
                    if validation_problems:
                        raise RuntimeError("; ".join(validation_problems))
                    return {"problems": validation_problems, "warnings": validation_warnings, "row_comparison": row_comparison}

                _run_node(run_id, "data_validation", {"tables": len(tables), "relationships": len(rels)}, _validate_data)
            finally:
                cur.close()
                conn.close()
        else:
            _skip_nodes(
                run_id,
                ["parquet_generation", "databricks_volume_upload", "uc_table_creation", "copy_into_insert", "data_validation"],
                f"Skipped due to migration scope '{scope}'.",
            )

        # Dashboard Migration Stages (12-19)
        if do_dashboard and inspection["report_format"] in ("classic_layout", "pbir"):
            out_dash_dir = os.path.join(ROOT_DIR, "generated_dashboards", schema)

            def _extract_layout(logs):
                logs.append(f"Found {len(inspection['report_pages'])} report pages in Report/Layout")
                return {"pages": len(inspection["report_pages"])}

            _run_node(run_id, "report_layout_extraction", {"format": inspection["report_format"]}, _extract_layout)

            def _parse_visuals(logs):
                logs.append(f"Supported visuals: {inspection['supported_visuals_count']}, Unsupported: {len(inspection['unsupported_visuals'])}")
                return {"supported": inspection["supported_visuals_count"], "unsupported": len(inspection["unsupported_visuals"])}

            _run_node(run_id, "visual_query_parsing", {"pages": len(inspection["report_pages"])}, _parse_visuals)
            _run_node(
                run_id,
                "dax_measure_detection",
                {"model_measures": len(inspection["measures"])},
                lambda logs: (
                    logs.append(f"Detected {len(inspection['measures'])} DAX measures in DataModel"),
                    {"measures_count": len(inspection["measures"])},
                )[1],
            )

            lvdash_path, report_path, n_pages, n_ds, conv_report = [None] * 5

            def _build_dashboard(logs):
                nonlocal lvdash_path, report_path, n_pages, n_ds, conv_report, dash_info
                lvdash_path, report_path, n_pages, n_ds, conv_report = epd.convert_pbix_dashboard(
                    pbix_path, catalog, schema, out_dash_dir
                )
                lvdash_obj = json.load(open(lvdash_path, encoding="utf-8"))
                dash_info = {
                    "lvdash_path": lvdash_path,
                    "report_path": report_path,
                    "pages_count": n_pages,
                    "datasets_count": n_ds,
                    "datasets": lvdash_obj.get("datasets", []),
                    "pages": lvdash_obj.get("pages", []),
                    "migrated_visuals": conv_report["migrated"],
                    "skipped_visuals": conv_report["skipped"],
                    "measures_needing_translation": conv_report["measures_needing_translation"],
                    "lvdash_json": lvdash_obj,
                }
                _mutate_run(run_id, lambda r: r.__setitem__("dashboard", dash_info))
                logs.append(f"Generated {n_ds} SQL datasets across {n_pages} dashboard pages")

                # Validate referenced Unity Catalog tables exist when running dashboard_only against an existing schema
                if not do_data_transfer and target_config.get("server_hostname") and target_config.get("http_path"):
                    try:
                        vconn = lpd.connect({
                            "server_hostname": re.sub(r"^https?://", "", target_config.get("server_hostname", "")).rstrip("/"),
                            "http_path": target_config.get("http_path") or "",
                            "access_token": target_config.get("access_token") or "",
                            "auth_type": target_config.get("auth_type") or ("pat" if target_config.get("access_token") else "databricks-oauth"),
                            "catalog": catalog,
                        })
                        vcur = vconn.cursor()
                        try:
                            vcur.execute(f"SHOW TABLES IN {lpd.q(catalog)}.{lpd.q(schema)}")
                            existing_uc = {str(r[1]).upper() for r in vcur.fetchall() if r and len(r) > 1}
                            referenced = set()
                            pat = re.compile(rf"`?{re.escape(catalog)}`?\.`?{re.escape(schema)}`?\.`?([A-Za-z0-9_]+)`?", re.IGNORECASE)
                            for ds in lvdash_obj.get("datasets", []):
                                qtxt = ds.get("query") or "\n".join(ds.get("queryLines") or [])
                                for m_tbl in pat.findall(qtxt):
                                    referenced.add(m_tbl.upper())
                            missing_uc = sorted(referenced - existing_uc)
                            if missing_uc:
                                warn_msg = f"Missing Unity Catalog table(s) in {catalog}.{schema}: {', '.join(missing_uc)} (run Data Layer Transfer or target the existing schema)"
                                logs.append(f"WARNING: {warn_msg}")
                                validation_warnings.append(warn_msg)
                            else:
                                logs.append(f"Verified all {len(referenced)} referenced table(s) exist in {catalog}.{schema}")
                        finally:
                            vcur.close()
                            vconn.close()
                    except Exception as uc_exc:
                        logs.append(f"Skipped UC table existence check: {uc_exc}")

                return {"datasets": n_ds, "pages": n_pages}

            _run_node(run_id, "sql_query_generation", {"catalog": catalog, "schema": schema}, _build_dashboard)
            _run_node(
                run_id,
                "lakeview_widget_conversion",
                {"visuals": len(conv_report["migrated"])},
                lambda logs: (
                    logs.append(f"Converted {len(conv_report['migrated'])} visuals; skipped {len(conv_report['skipped'])} unsupported visuals"),
                    {"migrated": len(conv_report["migrated"]), "skipped": len(conv_report["skipped"])},
                )[1],
            )
            _run_node(
                run_id,
                "dashboard_json_generation",
                {"out_dir": out_dash_dir},
                lambda logs: (
                    logs.append(f"Wrote {lvdash_path}"),
                    {"lvdash_path": lvdash_path},
                )[1],
            )

            # 18 & 19. Lakeview Dashboard Creation & Publishing (with automatic fallback to local .lvdash.json)
            if target_config.get("server_hostname"):
                def _create_and_publish(logs):
                    nonlocal deploy_info
                    tmp_cfg_path = os.path.join(DATA_DIR, f"_tmp_{run_id}.json")
                    with open(tmp_cfg_path, "w", encoding="utf-8") as tf:
                        json.dump(target_config, tf)
                    try:
                        url, dash_id, pre_snap = epd.push_dashboard_to_databricks(
                            lvdash_path, schema, config_path=tmp_cfg_path, publish=publish_dash, return_snapshot=True
                        )
                        deploy_info = {
                            "workspace": target_config.get("server_hostname"),
                            "catalog": catalog,
                            "schema": schema,
                            "created_tables": [t["db"] for t in tables],
                            "dashboard_id": dash_id,
                            "dashboard_url": url,
                            "creation_status": "Created",
                            "publishing_status": "Published" if publish_dash else "Draft",
                            "pre_change_snapshot": pre_snap,
                        }
                        logs.append(f"Lakeview dashboard created: id={dash_id}" + (" (pre-change snapshot saved)" if pre_snap else ""))
                    except Exception as api_exc:
                        logs.append(f"Lakeview API push failed ({api_exc}); falling back to local .lvdash.json artifact for manual Databricks import")
                        validation_warnings.append(f"Lakeview API fallback triggered: {api_exc}")
                        deploy_info = {
                            "workspace": target_config.get("server_hostname"),
                            "catalog": catalog,
                            "schema": schema,
                            "created_tables": [t["db"] for t in tables],
                            "dashboard_id": None,
                            "dashboard_url": None,
                            "creation_status": "Fallback (.lvdash.json)",
                            "publishing_status": "Manual Import",
                        }
                    finally:
                        if os.path.exists(tmp_cfg_path):
                            os.remove(tmp_cfg_path)
                    _mutate_run(run_id, lambda r: r.__setitem__("deployment", deploy_info))
                    return deploy_info

                _run_node(run_id, "lakeview_dashboard_creation", {"workspace": target_config.get("server_hostname")}, _create_and_publish)
                if publish_dash and deploy_info and deploy_info.get("dashboard_url"):
                    _run_node(
                        run_id,
                        "dashboard_publishing",
                        {"dashboard_id": deploy_info["dashboard_id"]},
                        lambda logs: (
                            logs.append(f"Published dashboard at {deploy_info['dashboard_url']}"),
                            {"url": deploy_info["dashboard_url"]},
                        )[1],
                    )
                else:
                    _skip_nodes(
                        run_id,
                        ["dashboard_publishing"],
                        "Skipped: dashboard in fallback local .lvdash.json mode or publish disabled.",
                    )
            else:
                _skip_nodes(run_id, ["lakeview_dashboard_creation", "dashboard_publishing"], "No Databricks workspace host configured.")
        else:
            reason = (
                f"Skipped due to migration scope '{scope}'."
                if not do_dashboard
                else f"Report format '{inspection['report_format']}' does not have classic Report/Layout."
            )
            _skip_nodes(
                run_id,
                [
                    "report_layout_extraction",
                    "visual_query_parsing",
                    "dax_measure_detection",
                    "sql_query_generation",
                    "lakeview_widget_conversion",
                    "dashboard_json_generation",
                    "lakeview_dashboard_creation",
                    "dashboard_publishing",
                ],
                reason,
            )

        # 20. Final Migration Report
        def _final_report(logs):
            data_parity = "Verified" if (do_data_transfer and not validation_problems) else ("Not Run" if not do_data_transfer else "Failed")
            structural_parity = "Verified" if tables else "Empty"
            dax_pending = len(dash_info["measures_needing_translation"]) if dash_info else len(inspection["measures"])
            semantic_parity = "Partial (DAX measures require translation)" if dax_pending > 0 else "Verified"
            visual_parity = (
                "Partial"
                if (dash_info and (dash_info["skipped_visuals"] or inspection["report_format"] != "classic_layout"))
                else ("Verified" if dash_info else "Not Applicable")
            )
            rep = {
                "data_parity": data_parity,
                "structural_parity": structural_parity,
                "semantic_parity": semantic_parity,
                "visual_parity": visual_parity,
                "tables_migrated": len(transfer_records),
                "total_rows_migrated": sum(r["rows_inserted"] for r in transfer_records),
                "relationships_count": len(rels),
                "validation_problems": validation_problems,
                "validation_warnings": validation_warnings,
                "visuals_migrated": len(dash_info["migrated_visuals"]) if dash_info else 0,
                "visuals_skipped": len(dash_info["skipped_visuals"]) if dash_info else len(inspection["unsupported_visuals"]),
                "dax_measures_flagged": dax_pending,
                "datasets_generated": dash_info["datasets_count"] if dash_info else 0,
                "row_comparison": [
                    {
                        "table": rec["target_table"],
                        "source_rows": rec["rows_extracted"],
                        "target_rows": rec["rows_inserted"],
                        "status": rec.get("validation_status", "Unknown"),
                    }
                    for rec in transfer_records
                ],
                "dashboard_url": deploy_info["dashboard_url"] if deploy_info else None,
            }
            _mutate_run(run_id, lambda r: r.__setitem__("validation_report", rep))
            logs.append(f"Final parity: Data={data_parity}, Structural={structural_parity}, Semantic={semantic_parity}, Visual={visual_parity}")
            return rep

        _run_node(run_id, "final_migration_report", {"run_id": run_id}, _final_report)

        total_ms = int((time.perf_counter() - t_all) * 1000)
        _mutate_run(
            run_id,
            lambda r: (
                r.__setitem__("status", "Completed"),
                r.__setitem__("finished_at", _now_iso()),
                r.__setitem__("duration_ms", total_ms),
            ),
        )
    except InterruptedError:
        total_ms = int((time.perf_counter() - t_all) * 1000)
        _mutate_run(
            run_id,
            lambda r: (
                r.__setitem__("status", "Cancelled"),
                r.__setitem__("finished_at", _now_iso()),
                r.__setitem__("duration_ms", total_ms),
            ),
        )
    except Exception:
        total_ms = int((time.perf_counter() - t_all) * 1000)
        _mutate_run(
            run_id,
            lambda r: (
                r.__setitem__("status", "Failed"),
                r.__setitem__("finished_at", _now_iso()),
                r.__setitem__("duration_ms", total_ms),
            ),
        )
    finally:
        _CANCEL_FLAGS.pop(run_id, None)


def delete_run(run_id: str) -> bool:
    with _LOCK:
        runs = _load_runs()
        if run_id not in runs:
            return False
        del runs[run_id]
        _save_runs(runs)
        return True


def get_sql_artifacts(schema: str) -> dict[str, Any]:
    out_dir = os.path.join(ROOT_DIR, "generated_databricks", schema.upper())
    sql_path = os.path.join(out_dir, "01_create_tables.sql")
    mapping_path = os.path.join(out_dir, "name_mapping.csv")
    rels_path = os.path.join(out_dir, "relationships.json")
    return {
        "schema": schema.upper(),
        "sql_path": sql_path if os.path.exists(sql_path) else None,
        "create_tables_sql": open(sql_path, "r", encoding="utf-8").read() if os.path.exists(sql_path) else None,
        "name_mapping_csv": open(mapping_path, "r", encoding="utf-8").read() if os.path.exists(mapping_path) else None,
        "relationships_json": json.load(open(rels_path, "r", encoding="utf-8")) if os.path.exists(rels_path) else None,
    }


def build_csv_report(run: dict[str, Any]) -> str:
    import csv as _csv
    buf = io.StringIO()
    w = _csv.writer(buf)
    w.writerow(["section", "item", "status", "details", "count"])
    rep = run.get("validation_report") or {}
    for k in ("data_parity", "structural_parity", "semantic_parity", "visual_parity"):
        w.writerow(["parity", k, rep.get(k, "Unknown"), "", ""])
    for t in run.get("transfer") or []:
        w.writerow([
            "table_transfer",
            t.get("target_table", ""),
            t.get("status", ""),
            t.get("mode", ""),
            t.get("rows_inserted", 0),
        ])
    dash = run.get("dashboard") or {}
    for v in dash.get("migrated_visuals") or []:
        w.writerow(["visual_migrated", v.get("title") or v.get("pbi_type", ""), "Migrated", v.get("db_type", ""), 1])
    for v in dash.get("skipped_visuals") or []:
        w.writerow(["visual_skipped", v.get("title") or v.get("visualType", ""), "Skipped", v.get("reason", "Unsupported"), 1])
    for m in dash.get("measures_needing_translation") or []:
        m_label = f"{m.get('dataset', '')}: {m.get('measure', '')}" if isinstance(m, dict) else str(m)
        w.writerow(["dax_measure", m_label, "Needs Translation", "DAX measure flagged in visual query", 1])
    return buf.getvalue()


def compute_overview_metrics() -> dict[str, Any]:
    runs = list_runs()
    total = len(runs)
    successful = sum(1 for r in runs if r.get("status") == "Completed")
    failed = sum(1 for r in runs if r.get("status") == "Failed")
    running = sum(1 for r in runs if r.get("status") == "Running")
    cancelled = sum(1 for r in runs if r.get("status") == "Cancelled")
    pbix_files = len({r.get("pbix_name") for r in runs if r.get("pbix_name")})

    tables_migrated = sum(len(r.get("transfer") or []) for r in runs)
    visuals_converted = sum(len((r.get("dashboard") or {}).get("migrated_visuals") or []) for r in runs)
    dashboards_published = sum(
        1 for r in runs if (r.get("deployment") or {}).get("publishing_status") == "Published"
    )
    finished_durations = [r["duration_ms"] for r in runs if isinstance(r.get("duration_ms"), (int, float))]
    avg_duration_ms = int(sum(finished_durations) / len(finished_durations)) if finished_durations else None

    recent_errors = []
    for r in runs:
        for err in r.get("errors") or []:
            recent_errors.append({
                "run_id": r["run_id"],
                "pbix_name": r.get("pbix_name"),
                "node_id": err.get("node_id"),
                "error": err.get("error"),
                "time": err.get("time"),
            })
    recent_errors = recent_errors[:10]

    recent_activity = [
        {
            "run_id": r["run_id"],
            "pbix_name": r.get("pbix_name"),
            "catalog": r.get("catalog"),
            "schema": r.get("schema"),
            "scope": r.get("scope"),
            "status": r.get("status"),
            "duration_ms": r.get("duration_ms"),
            "created_at": r.get("created_at"),
            "tables_count": len((r.get("extraction") or {}).get("tables") or []),
            "visuals_count": len((r.get("dashboard") or {}).get("migrated_visuals") or []),
        }
        for r in runs[:10]
    ]

    return {
        "total_migrations": total,
        "successful_migrations": successful,
        "failed_migrations": failed,
        "running_migrations": running,
        "cancelled_migrations": cancelled,
        "total_pbix_processed": pbix_files,
        "tables_migrated": tables_migrated,
        "visuals_converted": visuals_converted,
        "dashboards_published": dashboards_published,
        "success_rate": round((successful / total) * 100, 1) if total > 0 else None,
        "avg_duration_ms": avg_duration_ms,
        "recent_errors": recent_errors,
        "recent_activity": recent_activity,
    }
