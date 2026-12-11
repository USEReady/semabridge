"""The pbix files of a project with several pbix models, and replacing ONE of them.

A multi-pbix project keeps its files in ``source.models`` (upload paths, one model
per file) and each file's model key in ``source.model_views`` ({path: key}). The key
(e.g. ``ARTIFICIAL_INTELLIGENCE_SAMPLE_2``) is what deploys, Genie spaces, name
prefixes, source confirmations and renames are tied to, so replacing a file must
keep it:

* only that entry's path changes (in ``source.models`` and ``model_views``);
* the new file must have the SAME name as the old one (upload prefix aside) -- a
  different name would be a different model, which is refused here;
* the config is saved as a new version (restorable), through the one config writer.

Databricks projects only (Snowflake's settings and paths are unchanged).
``ProjectSourceSet`` is pure (no I/O); the service functions do the reading and saving.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from semabridge.domain.exceptions import NotFoundError, ValidationError

logger = logging.getLogger(__name__)


def _clean_name(path: str) -> str:
    """The file's name without the upload prefix or extension, case-folded."""
    from semabridge.utils.identifiers import clean_pbix_model_name

    text = str(path or "").replace("\\", "/")
    return (clean_pbix_model_name(text) or Path(text).stem).strip().lower()


def _display_name(path: str) -> str:
    """The file name as uploaded (upload prefix removed)."""
    import re

    name = Path(str(path or "").replace("\\", "/")).name
    return re.sub(r"^[0-9a-f]{32}_", "", name, flags=re.IGNORECASE)


@dataclass(frozen=True)
class SourceEntry:
    model_key: str          # the model's stable key (model_views value)
    path: str               # the stored upload path
    file_name: str          # as uploaded, without the upload prefix

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"model_key": self.model_key, "path": self.path, "file_name": self.file_name}
        try:
            stat = Path(self.path).stat()
            out["uploaded_at"] = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
            out["size_bytes"] = stat.st_size
            out["exists"] = True
        except OSError:
            out["exists"] = False
        return out


class ProjectSourceSet:
    """The project's pbix files as stored in its config. Immutable: ``replace`` returns
    a NEW config and never changes the one it was built from."""

    def __init__(self, config: Dict[str, Any]) -> None:
        self._config = config if isinstance(config, dict) else {}
        source = self._config.get("source")
        self._source: Dict[str, Any] = source if isinstance(source, dict) else {}

    # --- reading -------------------------------------------------------------------------------

    @property
    def kind(self) -> str:
        """``multi`` (several pbix files), ``single`` (one pbix), or ``other``."""
        if str(self._source.get("type") or "").strip().lower() != "pbix":
            return "other"
        return "multi" if self._paths() else "single"

    def _paths(self) -> List[str]:
        from semabridge.utils.project_models import model_entry_key

        return [k for k in (model_entry_key(e) for e in self._source.get("models") or []) if k]

    def _views(self) -> Dict[str, str]:
        views = self._source.get("model_views")
        return {str(k): str(v) for k, v in views.items()} if isinstance(views, dict) else {}

    def entries(self) -> List[SourceEntry]:
        """One entry per file, in project order, with its model key (the saved one;
        otherwise the name the run would give it)."""
        from semabridge.utils.project_models import assign_model_view_names

        if self.kind != "multi":
            return []
        views = self._views() or assign_model_view_names(self._source)
        return [SourceEntry(model_key=views.get(p) or _clean_name(p).upper(), path=p, file_name=_display_name(p))
                for p in self._paths()]

    def entry(self, model_key: str) -> SourceEntry:
        for e in self.entries():
            if e.model_key.lower() == str(model_key or "").strip().lower():
                return e
        raise NotFoundError(f"This project has no pbix model '{model_key}'")

    # --- replacing -----------------------------------------------------------------------------

    def check_replacement(self, model_key: str, new_file_name: str) -> SourceEntry:
        """The entry to replace; refuses another file name (that would be a new model)."""
        if self.kind != "multi":
            raise ValidationError("Replacing one file applies to projects with several pbix files")
        old = self.entry(model_key)
        if _clean_name(new_file_name) != _clean_name(old.path):
            raise ValidationError(
                f"The new file must have the same name as {old.file_name} (you uploaded {_display_name(new_file_name)}). "
                "A pbix with another name is a different model: it would get new views and a new Genie space. "
                "Rename the file to the same name and try again.")
        return old

    def replace(self, model_key: str, new_path: str) -> Dict[str, Any]:
        """A NEW config with that model's file replaced by ``new_path``: the entry in
        ``source.models`` and its ``model_views`` key change; the model key and every
        other model stay exactly as they were."""
        old = self.check_replacement(model_key, new_path)
        new_path = str(new_path).replace("\\", "/")
        old_norm = old.path.replace("\\", "/")
        cfg = copy.deepcopy(self._config)
        source = cfg["source"]
        models = []
        for e in source.get("models") or []:
            if isinstance(e, dict):
                e = dict(e)
                for k in ("pbixPath", "pbix_path", "model_path", "path", "source_path", "file_path"):
                    if str(e.get(k) or "").replace("\\", "/") == old_norm:
                        e[k] = new_path
                models.append(e)
            else:
                models.append(new_path if str(e).replace("\\", "/") == old_norm else e)
        source["models"] = models
        views = dict(self._views())
        if views or old.model_key:
            views.pop(old.path, None)
            views[new_path] = old.model_key
            # keep the project's model order in the mapping
            order = ProjectSourceSet(cfg)._paths()
            source["model_views"] = {p: views[p] for p in order if p in views}
            if isinstance(cfg.get("model_views"), dict):          # a top-level copy (older writer)
                cfg["model_views"] = dict(source["model_views"])
        return cfg


