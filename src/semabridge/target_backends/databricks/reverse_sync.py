"""Reverse sync for Databricks: changes made to deployed metric views IN DATABRICKS,
proposed back to Power BI -- UPGRADE-ONLY, like the Snowflake reverse sync, whose
helpers (DAX hint, TMSL script, PBIP reader / apply) are reused unchanged.

What changed is found the way drift finds it: each deployed, verified view's LIVE
definition against the definition SemaBridge deployed (its kept bundle). Per measure:

* added in Databricks            -> ADD_MEASURE (a DAX hint to review; applied only when approved)
* comment changed (non-empty)    -> UPDATE_DESCRIPTION
* new synonyms                   -> ADD_SYNONYM
* expression changed             -> REVIEW_EXPRESSION (reported, never applied: upgrade-only)
* removed in Databricks          -> REMOVED_IN_DATABRICKS (reported, never applied)

With a PBIP folder, a measure Power BI already has is not added again. Read-only:
nothing in Databricks or Power BI changes here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from semabridge.target_backends.databricks.deploy import definitions as D
from semabridge.target_backends.databricks.deploy.live import Live, LiveError


def _entries(text: Optional[str]) -> Dict[str, Dict[str, Any]]:
    if not text:
        return {}
    try:
        doc = yaml.safe_load(text)
    except Exception:
        return {}
    if not isinstance(doc, dict):
        return {}
    return {str(m.get("name")): m for m in doc.get("measures") or [] if isinstance(m, dict) and m.get("name")}


def _deployed_text(folders: Dict[int, str], revision: Optional[int], view: str) -> Optional[str]:
    folder = folders.get(int(revision)) if revision is not None else None
    if not folder:
        return None
    try:
        return (Path(folder) / "views" / str(int(revision)) / f"{view}.yaml").read_text(encoding="utf-8")
    except OSError:
        return None


def preview(project_id: str, model_key: str, live: Live, *, store: Any = None,
            pbip_path: Optional[str] = None) -> Dict[str, Any]:
    from semabridge.sync.reverse_sync import _build_tmsl_upgrade_script, _read_tmdl_model, _sql_to_dax_hint

    if store is None:
        from semabridge.target_backends.databricks.deploy import store as store_mod

        store = store_mod
    folders = {int(k): v for k, v in store.bundle_dirs(project_id, model_key).items()}
    existing_bi = (_read_tmdl_model(Path(pbip_path))["measures"] if pbip_path else {})
    upgrades: List[Dict[str, Any]] = []
    notes: List[str] = []
    checked = 0
    for fqn, entry in sorted(store.deploy_states(project_id, model_key, "view").items()):
        latest, verified = entry.get("latest") or {}, entry.get("verified")
        if not verified or latest.get("run_id") != verified.get("run_id") or not latest.get("verified"):
            notes.append(f"{fqn}: its latest deploy is not verified, so changes cannot be told apart")
            continue
        view = fqn.rsplit(".", 1)[-1]
        deployed = _entries(_deployed_text(folders, verified.get("plan_revision"), view))
        if not deployed:
            notes.append(f"{fqn}: the deployed definition is no longer kept, so changes cannot be told apart")
            continue
        try:
            info = live.table_info(fqn)
            body = D.live_body(live, fqn, info) if info else None
        except LiveError as exc:
            notes.append(f"{fqn}: could not be read ({exc})")
            continue
        if info is None:
            notes.append(f"{fqn}: no longer exists in Databricks")
            continue
        if body is None:
            notes.append(f"{fqn}: its live definition could not be read")
            continue
        checked += 1
        now = _entries(body)
        for name, m in sorted(now.items()):
            label = str(m.get("display_name") or name)
            base = {"metric_name": label, "measure": name, "source_view": fqn, "expression": str(m.get("expr") or "")}
            before = deployed.get(name)
            if before is None:
                if label.lower() in existing_bi:
                    continue                                 # Power BI already has it
                upgrades.append({**base, "action": "ADD_MEASURE", "safe_additive": True,
                                 "dax_expression": _sql_to_dax_hint(base["expression"]),
                                 "description": str(m.get("comment") or ""), "synonyms": list(m.get("synonyms") or []),
                                 "note": "added in Databricks; the DAX is a hint to review before applying"})
                continue
            if str(m.get("comment") or "").strip() and m.get("comment") != before.get("comment"):
                upgrades.append({**base, "action": "UPDATE_DESCRIPTION", "safe_additive": True,
                                 "description": str(m.get("comment")),
                                 "dax_expression": _sql_to_dax_hint(base["expression"])})
            new_syn = [s for s in (m.get("synonyms") or []) if s not in (before.get("synonyms") or [])]
            if new_syn:
                upgrades.append({**base, "action": "ADD_SYNONYM", "safe_additive": True, "synonyms": new_syn})
            if str(m.get("expr") or "") != str(before.get("expr") or ""):
                upgrades.append({**base, "action": "REVIEW_EXPRESSION", "safe_additive": False,
                                 "previous_expression": str(before.get("expr") or ""),
                                 "note": "the expression was changed in Databricks: review by hand (never applied)"})
        for name in sorted(set(deployed) - set(now)):
            upgrades.append({"action": "REMOVED_IN_DATABRICKS", "metric_name": str(deployed[name].get("display_name")
                                                                                  or name),
                             "measure": name, "source_view": fqn, "safe_additive": False,
                             "note": "removed in Databricks: Power BI is not changed (upgrade-only)"})
    applicable = [u for u in upgrades if u.get("safe_additive")]
    return {"databricks_connected": True, "views_checked": checked, "notes": notes, "pbip_path": pbip_path,
            "existing_bi_measures": len(existing_bi), "upgrade_count": len(upgrades), "upgrades": upgrades,
            "tmsl_script": _build_tmsl_upgrade_script(applicable)}
