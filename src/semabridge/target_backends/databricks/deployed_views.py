"""What is actually deployed and verified for one project / Power BI model.

Read-only. For each metric view whose LATEST deploy record is a verified state,
the exact YAML that was deployed is read from its deploy bundle
(``<out_dir>/views/<plan_revision>/``) and checked against the recorded body
hash. Used by the Genie space builder and Ask AI routing, so both see exactly
what Databricks holds -- not a newer, undeployed plan.

A view is left out (with a reason) when its latest change is not verified, its
bundle is no longer on disk (pruned), or the file does not match the record.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeployedItem:
    name: str
    display_name: str
    synonyms: Tuple[str, ...] = ()
    comment: str = ""


@dataclass(frozen=True)
class DeployedView:
    view: str                         # metric view name
    fqn: str                          # normalized catalog.schema.view
    readiness: str                    # real | structure_only | unbound
    plan_revision: int
    comment: str
    fields: Tuple[DeployedItem, ...]
    measures: Tuple[DeployedItem, ...]
    #: measure names the plan marked approximate; None when the plan of this
    #: revision is no longer available (then nothing can be labelled)
    approximate: Optional[Tuple[str, ...]] = None
    #: measures written by hand (custom expressions) or built on one
    custom: Tuple[str, ...] = ()


@dataclass
class DeployedModel:
    project_id: str
    model_key: str
    views: List[DeployedView] = field(default_factory=list)
    left_out: List[Dict[str, str]] = field(default_factory=list)    # {"fqn", "reason"}

    @property
    def display_name(self) -> str:
        return self.model_key or "Model"


def _items(entries: Any) -> Tuple[DeployedItem, ...]:
    out: List[DeployedItem] = []
    for e in entries or []:
        if not isinstance(e, dict) or not e.get("name"):
            continue
        out.append(DeployedItem(name=str(e["name"]), display_name=str(e.get("display_name") or e["name"]),
                                synonyms=tuple(str(s) for s in (e.get("synonyms") or []) if str(s).strip()),
                                comment=str(e.get("comment") or "")))
    return tuple(out)


def parse_view_yaml(text: str) -> Tuple[str, Tuple[DeployedItem, ...], Tuple[DeployedItem, ...]]:
    """(comment, fields, measures) of a metric view YAML body ("dimensions" is
    accepted as the older name of "fields")."""
    import yaml

    doc = yaml.safe_load(text) or {}
    if not isinstance(doc, dict):
        raise ValueError("metric view YAML is not a mapping")
    return (str(doc.get("comment") or ""), _items(doc.get("fields") or doc.get("dimensions")),
            _items(doc.get("measures")))


def _plan_of_revision(out_dir: Path, revision: int) -> Optional[Dict[str, Any]]:
    """The plan of exactly ``revision``: its write-once snapshot in the revision's
    bundle (``views/<revision>/plan.json``) when kept, else the recorded plan in
    ``out_dir`` when it is still that revision."""
    try:
        snap = json.loads((out_dir / "views" / str(int(revision)) / "plan.json").read_text(encoding="utf-8"))
        if isinstance(snap, dict):
            return snap
    except Exception:
        pass
    try:
        plan = json.loads((out_dir / "databricks_view_plan.json").read_text(encoding="utf-8"))
    except Exception:
        return None
    rev = (plan.get("meta") or {}).get("revision")
    return plan if rev is not None and int(rev) == int(revision) else None


def deployed_model(project_id: str, model_key: str, *, store: Any = None, base: Path = Path(".")) -> DeployedModel:
    """Raises when the deploy store cannot be read."""
    from semabridge.target_backends.databricks.guard import normalize_name

    if store is None:
        from semabridge.target_backends.databricks.deploy import store as store_mod

        store = store_mod
    result = DeployedModel(project_id=str(project_id), model_key=str(model_key or ""))
    states = store.deploy_states(project_id, model_key, "view")
    folders = store.bundle_dirs(project_id, model_key)
    manifests: Dict[int, Optional[Dict[str, Any]]] = {}
    plans: Dict[int, Optional[Dict[str, Any]]] = {}

    for fqn in sorted(states):
        entry = states[fqn]
        latest, verified = entry.get("latest") or {}, entry.get("verified")
        if latest.get("outcome") == "absent":
            # its model's claim was released: the view was removed from Databricks (history
            # stays; Genie, Ask AI and BI-Truth never use it again)
            result.left_out.append({"fqn": fqn, "reason": "it was removed from Databricks"})
            continue
        if not verified or latest.get("run_id") != verified.get("run_id") or not latest.get("verified"):
            result.left_out.append({"fqn": fqn, "reason": "its latest change is not verified"})
            continue
        revision = verified.get("plan_revision")
        folder = folders.get(int(revision)) if revision is not None else None
        if folder is None:
            result.left_out.append({"fqn": fqn, "reason": "no deploy bundle is recorded for it"})
            continue
        bundle = Path(base) / folder / "views" / str(int(revision))
        if int(revision) not in manifests:
            try:
                manifests[int(revision)] = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
            except Exception:
                manifests[int(revision)] = None
        manifest = manifests[int(revision)]
        if manifest is None:
            result.left_out.append({"fqn": fqn, "reason": f"its deploy bundle (revision {revision}) is no longer on "
                                                          "disk: deploy again"})
            continue
        item = next((v for v in manifest.get("views") or [] if normalize_name(v.get("fqn") or "") == fqn), None)
        if item is None:
            result.left_out.append({"fqn": fqn, "reason": "not in its deploy bundle"})
            continue
        try:
            raw = (bundle / str(item["file"])).read_bytes()
        except Exception:
            result.left_out.append({"fqn": fqn, "reason": "its deployed definition file is missing"})
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if digest != item.get("body_sha256") or (verified.get("body_sha256") and digest != verified["body_sha256"]):
            result.left_out.append({"fqn": fqn, "reason": "its definition file does not match the deploy record"})
            continue
        try:
            comment, fields, measures = parse_view_yaml(raw.decode("utf-8"))
        except Exception as exc:
            result.left_out.append({"fqn": fqn, "reason": f"its definition cannot be read: {type(exc).__name__}"})
            continue
        view_name = str(item.get("view") or fqn.rsplit(".", 1)[-1])
        if int(revision) not in plans:
            plans[int(revision)] = _plan_of_revision(Path(base) / folder, int(revision))
        plan = plans[int(revision)]
        approximate = None
        custom: Tuple[str, ...] = ()
        if plan is not None:
            pv = next((v for v in plan.get("views") or [] if v.get("name") == view_name), None)
            approximate = tuple(sorted(str(m.get("name")) for m in (pv or {}).get("measures") or []
                                       if m.get("semantic_status") == "approximate"))
            custom = tuple(sorted(str(m.get("name")) for m in (pv or {}).get("measures") or []
                                  if m.get("semantic_status") == "custom"))
        result.views.append(DeployedView(view=view_name, fqn=fqn, readiness=str(item.get("readiness") or "real"),
                                         plan_revision=int(revision), comment=comment, fields=fields,
                                         measures=measures, approximate=approximate, custom=custom))
    return result


def deployed_models(project_id: str, *, store: Any = None, base: Path = Path(".")) -> List[DeployedModel]:
    if store is None:
        from semabridge.target_backends.databricks.deploy import store as store_mod

        store = store_mod
    return [deployed_model(project_id, mk, store=store, base=base) for mk in store.deployed_model_keys(project_id)]
