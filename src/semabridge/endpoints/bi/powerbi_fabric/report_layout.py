"""PBIX ZIP Report/Layout Visual Binding & Display-Alias Extractor."""

from __future__ import annotations

import json
import logging
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

from semabridge.endpoints.data.core.naming import to_snake_identifier
from semabridge.sir import SIRVisualBinding, SIRVisualField

logger = logging.getLogger(__name__)


def parse_pbix_report_layout(
    pbix_path: Path,
) -> Tuple[List[SIRVisualBinding], Dict[Tuple[str, str], List[str]]]:
    """Extract real report visual bindings & chart field aliases from a .pbix ZIP layout."""
    bindings: List[SIRVisualBinding] = []
    aliases: Dict[Tuple[str, str], List[str]] = {}
    if not zipfile.is_zipfile(pbix_path):
        return bindings, aliases
    try:
        with zipfile.ZipFile(pbix_path, "r") as zf:
            if "Report/Layout" not in zf.namelist():
                return bindings, aliases
            raw_bytes = zf.read("Report/Layout")
            layout = json.loads(raw_bytes.decode("utf-16-le", errors="ignore").lstrip("\ufeff"))
    except (OSError, zipfile.BadZipFile, ValueError) as exc:
        logger.warning("PBIX report layout unreadable; visual bindings & report aliases not extracted: %s", exc)
        return bindings, aliases

    report_name = pbix_path.stem
    for sec in layout.get("sections") or []:
        page_name = str(sec.get("displayName") or sec.get("name") or "Page")
        for idx, vc in enumerate(sec.get("visualContainers") or []):
            try:
                cfg = json.loads(vc.get("config") or "{}")
            except ValueError as exc:
                logger.warning("PBIX visual %s on page '%s' has an unreadable config; skipped: %s", idx, page_name, exc)
                continue
            sv = cfg.get("singleVisual") or {}
            vtype = str(sv.get("visualType") or "visual")
            proto = sv.get("prototypeQuery") or {}
            from_map = {
                str(f.get("Name")): str(f.get("Entity"))
                for f in (proto.get("From") or [])
                if f.get("Name") and f.get("Entity")
            }
            col_rename_map = sv.get("columnProperties") or {}
            fields: List[SIRVisualField] = []
            for sel in proto.get("Select") or []:
                col_node = sel.get("Column") or sel.get("Measure")
                kind = "metric" if "Measure" in sel else "column"
                if not isinstance(col_node, dict):
                    continue
                prop = str(col_node.get("Property") or "")
                src_ref = str((col_node.get("Expression") or {}).get("SourceRef", {}).get("Source") or "")
                entity = from_map.get(src_ref, "")
                qname = str(sel.get("Name") or "")
                alias = str((col_rename_map.get(qname) or {}).get("displayName") or "").strip()
                if prop:
                    tid = to_snake_identifier(entity) if entity else None
                    fid = to_snake_identifier(prop)
                    fields.append(
                        SIRVisualField(
                            table_id=tid,
                            field_id=fid,
                            field_kind=kind,
                            visual_alias=alias,
                        )
                    )
                    if alias and alias.casefold() != prop.casefold():
                        aliases.setdefault((tid or "", fid), []).append(alias)
            if fields:
                bindings.append(
                    SIRVisualBinding(
                        report_name=report_name,
                        page_name=page_name,
                        visual_id=str(cfg.get("name") or f"v_{idx}"),
                        visual_title=vtype,
                        visual_type=vtype,
                        fields=tuple(fields),
                    )
                )
    return bindings, aliases

