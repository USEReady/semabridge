"""
BI Migration Factory packager & governance utilities (<300 lines):
  1. Clean .pbit assembler (strips DataModel/SecurityBindings, keeps schema/layout/resources).
  2. *_visual_spec.json extractor (visible pages, chart types, Power BI hex palette).
  3. Power Query (M) expression detector.
  4. Canonical SHA-256 plan locking & artifact checksums.
"""

import hashlib
import json
import os
import re
import zipfile
from typing import Any

M_PATTERNS = re.compile(
    r"\b(Table\.AddColumn|Table\.SelectRows|Table\.Combine|Table\.NestedJoin|Table\.Group|Table\.Pivot|Table\.Unpivot|Csv\.Document|Excel\.Workbook|Sql\.Database)\b"
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def lock_migration_plan(plan_payload: dict[str, Any], approver: str = "local-approver") -> dict[str, Any]:
    """Freeze a canonical JSON plan and compute its SHA-256 fingerprint."""
    canonical = json.dumps(plan_payload, sort_keys=True, separators=(",", ":"), default=str)
    digest = sha256_bytes(canonical.encode("utf-8"))
    return {
        "manifest_sha256": digest,
        "approver": approver,
        "canonical_plan": plan_payload,
    }


def verify_plan_lock(plan_payload: dict[str, Any], expected_sha256: str) -> bool:
    canonical = json.dumps(plan_payload, sort_keys=True, separators=(",", ":"), default=str)
    return sha256_bytes(canonical.encode("utf-8")) == expected_sha256


def detect_power_query_m(pbix_path: str) -> list[dict[str, str]]:
    """Detect Power Query (M) transformations inside DataModelSchema or DataMashup."""
    findings: list[dict[str, str]] = []
    if not os.path.exists(pbix_path):
        return findings
    with zipfile.ZipFile(pbix_path) as z:
        names = set(z.namelist())
        if "DataModelSchema" in names:
            try:
                raw = z.read("DataModelSchema").decode("utf-16-le", errors="ignore")
                obj = json.loads(raw)
                for tbl in (obj.get("model") or {}).get("tables") or []:
                    tname = tbl.get("name", "")
                    for part in tbl.get("partitions") or []:
                        expr = (part.get("source") or {}).get("expression")
                        expr_str = "\n".join(expr) if isinstance(expr, list) else str(expr or "")
                        hits = sorted(set(M_PATTERNS.findall(expr_str)))
                        if hits:
                            findings.append({"table": tname, "transforms": ", ".join(hits)})
            except Exception:
                pass
        if not findings and "DataMashup" in names:
            try:
                raw_bytes = z.read("DataMashup").decode("utf-8", errors="ignore")
                hits = sorted(set(M_PATTERNS.findall(raw_bytes)))
                if hits:
                    findings.append({"table": "(DataMashup)", "transforms": ", ".join(hits)})
            except Exception:
                pass
    return findings


def extract_visual_spec(pbix_path: str) -> dict[str, Any]:
    """Extract visible pages, chart types, and true Power BI hex palette into *_visual_spec.json."""
    pages_spec: list[dict[str, Any]] = []
    palette: list[str] = []
    theme_colors: dict[str, str] = {}

    with zipfile.ZipFile(pbix_path) as z:
        names = set(z.namelist())
        if "Report/Layout" in names:
            lay = json.loads(z.read("Report/Layout").decode("utf-16-le"))
            for res_name in names:
                if res_name.startswith("Report/StaticResources/") and res_name.endswith(".json"):
                    try:
                        th = json.loads(z.read(res_name).decode("utf-8"))
                        if isinstance(th.get("dataColors"), list):
                            palette = [c for c in th["dataColors"] if isinstance(c, str) and c.startswith("#")]
                        for k in ("background", "foreground", "tableAccent"):
                            if isinstance(th.get(k), str):
                                theme_colors[k] = th[k]
                    except Exception:
                        pass

            for sec in lay.get("sections", []):
                # Skip hidden tooltip pages
                if sec.get("visibility") == 1:
                    continue
                vis_items = []
                for vc in sec.get("visualContainers", []):
                    cfg = json.loads(vc.get("config", "{}"))
                    sv = cfg.get("singleVisual")
                    if not sv:
                        continue
                    vis_items.append({
                        "visualType": sv.get("visualType", ""),
                        "x": vc.get("x", 0),
                        "y": vc.get("y", 0),
                        "width": vc.get("width", 0),
                        "height": vc.get("height", 0),
                    })
                pages_spec.append({"name": sec.get("displayName") or "Untitled", "visuals": vis_items})

    return {
        "source_file": os.path.basename(pbix_path),
        "theme_palette": palette,
        "theme_colors": theme_colors,
        "visible_pages": pages_spec,
    }


def build_clean_package(pbix_path: str, out_dir: str) -> dict[str, Any]:
    """Create a clean metadata-only .pbit (no raw DataModel) and *_visual_spec.json with SHA-256."""
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(pbix_path))[0]
    clean_pbit = os.path.join(out_dir, f"{stem}.pbit")
    spec_path = os.path.join(out_dir, f"{stem}_visual_spec.json")

    skip_entries = {"DataModel", "SecurityBindings"}
    with zipfile.ZipFile(pbix_path, "r") as zin, zipfile.ZipFile(clean_pbit, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename in skip_entries:
                continue
            zout.writestr(item, zin.read(item.filename))

    spec = extract_visual_spec(pbix_path)
    with open(spec_path, "w", encoding="utf-8") as f:
        json.dump(spec, f, indent=2)

    return {
        "clean_pbit_path": clean_pbit,
        "clean_pbit_sha256": sha256_file(clean_pbit),
        "clean_pbit_bytes": os.path.getsize(clean_pbit),
        "visual_spec_path": spec_path,
        "visual_spec_sha256": sha256_file(spec_path),
    }