# --- service ------------------------------------------------------------------------------------

def _load_config(project_id: str) -> Dict[str, Any]:
    from semabridge.api.services.project_config_store import get_project_config_text

    text = get_project_config_text(project_id) or ""
    try:
        parsed = yaml.safe_load(text) if text else {}
    except Exception as exc:
        raise ValidationError(f"The project configuration can't be read: {exc}") from None
    return parsed if isinstance(parsed, dict) else {}


def _require_databricks(config: Dict[str, Any]) -> None:
    target = config.get("target") if isinstance(config.get("target"), dict) else {}
    targets = config.get("targets")
    first = targets[0] if isinstance(targets, list) and targets and isinstance(targets[0], dict) else {}
    kind = str((target or {}).get("type") or first.get("type") or "").strip().lower()
    if kind != "databricks":
        raise ValidationError("Replacing one pbix file is available for Databricks projects")


def list_pbix_sources(project_id: str) -> Dict[str, Any]:
    config = _load_config(project_id)
    sources = ProjectSourceSet(config)
    return {"kind": sources.kind, "files": [e.as_dict() for e in sources.entries()]}


def replace_pbix_source(project_id: str, model_key: str, upload: Any, user_id: Optional[str] = None) -> Dict[str, Any]:
    """Replace one model's pbix file (same file name). Returns the new entry and the
    saved config text (the page reloads it, so a later Save never writes the old file back)."""
    from semabridge.api.services.pbix_service import _save_uploaded_pbix_file
    from semabridge.api.services.project_config_store import get_project_config_text, save_project_config
    from semabridge.utils.upload_storage import upload_storage_root

    pid = str(project_id or "").strip()
    if not pid or pid in {".", ".."} or Path(pid).name != pid or "\\" in pid:
        raise ValidationError("Invalid project id")
    config = _load_config(pid)
    _require_databricks(config)
    sources = ProjectSourceSet(config)
    old = sources.check_replacement(model_key, str(getattr(upload, "filename", "") or ""))   # before storing anything
    saved = _save_uploaded_pbix_file(upload, upload_storage_root() / "projects" / pid)
    try:
        new_config = sources.replace(old.model_key, str(saved))
        save_project_config(pid, yaml.safe_dump(new_config, sort_keys=False, allow_unicode=False),
                            reason="replace_pbix", user_id=user_id)
    except BaseException:
        Path(saved).unlink(missing_ok=True)          # nothing half-done: the old file stays in use
        raise
    logger.info("pbix replaced: project=%s model=%s old=%s new=%s by=%s", pid, old.model_key, old.path, saved, user_id)
    entry = ProjectSourceSet(new_config).entry(old.model_key)
    return {"model_key": old.model_key, "replaced": old.as_dict(), "file": entry.as_dict(),
            "config_yaml": get_project_config_text(pid) or "",
            "next": "Run the check in step 5 for this model, then preview and deploy it."}
