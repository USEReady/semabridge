import asyncio
import json
import re
import time as _time
from pathlib import Path
from typing import Any, Dict, List

import yaml
from fastapi import Query
from starlette.responses import Response

from semabridge.api.services.project_shared import (
    _compat_clean_project_name,
    _compat_default_project_yaml,
    _compat_deleted_project_ids,
    _compat_ensure_loaded,
    _compat_folders,
    _compat_load_project_yaml_text,
    _compat_load_repo_yaml_text,
    _compat_mappings,
    _compat_now_iso,
    _compat_project_configs,
    _compat_project_payload,
    _compat_project_runs,
    _compat_project_schedules,
    _compat_project_snapshots,
    _compat_project_yaml_path,
    _compat_project_yaml_paths,
    _compat_projects,
    _compat_projects_dirs,
    _compat_run_snapshots,
    _compat_save_project_yaml_text,
    _compat_save_store,
    _compat_snapshot_groups,
    _compat_store_loaded,
    db_manager,
    logger,
)
from semabridge.api.services import project_config_store
from semabridge.api.services.project_config_store import (
    ConfigPersistenceError,
    get_project_config_text,
    save_project_config,
)

def _validate_payload_source_paths(payload: Any) -> None:
    """Reject local source paths (pbix_path, pbix_folder, ...) outside the
    file-access allow-list (raises the domain ``PermissionError`` -> 403)."""
    from semabridge.auth.file_access import validate_source_paths

    if isinstance(payload, (dict, list)):
        validate_source_paths(payload)


def _raise_if_store_failed() -> None:
    from semabridge.api.services.project_shared import _compat_raise_if_store_failed

    _compat_raise_if_store_failed()


from semabridge.domain.exceptions import NotFoundError, ValidationError

def _resolve_project_account_id(payload: dict) -> str | None:
    source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
    targets = payload.get("targets") if isinstance(payload.get("targets"), list) else []
    first_target = targets[0] if targets and isinstance(targets[0], dict) else {}
    account_id = (
        payload.get("account_id")
        or source.get("identity_id")
        or source.get("account_id")
        or target.get("identity_id")
        or target.get("account_id")
        or first_target.get("identity_id")
        or first_target.get("account_id")
    )
    token = str(account_id or "").strip()
    return token or None

def _upsert_project_in_orm(
    project_id: str, project: Dict[str, Any], payload: dict, *, only_if_changed: bool = False,
    strict: bool | None = None,
) -> None:
    """Create/update the projects row (the authority for the project; the
    in-memory entry is only its cache). ``only_if_changed`` (read paths): an
    existing row whose fields already match is left untouched -- no write,
    no ``last_updated`` bump, and a deleted project is never revived.
    Writes (create / patch) also store the decision metadata (owner, status,
    sync_mode, folder) and clear a delete tombstone. ``strict`` (default:
    writes yes, read paths no): a failure raises ProjectPersistenceError
    instead of being logged -- a write goes to the database first."""
    pid = str(project_id or "").strip()
    if not pid:
        return
    if strict is None:
        strict = not only_if_changed

    try:
        from semabridge.api.services.project_shared import _ensure_project_tables

        _ensure_project_tables()
        from datetime import datetime
        from semabridge.repository.orm.models import Project
        from semabridge.repository.orm.session_factory import db_manager as orm_db_manager

        source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
        project_name = str(project.get("name") or pid).strip() or pid
        workspace_id = str(
            source.get("workspace_id")
            or payload.get("workspace_id")
            or project.get("workspace_id")
            or ""
        ).strip() or None
        adapter = str(project.get("adapter") or source.get("type") or "fabric").strip() or "fabric"
        connection_tag = str(project.get("connection_tag") or "").strip() or None
        account_id = _resolve_project_account_id(payload)
        targets = payload.get("targets") if isinstance(payload.get("targets"), list) else []
        first_tgt = targets[0] if targets and isinstance(targets[0], dict) else {}
        target_db = str(
            project.get("database")
            or first_tgt.get("database")
            or first_tgt.get("catalog")
            or ""
        ).strip() or None
        target_schema = str(
            project.get("schema")
            or first_tgt.get("schema")
            or ""
        ).strip() or None

        with orm_db_manager.get_session() as session:
            existing = session.get(Project, pid)
            notification_email = str(project.get("notification_email") or "").strip() or None
            touches_email = notification_email is not None or "notification_email" in (payload or {})
            if existing is not None and only_if_changed and existing.deleted_at is not None:
                return
            if existing is not None and only_if_changed:
                unchanged = (
                    existing.name == project_name
                    and existing.workspace_id == workspace_id
                    and existing.adapter == adapter
                    and existing.account_id == account_id
                    and existing.connection_tag == connection_tag
                    and (not target_db or existing.database == target_db)
                    and (not target_schema or existing.schema == target_schema)
                    and (not touches_email or existing.notification_email == notification_email)
                )
                if unchanged:
                    return
            if existing is None:
                existing = Project(
                    project_id=pid,
                    name=project_name,
                )
                session.add(existing)

            existing.name = project_name
            existing.workspace_id = workspace_id
            existing.adapter = adapter
            existing.account_id = account_id
            existing.connection_tag = connection_tag
            if target_db:
                existing.database = target_db
            if target_schema:
                existing.schema = target_schema
            from datetime import timezone as _tz
            existing.last_updated = datetime.now(_tz.utc)
            if touches_email:
                existing.notification_email = notification_email
            if not only_if_changed:
                existing.deleted_at = None
                owner = str(project.get("owner_user_id") or project.get("user_id") or "").strip()
                if owner:
                    existing.owner_user_id = owner
                if str(project.get("status") or "").strip():
                    existing.status = str(project.get("status")).strip()
                sync_mode = str(project.get("sync_mode") or "").strip().lower()
                if sync_mode in {"copy", "upsert"}:
                    existing.sync_mode = sync_mode
                existing.folder_id = str(project.get("folder_id") or "")
            session.commit()
    except Exception as exc:
        if strict:
            from semabridge.api.services.project_shared import ProjectPersistenceError

            raise ProjectPersistenceError(f"Project {pid} could not be saved to the database: {exc}") from exc
        logger.warning("Failed to upsert ORM project %s: %s", pid, exc)

def _backfill_project_metadata(project_id: str, project: Dict[str, Any]) -> None:
    pid = str(project_id or "").strip()
    if not pid or not isinstance(project, dict):
        return

    raw_yaml = str(get_project_config_text(pid) or "").strip()
    parsed = {}
    if raw_yaml:
        try:
            parsed = yaml.safe_load(raw_yaml) or {}
        except Exception:
            parsed = {}

    source_cfg = parsed.get("source") if isinstance(parsed, dict) and isinstance(parsed.get("source"), dict) else {}
    target_cfg = parsed.get("target") if isinstance(parsed, dict) and isinstance(parsed.get("target"), dict) else {}
    targets_cfg = parsed.get("targets") if isinstance(parsed, dict) and isinstance(parsed.get("targets"), list) else []
    first_target_cfg = targets_cfg[0] if targets_cfg and isinstance(targets_cfg[0], dict) else {}

    changed = False

    if source_cfg and not isinstance(project.get("source_config"), dict):
        project["source_config"] = source_cfg
        changed = True
    if target_cfg and not isinstance(project.get("target"), dict):
        project["target"] = target_cfg
        changed = True
    if targets_cfg and not isinstance(project.get("targets"), list):
        project["targets"] = targets_cfg
        changed = True

    source_account_id = str(
        project.get("source_account_id")
        or source_cfg.get("identity_id")
        or source_cfg.get("account_id")
        or ""
    ).strip() or None
    target_account_id = str(
        project.get("target_account_id")
        or target_cfg.get("identity_id")
        or target_cfg.get("account_id")
        or first_target_cfg.get("identity_id")
        or first_target_cfg.get("account_id")
        or ""
    ).strip() or None
    account_id = str(
        project.get("account_id")
        or source_account_id
        or target_account_id
        or ""
    ).strip() or None

    for key, value in (
        ("source_account_id", source_account_id),
        ("target_account_id", target_account_id),
        ("account_id", account_id),
    ):
        if project.get(key) != value and value:
            project[key] = value
            changed = True

    if not project.get("workspace_id") and source_cfg.get("workspace_id"):
        project["workspace_id"] = str(source_cfg.get("workspace_id"))
        changed = True

    if changed:
        _compat_projects[pid] = project
        # Called from GET handlers: never rewrite the store synchronously.
        from semabridge.api.services.project_shared import _compat_mark_store_dirty
        _compat_mark_store_dirty()

    orm_payload = {
        "account_id": account_id,
        "workspace_id": project.get("workspace_id"),
        "source": source_cfg or project.get("source_config") or {},
        "target": target_cfg or project.get("target") or {},
        "targets": targets_cfg or project.get("targets") or [],
    }
    # Read path (GET project): write the projects row only when a field
    # actually differs from what is stored.
    _upsert_project_in_orm(pid, project, orm_payload, only_if_changed=True)

def _clear_project_mapping_cache(project_id: str) -> None:
    """Clear compat mapping cache entries for a project after config creation/save."""
    pid = str(project_id or "").strip()
    if not pid:
        return
    removed = 0
    for mapping_id, mapping in list(_compat_mappings.items()):
        if not isinstance(mapping, dict):
            continue
        if str(mapping.get("project_id") or "").strip() != pid:
            continue
        _compat_mappings.pop(mapping_id, None)
        removed += 1
    if removed:
        logger.info("Cleared %s cached mapping row(s) for project %s after config write", removed, pid)

def _delete_project_config_files(project_id: str) -> None:
    pid = str(project_id or "").strip()
    if not pid:
        return

    failures: List[str] = []
    for path in _compat_project_yaml_paths(pid):
        try:
            if path.exists() and path.is_file():
                path.unlink()
        except Exception as exc:
            logger.warning("Failed to delete project config file %s: %s", path, exc)
            failures.append(f"{path}: {exc}")

    remaining = [str(path) for path in _compat_project_yaml_paths(pid) if path.exists()]
    if failures or remaining:
        details = "; ".join(failures + [f"still exists: {path}" for path in remaining])
        raise RuntimeError(f"Failed to delete project config file(s) for {pid}: {details}")

def _delete_project_from_orm(project_id: str) -> None:
    """Soft-delete the project row (tombstone; its runs and snapshots are
    removed as before). Raises ProjectPersistenceError when it cannot be saved."""
    from semabridge.api.services.project_shared import _compat_soft_delete_project_in_db

    _compat_soft_delete_project_in_db(project_id)

def _project_display_name_from_cfg(project_cfg: Dict[str, Any], fallback: str) -> str:
    if not isinstance(project_cfg, dict):
        return fallback
    meta = project_cfg.get("project_metadata") if isinstance(project_cfg.get("project_metadata"), dict) else {}
    return _compat_clean_project_name(
        project_cfg.get("display_name") or meta.get("display_name") or meta.get("name") or project_cfg.get("project_name"),
        fallback,
    )

def _project_semantic_name(project: Dict[str, Any], fallback: str = "") -> str:
    if not isinstance(project, dict):
        return fallback
    return _compat_clean_project_name(
        project.get("semantic_name") or project.get("display_name") or project.get("name") or project.get("project_name"),
        fallback,
    )

def _project_semantic_key(project: Dict[str, Any], fallback: str = "") -> str:
    return _project_semantic_name(project, fallback).strip().casefold()

def _project_semantic_models_from_yaml(project_cfg: Dict[str, Any]) -> List[str]:
    if not isinstance(project_cfg, dict):
        return []

    names: List[str] = []

    def add_name(raw_value: Any) -> None:
        name = str(raw_value or "").strip()
        if name and name != "*" and name not in names:
            names.append(name)

    if isinstance(project_cfg.get("semantic_models"), list):
        for item in project_cfg.get("semantic_models"):
            add_name(item)

    if isinstance(project_cfg.get("models"), list):
        for item in project_cfg.get("models"):
            add_name(item)

    source_cfg = project_cfg.get("source") if isinstance(project_cfg.get("source"), dict) else {}
    if isinstance(source_cfg.get("models"), list):
        for item in source_cfg.get("models"):
            add_name(item)

    add_name(source_cfg.get("model"))

    if not names:
        top_level_model = project_cfg.get("model")
        if isinstance(top_level_model, str):
            add_name(top_level_model)

    return names

def _project_semantic_models(project: Dict[str, Any], project_id: str = "") -> List[str]:
    if not isinstance(project, dict):
        return []

    names: List[str] = []

    def extend_with(values: List[str]) -> None:
        for item in values:
            name = str(item or "").strip()
            if name and name not in names:
                names.append(name)

    if isinstance(project.get("semantic_models"), list):
        extend_with([str(item or "").strip() for item in project.get("semantic_models")])

    if isinstance(project.get("models"), list):
        extend_with([str(item or "").strip() for item in project.get("models")])

    if not names and isinstance(project.get("config_yaml"), str):
        try:
            parsed = yaml.safe_load(project.get("config_yaml") or "") or {}
        except Exception:
            parsed = {}
        extend_with(_project_semantic_models_from_yaml(parsed if isinstance(parsed, dict) else {}))

    if not names and project_id:
        config_yaml = _compat_project_configs.get(project_id)
        if isinstance(config_yaml, str) and config_yaml.strip():
            try:
                parsed = yaml.safe_load(config_yaml) or {}
            except Exception:
                parsed = {}
            extend_with(_project_semantic_models_from_yaml(parsed if isinstance(parsed, dict) else {}))

    if not names:
        source_cfg = project.get("source") if isinstance(project.get("source"), dict) else {}
        extend_with(_project_semantic_models_from_yaml({"source": source_cfg}))

    if not names and project_id:
        for snapshot in _compat_project_snapshots.get(project_id, []):
            if not isinstance(snapshot, dict):
                continue
            for key in ("semantic_name", "model_name", "display_name", "name", "unique_name"):
                value = str(snapshot.get(key) or "").strip()
                if value and value not in names:
                    names.append(value)
            sml_blob = snapshot.get("sml_blob") or snapshot.get("state")
            if isinstance(sml_blob, dict):
                for key in ("semantic_name", "model_name", "display_name", "name", "unique_name"):
                    value = str(sml_blob.get(key) or "").strip()
                    if value and value not in names:
                        names.append(value)
                nested_models = sml_blob.get("models") or sml_blob.get("datasets")
                if isinstance(nested_models, list):
                    for item in nested_models:
                        if isinstance(item, dict):
                            for key in ("semantic_name", "model_name", "display_name", "name", "unique_name"):
                                value = str(item.get(key) or "").strip()
                                if value and value not in names:
                                    names.append(value)
                        elif isinstance(item, str):
                            value = item.strip()
                            if value and value not in names:
                                names.append(value)

    return names

def _project_with_semantic_models(project: Dict[str, Any], project_id: str = "") -> Dict[str, Any]:
    enriched = dict(project or {})
    semantic_models = _project_semantic_models(enriched, project_id or str(enriched.get("id") or enriched.get("project_id") or ""))
    enriched["semantic_models"] = semantic_models
    enriched["model_count"] = len(semantic_models)
    return enriched

# The single physical schema every project used to land in when nobody made
# a deliberate choice -- either because the field was left blank, or because
# the create-project wizard's Snowflake-schema dropdown auto-selects the
# first schema Snowflake discovery returns (StepConnectorConfig.jsx), which
# in practice is always this one shared schema. Confirmed root cause of the
# 2026-09 cross-project physical-table contamination incident: unrelated
# projects' CTAS/SWAP steps silently destroying each other's columns. See
# incident_shared_schema_cross_project_contamination in project memory.
_LEGACY_SHARED_SNOWFLAKE_SCHEMA = "SEMABRIDGE_WORKSPACE"


def _default_snowflake_schema_for_project(project_id: str) -> str:
    """Per-project Snowflake schema name, so unrelated projects never again
    share physical tables. Deliberately still prefixed with the legacy
    shared-schema name (not a fresh convention) so existing grants scoped to
    that prefix keep working without a Snowflake-admin change."""
    from semabridge.utils.naming import to_alias
    safe = to_alias(str(project_id or ""))
    if not safe:
        return _LEGACY_SHARED_SNOWFLAKE_SCHEMA
    return f"{_LEGACY_SHARED_SNOWFLAKE_SCHEMA}_{safe}"


def _apply_default_snowflake_schema(parsed: Dict[str, Any], project_id: str) -> None:
    """Fill in a per-project Snowflake schema for any target that either
    left it blank or still carries the legacy shared value -- never a
    schema the user deliberately typed/selected to something else.

    Called ONLY from create_project_compat's own normalization pass
    (_normalize_new_project_config_yaml below) -- deliberately NOT from
    _normalize_project_config_yaml itself, which is also called every time
    an EXISTING project's config is viewed or saved
    (get_project_config_compat / save_project_config_compat). Applying this
    there would silently migrate an already-deployed project's target
    schema on a no-op view/save, which is exactly the "not now" existing-
    project migration this fix explicitly defers.
    """
    default_schema = _default_snowflake_schema_for_project(project_id)

    def _needs_default(target: Dict[str, Any]) -> bool:
        current = str(target.get("schema") or "").strip()
        return not current or current.upper() == _LEGACY_SHARED_SNOWFLAKE_SCHEMA

    target = parsed.get("target")
    if isinstance(target, dict) and str(target.get("type") or "").strip().lower() == "snowflake":
        if _needs_default(target):
            target["schema"] = default_schema

    targets = parsed.get("targets")
    if isinstance(targets, list):
        for entry in targets:
            if isinstance(entry, dict) and str(entry.get("type") or "").strip().lower() == "snowflake":
                if _needs_default(entry):
                    entry["schema"] = default_schema


def _normalize_project_config_yaml(
    project_id: str,
    yaml_text: str,
    default_name: str,
    owner_user_id: str | None = None,
) -> str:
    try:
        parsed = yaml.safe_load(yaml_text) or {}
    except Exception as exc:
        raise ValidationError(f"Invalid YAML content: {exc}")

    if not isinstance(parsed, dict):
        raise ValidationError("Project YAML must be an object mapping")

    display_name = _project_display_name_from_cfg(parsed, default_name)
    if not display_name:
        display_name = default_name

    parsed["project_id"] = project_id
    parsed["display_name"] = display_name
    # Multi-mode projects: every model gets its semantic view name once and
    # keeps it (source.model_views). Existing names are never changed; only
    # models without one (new project, or a model added later) get a name.
    source_cfg = parsed.get("source")
    if isinstance(source_cfg, dict):
        from semabridge.utils.project_models import assign_model_view_names, is_multi_mode
        from semabridge.utils.upload_storage import persist_source_uploads

        # Source files still in the OS temp dir (purged by the OS) are
        # copied to persistent storage before the paths are saved.
        persist_source_uploads(parsed)
        if is_multi_mode(source_cfg):
            source_cfg["model_views"] = assign_model_view_names(source_cfg)
    if not str(parsed.get("project_name") or "").strip():
        parsed["project_name"] = display_name or default_name
    normalized_owner = str(owner_user_id or parsed.get("owner_user_id") or "").strip()
    if normalized_owner:
        parsed["owner_user_id"] = normalized_owner
        metadata = parsed.get("project_metadata") if isinstance(parsed.get("project_metadata"), dict) else {}
        metadata["owner_user_id"] = normalized_owner
        parsed["project_metadata"] = metadata
    return yaml.safe_dump(parsed, sort_keys=False, allow_unicode=False)


def _normalize_new_project_config_yaml(
    project_id: str,
    yaml_text: str,
    default_name: str,
    owner_user_id: str | None = None,
) -> str:
    """create_project_compat's own normalization: everything
    _normalize_project_config_yaml does, plus defaulting a brand-new
    project's Snowflake schema to a per-project name. Kept separate from
    _normalize_project_config_yaml -- see _apply_default_snowflake_schema's
    docstring for why the schema default must never fire on an existing
    project's config view/save.
    """
    normalized = _normalize_project_config_yaml(project_id, yaml_text, default_name, owner_user_id)
    try:
        parsed = yaml.safe_load(normalized) or {}
    except Exception as exc:
        raise ValidationError(f"Invalid YAML content: {exc}")
    if not isinstance(parsed, dict):
        raise ValidationError("Project YAML must be an object mapping")
    # The per-project default schema (_apply_default_snowflake_schema) is
    # intentionally NOT applied: it silently redirected a new project's
    # explicitly chosen schema. A new project deploys to the schema it was
    # configured with, exactly as before.
    return yaml.safe_dump(parsed, sort_keys=False, allow_unicode=False)

def _project_discovery_entry(project_id: str, file_path: Path, project_cfg: Dict[str, Any]) -> Dict[str, Any]:
    source = project_cfg.get("source") if isinstance(project_cfg.get("source"), dict) else {}
    target = project_cfg.get("target") if isinstance(project_cfg.get("target"), dict) else {}
    if not target and isinstance(project_cfg.get("targets"), list) and project_cfg.get("targets"):
        first_target = project_cfg.get("targets")[0]
        if isinstance(first_target, dict):
            target = first_target

    display_name = _project_display_name_from_cfg(project_cfg, project_id)
    semantic_models = _project_semantic_models_from_yaml(project_cfg)
    entry = {
        "id": project_id,
        "project_id": project_id,
        "name": display_name,
        "display_name": display_name,
        "file_name": file_path.name,
        "file_path": str(file_path.resolve()).replace('\\', '/'),
        "source": source.get("type", "fabric"),
        "target_type": target.get("type", "snowflake"),
        "workspace_id": source.get("workspace_id", ""),
        "semantic_models": semantic_models,
        "model_count": len(semantic_models),
    }
    return entry

def _project_id_exists_anywhere(project_id: str) -> bool:
    pid = str(project_id or "").strip()
    if not pid:
        return False
    if pid in _compat_projects or pid in _compat_project_configs:
        return True
    try:
        if project_config_store.latest_config_row(pid) is not None:
            return True
    except Exception as exc:
        # Unknown is not "free": the caller may reuse this id for a new project.
        logger.warning("Could not check whether project id %s already has a stored config: %s", pid, exc)
    if str(_compat_load_project_yaml_text(pid) or "").strip():
        return True
    return any(path.exists() for path in _compat_project_yaml_paths(pid))

async def list_project_discovery_compat():
    await asyncio.to_thread(_compat_ensure_loaded)
    from semabridge.api.services.project_shared import _compat_deleted_ids

    deleted_ids = await asyncio.to_thread(_compat_deleted_ids)
    entries: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for projects_dir in _compat_projects_dirs():
        if not projects_dir.exists() or not projects_dir.is_dir():
            continue

        for file_path in sorted(projects_dir.glob("*.y*ml")):
            project_id = file_path.stem.strip()
            if (
                not project_id
                or project_id in seen
                or project_id in deleted_ids
                or project_id == "preview"
                or project_id.startswith("preview-")
            ):
                continue
            try:
                # Cache parsed discovery headers by (mtime_ns, size) using CSafeLoader to eliminate repeated YAML parsing latency
                cache = globals().setdefault("_DISCOVERY_FILE_CACHE", {})
                stat = file_path.stat()
                sig = (getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1e9)), stat.st_size)
                cached = cache.get(str(file_path))
                if cached and cached[0] == sig:
                    entries.append(dict(cached[1]))
                    seen.add(project_id)
                    continue
                file_text = await asyncio.to_thread(file_path.read_text, encoding="utf-8")
                yaml_loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
                project_cfg = await asyncio.to_thread(yaml.load, file_text, yaml_loader) or {}
                if not isinstance(project_cfg, dict):
                    continue
                entry = _project_discovery_entry(project_id, file_path, project_cfg)
                cache[str(file_path)] = (sig, dict(entry))
                entries.append(entry)
                seen.add(project_id)
            except Exception as exc:
                logger.warning("Failed to load project discovery entry %s: %s", file_path, exc)
    return entries

def _project_entry_from_db(project_id: str) -> Dict[str, Any] | None:
    """A cache entry for a project that exists in Postgres but not (yet) in
    this process's cache (e.g. created by another process)."""
    from semabridge.api.services.project_shared import _compat_get_project

    return _compat_get_project(project_id, _compat_projects)

async def list_projects_compat(limit: int = 200, offset: int = 0):
    """Compatibility: newfrontend expects a projects collection.

    Args:
        limit: Maximum number of projects to return (default 200 for backward compat).
        offset: Number of projects to skip (default 0).
    """
    await asyncio.to_thread(_compat_ensure_loaded)
    deduped: Dict[str, Dict[str, Any]] = {}

    # The project list comes from Postgres: the projects table merged with
    # every project that has a saved config version, minus the deleted
    # (tombstoned) ones. The decision metadata (status, folder, owner,
    # sync_mode) is overlaid from the rows; the in-memory cache only supplies
    # the remaining display fields.
    from semabridge.api.services.project_shared import (
        _compat_db_project_ids,
        _compat_deleted_ids,
        _compat_refresh_projects_from_db,
    )

    await asyncio.to_thread(_compat_refresh_projects_from_db)
    deleted_ids = await asyncio.to_thread(_compat_deleted_ids)
    db_ids = await asyncio.to_thread(_compat_db_project_ids)
    # Never hide a project the server has loaded but the database does not
    # list yet (e.g. a config whose import failed, or a YAML added since
    # startup): list the union, database order first.
    cache_ids = [
        str(p.get("id") or p.get("project_id") or "").strip()
        for p in _compat_projects.values()
        if isinstance(p, dict) and not p.get("is_transient_preview")
    ]
    db_ids = list(dict.fromkeys([*(db_ids or []), *cache_ids]))
    for pid in db_ids:
        if not pid or pid in deleted_ids or pid == "preview" or pid.startswith("preview-"):
            continue
        entry = _compat_projects.get(pid)
        if not isinstance(entry, dict):
            entry = await asyncio.to_thread(_project_entry_from_db, pid)
            if not entry:
                continue
        if entry.get("is_transient_preview"):
            continue
        deduped[pid] = entry

    # Slice paginated projects BEFORE calling _project_with_semantic_models so only the requested page is hydrated
    paged_projects = list(deduped.values())[offset: offset + limit]
    from semabridge.core.run_helpers import mask_project_for_display

    return [
        mask_project_for_display(
            _project_with_semantic_models(project, str(project.get("id") or project.get("project_id") or ""))
        )
        for project in paged_projects
    ]

async def create_project_compat(request: dict):
    """Compatibility: create in-memory project for UI continuity."""
    await asyncio.to_thread(_compat_ensure_loaded)
    payload = request or {}
    _validate_payload_source_paths(payload)
    payload_name = _compat_clean_project_name(payload.get("name"), "")
    src = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    src_type = (src.get("type") or payload.get("source_type") or "fabric").strip().lower()
    ws_id = str(src.get("workspace_id") or payload.get("workspace_id") or "").strip()

    # Always create a distinct project record for create requests.
    # Projects that target the same semantic model/workspace must not share
    # mapping state implicitly, because each project can have different naming.

    safe_name = re.sub(r'[^a-zA-Z0-9_]+', '-', payload_name.lower()).strip('-')
    default_id = f"proj-{safe_name}" if safe_name else f"proj-{int(_time.time() * 1000)}"
    requested_id = str(payload.get("id") or payload.get("project_id") or default_id).strip()
    project_id = requested_id or default_id
    requested_semantic_name = _project_semantic_name({"semantic_name": payload_name, "name": payload_name}, payload_name)

    # Acquire workspace DB lease to prevent race conditions during parallel creation
    import os
    lease_key = f"project_create_lease:{ws_id or 'default'}"
    from semabridge.core.run_coordination import acquire_lease, release_leases
    from fastapi import HTTPException
    from semabridge.repository.orm.session_factory import db_manager
    from semabridge.repository.orm.models import Project
    from sqlalchemy import func, or_

    lease_holder_id = f"create_{os.getpid()}_{_time.time()}"
    acquired = False
    for _ in range(25):
        lease_res = acquire_lease(lease_key, run_id=lease_holder_id, holder=lease_holder_id)
        if lease_res and getattr(lease_res, "acquired", True):
            acquired = True
            break
        await asyncio.sleep(0.1)

    try:
        # Fabric re-discovery reuses existing project for the same semantic model
        is_fabric = str(src.get("type") or "").lower() == "fabric"
        existing_project_id = None
        existing_project = None
        if is_fabric:
            entries = _compat_projects.items() if isinstance(_compat_projects, dict) else [(p.get("id"), p) for p in _compat_projects if isinstance(p, dict)]
            for candidate_id, candidate in entries:
                if not isinstance(candidate, dict) or candidate_id in _compat_deleted_project_ids:
                    continue
                if _project_semantic_key(candidate, candidate_id) == requested_semantic_name.strip().casefold():
                    existing_project_id = candidate_id
                    existing_project = candidate
                    break

        if existing_project_id:
            project_id = existing_project_id
            project = dict(existing_project or {})
            project.update(_compat_project_payload(project_id, payload))
            project["semantic_name"] = requested_semantic_name
            project["name"] = requested_semantic_name
            project["display_name"] = requested_semantic_name
            await asyncio.to_thread(_upsert_project_in_orm, project_id, project, payload)
            _compat_deleted_project_ids.discard(project_id)
            _compat_projects[project_id] = project
            return project

        # 1. Name and ID clash check against DB and cache (no silent milliseconds suffix!)
        name_norm = payload_name.strip().casefold()
        existing_match = None

        try:
            with db_manager.get_session() as session:
                row = session.query(Project).filter(
                    or_(
                        func.lower(Project.name) == name_norm,
                        func.lower(Project.project_id) == project_id.casefold(),
                        func.lower(Project.project_id) == default_id.casefold(),
                    ),
                    Project.deleted_at.is_(None),
                ).first()
                if row:
                    existing_match = (row.project_id, row.name)
        except Exception as exc:
            logger.debug("Project name/id existence check error: %s", exc)

        if not existing_match:
            entries = _compat_projects.items() if isinstance(_compat_projects, dict) else [(p.get("id"), p) for p in _compat_projects if isinstance(p, dict)]
            for candidate_id, candidate in entries:
                if not isinstance(candidate, dict) or candidate_id in _compat_deleted_project_ids:
                    continue
                c_name = str(candidate.get("name") or candidate.get("semantic_name") or "").strip()
                if c_name.casefold() == name_norm or (candidate_id and candidate_id.casefold() in (project_id.casefold(), default_id.casefold())):
                    existing_match = (candidate_id, c_name)
                    break

        if existing_match:
            ex_id, ex_name = existing_match
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "name_exists",
                    "project_id": ex_id,
                    "name": ex_name or payload_name,
                    "message": f"A project named '{ex_name or payload_name}' already exists ({ex_id}).",
                },
            )

        if _project_id_exists_anywhere(project_id) or _project_id_exists_anywhere(default_id):
            project_id = f"{project_id}-{int(_time.time() * 1000)}"

        # 2. Source content clash check (file hash / Fabric dataset ID)
        create_anyway = bool(payload.get("create_anyway"))
        source_hash = payload.get("source_content_hash") or payload.get("file_hash") or src.get("content_hash")
        fabric_dataset_id = str(src.get("dataset_id") or src.get("artifact_id") or payload.get("dataset_id") or "").strip()

        if not create_anyway and (source_hash or fabric_dataset_id):
            same_source_match = None
            entries = _compat_projects.items() if isinstance(_compat_projects, dict) else [(p.get("id"), p) for p in _compat_projects if isinstance(p, dict)]
            for c_id, c_data in entries:
                if not isinstance(c_data, dict) or c_id in _compat_deleted_project_ids:
                    continue
                c_src = c_data.get("source") if isinstance(c_data.get("source"), dict) else {}
                c_hash = c_data.get("source_content_hash") or c_src.get("content_hash") or c_data.get("file_hash")
                c_ds = str(c_src.get("dataset_id") or c_src.get("artifact_id") or "").strip()
                if (source_hash and c_hash and source_hash == c_hash) or (fabric_dataset_id and c_ds and fabric_dataset_id == c_ds):
                    same_source_match = (c_id, str(c_data.get("name") or c_id))
                    break

            if same_source_match:
                ex_id, ex_name = same_source_match
                raise HTTPException(
                    status_code=409,
                    detail={
                        "status": "same_source",
                        "project_id": ex_id,
                        "name": ex_name,
                        "message": f"This source data is already used in project '{ex_name}' ({ex_id}).",
                    },
                )

        # 3. Create project record without suffix
        is_brand_new_project = True
        normalize_config_yaml = _normalize_new_project_config_yaml
        project = _compat_project_payload(project_id, payload)
        await asyncio.to_thread(_upsert_project_in_orm, project_id, project, payload)
        _compat_deleted_project_ids.discard(project_id)
        _compat_projects[project_id] = project
    finally:
        if acquired:
            release_leases(key=lease_key, holder=lease_holder_id)

    config_yaml = payload.get("config_yaml")
    if isinstance(config_yaml, str) and config_yaml.strip():
        selected_yaml = config_yaml
        reason = "create"
    else:
        project_yaml = await asyncio.to_thread(get_project_config_text, project_id)
        repo_yaml = await asyncio.to_thread(_compat_load_repo_yaml_text)
        selected_yaml = project_yaml or repo_yaml or _compat_default_project_yaml(project)
        reason = "create_default"
    normalized_yaml = normalize_config_yaml(
        project_id,
        selected_yaml,
        project.get("name") or project_id,
        project.get("owner_user_id"),
    )
    # Database first: a create whose config could not be saved fails loudly.
    await asyncio.to_thread(
        save_project_config,
        project_id,
        normalized_yaml,
        reason=reason,
        user_id=project.get("owner_user_id"),
    )
    _clear_project_mapping_cache(project_id)

    _compat_project_runs.setdefault(project_id, [])
    await asyncio.to_thread(_compat_save_store)
    _raise_if_store_failed()
    return project

async def get_project_compat(project_id: str):
    await asyncio.to_thread(_compat_ensure_loaded)
    project = await asyncio.to_thread(_project_entry_from_db, project_id)
    if not project:
        raise NotFoundError("Project not found")
    await asyncio.to_thread(_backfill_project_metadata, project_id, project)
    return project

async def patch_project_compat(project_id: str, payload: dict):
    await asyncio.to_thread(_compat_ensure_loaded)
    cached = await asyncio.to_thread(_project_entry_from_db, project_id)
    if not cached:
        raise NotFoundError("Project not found")
    _validate_payload_source_paths(payload or {})
    # Edit a copy: the cache is updated only after the database row is saved.
    project = dict(cached)

    for key in ("name", "display_name", "description", "folder_id", "status"):
        if key in (payload or {}):
            project[key] = payload.get(key)

    if payload.get("name") and not payload.get("display_name"):
        project["display_name"] = payload.get("name")
        project["name"] = payload.get("name")
    elif payload.get("display_name") and not payload.get("name"):
        project["name"] = payload.get("display_name")

    project["semantic_name"] = _project_semantic_name(project, project_id)

    if isinstance(payload.get("source"), dict):
        project["source"] = payload["source"].get("type") or project.get("source")
        project["source_config"] = payload["source"]
        project["adapter"] = project["source"]
        if "workspace_id" in payload["source"]:
            project["workspace_id"] = payload["source"].get("workspace_id")
        if "connection_tag" in payload["source"]:
            project["connection_tag"] = payload["source"].get("connection_tag")
        source_account_id = str(
            payload["source"].get("identity_id") or payload["source"].get("account_id") or ""
        ).strip() or None
        project["source_account_id"] = source_account_id
        if source_account_id:
            project["account_id"] = source_account_id

    if isinstance(payload.get("target"), dict):
        project["target"] = payload["target"]
        project["target_type"] = payload["target"].get("type") or project.get("target_type")
        target_account_id = str(
            payload["target"].get("identity_id") or payload["target"].get("account_id") or ""
        ).strip() or None
        project["target_account_id"] = target_account_id
        if not project.get("account_id") and target_account_id:
            project["account_id"] = target_account_id

    if isinstance(payload.get("targets"), list) and payload.get("targets"):
        project["targets"] = payload["targets"]
        first_target = payload["targets"][0] if isinstance(payload["targets"][0], dict) else {}
        if first_target.get("type"):
            project["target_type"] = first_target.get("type")
        if first_target.get("connection_tag"):
            project["connection_tag"] = first_target.get("connection_tag")
        target_account_id = str(
            first_target.get("identity_id") or first_target.get("account_id") or ""
        ).strip() or None
        project["target_account_id"] = target_account_id
        if not project.get("account_id") and target_account_id:
            project["account_id"] = target_account_id

    if payload.get("connection_tag"):
        project["connection_tag"] = payload.get("connection_tag")
    if "notification_email" in (payload or {}):
        project["notification_email"] = payload.get("notification_email") or None
    if "pbix_file_path" in (payload or {}):
        project["pbix_file_path"] = payload.get("pbix_file_path")
    requested_sync_mode = str(payload.get("sync_mode") or "").strip().lower()
    if requested_sync_mode in {"copy", "upsert"}:
        project["sync_mode"] = requested_sync_mode
    if payload.get("account_id"):
        project["account_id"] = str(payload.get("account_id")).strip() or project.get("account_id")
    if payload.get("user_id"):
        owner_user_id = str(payload.get("user_id")).strip() or project.get("owner_user_id")
        project["owner_user_id"] = owner_user_id
        project["user_id"] = owner_user_id

    project["updated_at"] = _compat_now_iso()
    await asyncio.to_thread(_upsert_project_in_orm, project_id, project, payload)
    cached.clear()
    cached.update(project)
    project = cached
    _compat_projects[project_id] = project
    await asyncio.to_thread(_compat_save_store)
    _raise_if_store_failed()
    return project

async def delete_project_compat(project_id: str):
    await asyncio.to_thread(_compat_ensure_loaded)
    # The delete is persisted first, as a tombstone row every process
    # excludes (a per-process set let the project reappear elsewhere).
    await asyncio.to_thread(_delete_project_from_orm, project_id)
    _compat_deleted_project_ids.add(project_id)
    await asyncio.to_thread(_delete_project_config_files, project_id)
    try:
        await asyncio.to_thread(project_config_store.delete_project_config, project_id)
    except Exception as exc:
        logger.error("Config versions of deleted project %s could not be removed: %s", project_id, exc)
    _compat_projects.pop(project_id, None)
    _compat_project_configs.pop(project_id, None)
    _compat_project_runs.pop(project_id, None)
    _compat_project_snapshots.pop(project_id, None)
    _compat_snapshot_groups.pop(project_id, None)
    _compat_run_snapshots.pop(project_id, None)
    _compat_project_schedules.pop(project_id, None)
    for mapping_id, mapping in list(_compat_mappings.items()):
        if isinstance(mapping, dict) and str(mapping.get("project_id") or "").strip() == project_id:
            _compat_mappings.pop(mapping_id, None)
    await asyncio.to_thread(_compat_save_store)
    _raise_if_store_failed()
    return Response(status_code=204)

async def get_project_config_compat(project_id: str, prefer_repo: bool = Query(default=False)):
    await asyncio.to_thread(_compat_ensure_loaded)
    project = await asyncio.to_thread(_project_entry_from_db, project_id)
    if not project:
        raise NotFoundError("Project not found")
    await asyncio.to_thread(_backfill_project_metadata, project_id, project)
    # IMPORTANT: default behavior returns the per-project config so "Copy
    # Presets" can load different YAMLs for different projects. Some UI flows
    # (for example Model Mapping) can opt into prefer_repo=True to reflect the
    # workspace semabridge.yaml (display only -- it is never saved as the
    # project's config by a read).
    prefer_repo_flag = prefer_repo if isinstance(prefer_repo, bool) else False
    if prefer_repo_flag:
        repo_yaml = await asyncio.to_thread(_compat_load_repo_yaml_text)
        if repo_yaml:
            return {
                "project_id": project_id,
                "config_yaml": repo_yaml,
                "yaml_path": str(_compat_project_yaml_path(project_id).resolve()).replace('\\', '/'),
            }
    project_yaml = await asyncio.to_thread(get_project_config_text, project_id)
    if project_yaml:
        yaml_text = project_yaml
    else:
        # No saved config yet: hydrate one (repo YAML or a default) and save
        # it through the single writer so every reader sees the same text.
        repo_yaml = await asyncio.to_thread(_compat_load_repo_yaml_text)
        yaml_text = _normalize_project_config_yaml(
            project_id,
            repo_yaml or _compat_default_project_yaml(project),
            project.get("name") or project_id,
            project.get("owner_user_id"),
        )
        try:
            saved = await asyncio.to_thread(save_project_config, project_id, yaml_text, reason="hydrate")
            yaml_text = saved["config_yaml"]
        except ConfigPersistenceError as exc:
            logger.error("Hydrated config for %s could not be saved: %s", project_id, exc)
    return {
        "project_id": project_id,
        "config_yaml": yaml_text,
        "yaml_path": str(_compat_project_yaml_path(project_id).resolve()).replace('\\', '/'),
    }

async def save_project_config_compat(project_id: str, payload: dict):
    await asyncio.to_thread(_compat_ensure_loaded)
    project = await asyncio.to_thread(_project_entry_from_db, project_id)
    if not project:
        raise NotFoundError("Project not found")
    yaml_text = str((payload or {}).get("config_yaml") or "").strip()
    if not yaml_text:
        raise ValidationError("config_yaml is required")
    try:
        submitted_cfg = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        raise ValidationError(f"config_yaml is not valid YAML: {exc}") from exc
    _validate_payload_source_paths(submitted_cfg)
    yaml_text = _normalize_project_config_yaml(
        project_id,
        yaml_text,
        project.get("name") or project_id,
        project.get("owner_user_id"),
    )
    # The single writer: new version row in Postgres (raises if it cannot be
    # saved), override table synced from mappings_overrides, cache + export.
    saved = await asyncio.to_thread(
        save_project_config,
        project_id,
        yaml_text,
        reason=str((payload or {}).get("reason") or "save"),
        user_id=(payload or {}).get("user_id") or project.get("owner_user_id"),
    )
    _clear_project_mapping_cache(project_id)
    project["semantic_name"] = _project_semantic_name(project, project_id)
    project["updated_at"] = _compat_now_iso()
    await asyncio.to_thread(_compat_save_store)
    _raise_if_store_failed()
    return {
        "status": "saved",
        "project_id": project_id,
        "version": saved.get("version"),
        "yaml_path": str(_compat_project_yaml_path(project_id).resolve()).replace('\\', '/'),
        "warnings": [],
    }

def _extract_snapshot_connectors(snapshot_obj: Any) -> List[str]:
    """Extract source/target connector names from snapshot SML payload."""
    connectors: List[str] = []
    sml = getattr(snapshot_obj, "sml_blob", {}) or {}
    if not isinstance(sml, dict):
        return connectors

    for key in ("source_type", "source", "adapter", "connector"):
        val = sml.get(key)
        if isinstance(val, str) and val.strip():
            connectors.append(val.strip())
            break

    target_val = sml.get("target_type") or sml.get("target")
    if isinstance(target_val, str) and target_val.strip():
        connectors.append(target_val.strip())
    elif isinstance(sml.get("targets"), list):
        for tgt in sml.get("targets"):
            if isinstance(tgt, dict):
                t = str(tgt.get("type") or "").strip()
                if t:
                    connectors.append(t)

    deduped: List[str] = []
    seen = set()
    for c in connectors:
        key = c.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(c)
    return deduped

def _snapshot_graph_payload(snapshot_obj: Any, model_name: str, include_system_tables: bool = False) -> Dict[str, Any]:
    """Build React-Flow compatible graph payload from a snapshot object."""
    snapshot_id = getattr(snapshot_obj, "snapshot_id", "")
    sml = getattr(snapshot_obj, "sml_blob", {}) or {}
    if not isinstance(sml, dict):
        sml = {}

    def _safe_id(raw: str) -> str:
        return re.sub(r"[^a-zA-Z0-9_\-:.]", "_", str(raw or "unknown"))

    system_prefixes = (
        "information_schema.",
        "pg_",
        "sqlite_",
        "duckdb_",
        "sys.",
        "__",
    )

    def _is_system_table(table_name: str) -> bool:
        val = str(table_name or "").strip().lower()
        if not val:
            return False
        return val.startswith(system_prefixes)

    def _qualify(schema_name: str, table_name: str) -> str:
        schema_name = str(schema_name or "").strip()
        table_name = str(table_name or "").strip()
        if not table_name:
            return ""
        if "." in table_name:
            return table_name
        if schema_name:
            return f"{schema_name}.{table_name}"
        return table_name

    def _card_symbol(card: str) -> str:
        c = str(card or "").strip().lower().replace("_", "-")
        mapping = {
            "one-to-one": "1:1",
            "one-to-many": "1:*",
            "many-to-one": "*:1",
            "many-to-many": "*:*",
        }
        return mapping.get(c, c or "?:?")

    detected_model = str(sml.get("model_name") or model_name or getattr(snapshot_obj, "project_id", "") or "model").strip()
    model_node_id = f"model-{_safe_id(detected_model)}"
    detected_schema = "PUBLIC"  # updated below as we encounter dataset schemas

    nodes: List[Dict[str, Any]] = [{
        "id": model_node_id,
        "type": "modelNode",
        "position": {"x": 400, "y": 150},
        "data": {
            "label": detected_model,
            "model_id": detected_model,
            "workspace_id": str(sml.get("workspace_id") or ""),
            "description": str(sml.get("description") or ""),
            "status": "valid",
            "nodeType": "model",
        },
    }]
    edges: List[Dict[str, Any]] = []

    table_nodes: Dict[str, str] = {}
    excluded_system_tables = 0

    datasets = sml.get("datasets", [])
    if not isinstance(datasets, list):
        datasets = []

    entities = sml.get("entities", {})
    if isinstance(entities, dict):
        for ent_name, ent_def in entities.items():
            if not isinstance(ent_def, dict):
                continue
            datasets.append({
                "name": ent_name,
                "table": ent_def.get("table") or ent_name,
                "schema": ent_def.get("schema") or ent_def.get("database_schema") or "PUBLIC",
                "source_type": ent_def.get("source_type") or "snapshot",
                "columns": ent_def.get("columns") or [],
            })

    for idx, ds in enumerate(datasets):
        if not isinstance(ds, dict):
            continue
        schema = str(ds.get("source_schema") or ds.get("schema") or ds.get("database_schema") or "PUBLIC")
        detected_schema = schema  # remember the most recently seen schema for relationship resolver
        table = str(
            ds.get("source_table")
            or ds.get("table")
            or ds.get("name")
            or ds.get("unique_name")
            or ds.get("label")
            or f"table_{idx}"
        )
        qualified = _qualify(schema, table)

        if qualified in table_nodes and table.startswith("unknown"):
            qualified = _qualify(schema, f"{table}_{idx + 1}")

        if not include_system_tables and _is_system_table(qualified):
            excluded_system_tables += 1
            continue

        if qualified in table_nodes:
            continue

        table_node_id = f"table-{_safe_id(qualified)}"
        table_nodes[qualified] = table_node_id
        columns = ds.get("columns") if isinstance(ds.get("columns"), list) else []

        nodes.append({
            "id": table_node_id,
            "type": "tableNode",
            "position": {"x": 120 + (len(table_nodes) - 1) * 260, "y": 0},
            "data": {
                "label": qualified,
                "table_name": table,
                "schema": schema,
                "source_type": str(ds.get("source_type") or "snapshot"),
                "columns": columns,
                "nodeType": "table",
                "model_id": detected_model,
                "status": "valid",
            },
        })

        edges.append({
            "id": f"e-{table_node_id}-{model_node_id}",
            "source": table_node_id,
            "target": model_node_id,
            "animated": True,
            "style": {"stroke": "#22C55E"},
        })

    measures = sml.get("metrics", sml.get("measures", []))
    if not isinstance(measures, list):
        measures = []

    for midx, measure in enumerate(measures):
        if not isinstance(measure, dict):
            continue
        measure_name = str(measure.get("name") or measure.get("unique_name") or measure.get("label") or f"measure_{midx}")
        measure_node_id = f"measure-{_safe_id(detected_model)}-{midx}"
        nodes.append({
            "id": measure_node_id,
            "type": "measureNode",
            "position": {"x": 120 + midx * 260, "y": 320},
            "data": {
                "label": measure_name,
                "expression": str(measure.get("expression") or ""),
                "data_type": str(measure.get("data_type") or measure.get("format_string") or ""),
                "parent_model": detected_model,
                "model_id": detected_model,
                "dataset": str(measure.get("dataset") or measure.get("source_dataset") or ""),
                "nodeType": "measure",
            },
        })
        edges.append({
            "id": f"e-{model_node_id}-{measure_node_id}",
            "source": model_node_id,
            "target": measure_node_id,
            "animated": False,
            "style": {"stroke": "#EAB308"},
        })

    relationships = sml.get("relationships", [])
    if not isinstance(relationships, list):
        relationships = []

    for ridx, rel in enumerate(relationships):
        if not isinstance(rel, dict):
            continue

        from_schema = rel.get("from_schema") or rel.get("source_schema") or ""
        to_schema = rel.get("to_schema") or rel.get("target_schema") or ""
        # SMLRelationship serialises as from_dataset/to_dataset; also accept
        # legacy from_table/to_table and other aliases used by older snapshots.
        from_table = (
            rel.get("from_dataset") or rel.get("from_table") or
            rel.get("from_model") or rel.get("from") or rel.get("source")
        )
        to_table = (
            rel.get("to_dataset") or rel.get("to_table") or
            rel.get("to_model") or rel.get("to") or rel.get("target")
        )

        from_key = _qualify(from_schema, str(from_table or "")).strip()
        to_key = _qualify(to_schema, str(to_table or "")).strip()

        if not from_key or not to_key:
            continue
        if (not include_system_tables) and (_is_system_table(from_key) or _is_system_table(to_key)):
            continue

        def _resolve_table_key(key: str, schema: str) -> str:
            """Return the key already present in table_nodes, trying qualified
            and unqualified forms so relationship edges connect to the existing
            table nodes rather than creating orphaned duplicates."""
            if key in table_nodes:
                return key
            # Try with default schema prefix if key is unqualified
            for candidate_schema in (schema, "PUBLIC", detected_schema):
                if candidate_schema:
                    q = f"{candidate_schema}.{key}"
                    if q in table_nodes:
                        return q
            # Try stripping schema from key to match unqualified existing node
            unqualified = key.rsplit(".", 1)[-1] if "." in key else key
            if unqualified in table_nodes:
                return unqualified
            # Try unqualified against all keys via case-insensitive suffix match
            key_upper = key.upper()
            unq_upper = unqualified.upper()
            for existing_key in table_nodes:
                existing_upper = existing_key.upper()
                if existing_upper == key_upper or existing_upper.endswith("." + unq_upper):
                    return existing_key
            return key  # Not found — caller will create a new node

        from_key = _resolve_table_key(from_key, from_schema)
        to_key = _resolve_table_key(to_key, to_schema)

        if from_key not in table_nodes:
            nid = f"table-{_safe_id(from_key)}"
            table_nodes[from_key] = nid
            nodes.append({
                "id": nid,
                "type": "tableNode",
                "position": {"x": 120 + (len(table_nodes) - 1) * 260, "y": 0},
                "data": {
                    "label": from_key,
                    "table_name": from_key,
                    "schema": from_schema or "PUBLIC",
                    "source_type": "snapshot",
                    "columns": [],
                    "nodeType": "table",
                    "model_id": detected_model,
                    "status": "broken",
                },
            })

        if to_key not in table_nodes:
            nid = f"table-{_safe_id(to_key)}"
            table_nodes[to_key] = nid
            nodes.append({
                "id": nid,
                "type": "tableNode",
                "position": {"x": 120 + (len(table_nodes) - 1) * 260, "y": 0},
                "data": {
                    "label": to_key,
                    "table_name": to_key,
                    "schema": to_schema or "PUBLIC",
                    "source_type": "snapshot",
                    "columns": [],
                    "nodeType": "table",
                    "model_id": detected_model,
                    "status": "broken",
                },
            })

        cardinality = str(rel.get("cardinality") or rel.get("relationship_type") or rel.get("type") or "many-to-one")
        _from_cols = rel.get("from_columns") or []
        _to_cols = rel.get("to_columns") or []
        from_col = str(rel.get("from_column") or (_from_cols[0] if _from_cols else "") or rel.get("join_key") or "")
        to_col = str(rel.get("to_column") or (_to_cols[0] if _to_cols else "") or "")
        join_label = f"{from_col} → {to_col}" if from_col and to_col else from_col

        edges.append({
            "id": f"rel-{ridx}-{table_nodes[from_key]}-{table_nodes[to_key]}",
            "source": table_nodes[from_key],
            "target": table_nodes[to_key],
            "label": f"{_card_symbol(cardinality)}{f' • {join_label}' if join_label else ''}",
            "type": "smoothstep",
            "style": {"stroke": "#818CF8", "strokeDasharray": "6 3"},
            "data": {
                "cardinality": cardinality,
                "from_column": from_col,
                "to_column": to_col,
            },
        })

    return {
        "nodes": nodes,
        "edges": edges,
        "snapshot_id": snapshot_id,
        "model": model_name,
        "timestamp": getattr(snapshot_obj, "timestamp", None),
        "version_tag": getattr(snapshot_obj, "version_tag", None),
        "run_id": getattr(snapshot_obj, "run_id", None),
        "status": getattr(snapshot_obj, "status", "success"),
        "connectors": _extract_snapshot_connectors(snapshot_obj),
        "meta": {
            "tables_included": len(table_nodes),
            "system_tables_excluded": excluded_system_tables,
            "include_system_tables": include_system_tables,
        },
    }

async def graph_snapshots_compat(model_name: str):
    """Snapshot history for Explore time-machine (newest first)."""
    try:
        logger.info("[Explore] Snapshot list requested model=%s", model_name)
        snapshots = db_manager.list_snapshots(model_name, limit=200)
        logger.info("[Explore] Snapshot list resolved model=%s count=%s", model_name, len(snapshots or []))
        return [
            {
                "snapshot_id": s.snapshot_id,
                "timestamp": s.timestamp,
                "version_tag": s.version_tag or f"v{s.snapshot_id[:8]}",
                "status": s.status or "success",
                "duration_ms": s.duration_ms or 0,
                "model_name": model_name,
                "run_id": s.run_id,
                "connectors": _extract_snapshot_connectors(s),
            }
            for s in snapshots
        ]
    except Exception as exc:
        logger.debug("Failed to list snapshots for %s: %s", model_name, exc)
        return []

async def graph_snapshot_compat(model_name: str, snapshot_id: str, include_system_tables: bool = False):
    """Load graph for a single snapshot."""
    try:
        logger.info(
            "[Explore] Snapshot graph requested model=%s snapshot_id=%s include_system_tables=%s",
            model_name,
            snapshot_id,
            include_system_tables,
        )
        snapshot = db_manager.get_snapshot(snapshot_id)
        if not snapshot:
            logger.warning("Snapshot %s not found", snapshot_id)
            return {"nodes": [], "edges": [], "snapshot_id": snapshot_id, "model": model_name}
        payload = _snapshot_graph_payload(snapshot, model_name, include_system_tables)
        logger.info(
            "[Explore] Snapshot graph ready model=%s snapshot_id=%s nodes=%s edges=%s",
            model_name,
            snapshot_id,
            len(payload.get("nodes") or []),
            len(payload.get("edges") or []),
        )
        return payload
    except Exception as exc:
        logger.debug("Failed to load snapshot graph %s: %s", snapshot_id, exc)
        return {"nodes": [], "edges": [], "snapshot_id": snapshot_id, "model": model_name}

async def compare_graph_snapshots_compat(
    model_name: str,
    from_snapshot_id: str,
    to_snapshot_id: str,
    include_system_tables: bool = False,
):
    """Compare two snapshots and return graph diff + tabular change details."""
    try:
        snap_from = db_manager.get_snapshot(from_snapshot_id)
        snap_to = db_manager.get_snapshot(to_snapshot_id)

        if not snap_from or not snap_to:
            return {
                "summary": {"added": 0, "removed": 0, "modified": 0, "unchanged": 0},
                "changes": [],
                "relationships": [],
                "styled_graph": {"nodes": [], "edges": []},
            }

        from_graph = _snapshot_graph_payload(snap_from, model_name, include_system_tables)
        to_graph = _snapshot_graph_payload(snap_to, model_name, include_system_tables)

        from_nodes = from_graph.get("nodes", [])
        to_nodes = to_graph.get("nodes", [])
        from_edges = from_graph.get("edges", [])
        to_edges = to_graph.get("edges", [])

        def _node_key(n: Dict[str, Any]) -> str:
            d = n.get("data", {}) if isinstance(n.get("data"), dict) else {}
            return f"{d.get('nodeType', '')}:{str(d.get('label') or n.get('id') or '')}"

        def _edge_key(e: Dict[str, Any], node_map: Dict[str, Dict[str, Any]]) -> str:
            src = str(e.get("source") or "")
            tgt = str(e.get("target") or "")
            d_src = (node_map.get(src, {}).get("data") or {}) if isinstance(node_map.get(src, {}), dict) else {}
            d_tgt = (node_map.get(tgt, {}).get("data") or {}) if isinstance(node_map.get(tgt, {}), dict) else {}
            src_lbl = str(d_src.get("label") or src)
            tgt_lbl = str(d_tgt.get("label") or tgt)
            rel_lbl = str(e.get("label") or "")
            return f"{src_lbl}->{tgt_lbl}:{rel_lbl}"

        from_node_map = {_node_key(n): n for n in from_nodes}
        to_node_map = {_node_key(n): n for n in to_nodes}
        from_id_map = {str(n.get("id")): n for n in from_nodes}
        to_id_map = {str(n.get("id")): n for n in to_nodes}

        changes: List[Dict[str, Any]] = []

        added_keys = sorted(set(to_node_map.keys()) - set(from_node_map.keys()))
        removed_keys = sorted(set(from_node_map.keys()) - set(to_node_map.keys()))
        common_keys = sorted(set(from_node_map.keys()) & set(to_node_map.keys()))

        for k in added_keys:
            n = to_node_map[k]
            d = n.get("data", {}) if isinstance(n.get("data"), dict) else {}
            changes.append({
                "change_type": "added",
                "entity_type": d.get("nodeType") or "node",
                "entity_name": d.get("label") or n.get("id"),
                "details": "Entity added",
                "from_value": None,
                "to_value": d,
            })

        for k in removed_keys:
            n = from_node_map[k]
            d = n.get("data", {}) if isinstance(n.get("data"), dict) else {}
            changes.append({
                "change_type": "removed",
                "entity_type": d.get("nodeType") or "node",
                "entity_name": d.get("label") or n.get("id"),
                "details": "Entity removed",
                "from_value": d,
                "to_value": None,
            })

        for k in common_keys:
            n1 = from_node_map[k]
            n2 = to_node_map[k]
            d1 = n1.get("data", {}) if isinstance(n1.get("data"), dict) else {}
            d2 = n2.get("data", {}) if isinstance(n2.get("data"), dict) else {}
            left = {
                "columns": d1.get("columns") or [],
                "expression": d1.get("expression") or "",
                "data_type": d1.get("data_type") or "",
                "status": d1.get("status") or "",
            }
            right = {
                "columns": d2.get("columns") or [],
                "expression": d2.get("expression") or "",
                "data_type": d2.get("data_type") or "",
                "status": d2.get("status") or "",
            }
            if json.dumps(left, sort_keys=True, default=str) != json.dumps(right, sort_keys=True, default=str):
                changes.append({
                    "change_type": "modified",
                    "entity_type": d2.get("nodeType") or d1.get("nodeType") or "node",
                    "entity_name": d2.get("label") or d1.get("label") or n2.get("id"),
                    "details": "Schema/metric definition changed",
                    "from_value": left,
                    "to_value": right,
                })
            else:
                changes.append({
                    "change_type": "unchanged",
                    "entity_type": d2.get("nodeType") or d1.get("nodeType") or "node",
                    "entity_name": d2.get("label") or d1.get("label") or n2.get("id"),
                    "details": "No changes detected",
                    "from_value": left,
                    "to_value": right,
                })

        from_edge_map = {_edge_key(e, from_id_map): e for e in from_edges}
        to_edge_map = {_edge_key(e, to_id_map): e for e in to_edges}
        rel_changes: List[Dict[str, Any]] = []

        for k in sorted(set(to_edge_map.keys()) - set(from_edge_map.keys())):
            rel_changes.append({"change_type": "added", "relationship": k})
        for k in sorted(set(from_edge_map.keys()) - set(to_edge_map.keys())):
            rel_changes.append({"change_type": "removed", "relationship": k})

        # Build styled graph (base = to_graph), append removed entities as ghost nodes/edges
        styled_nodes = []
        for n in to_nodes:
            key = _node_key(n)
            status = "unchanged"
            if key in added_keys:
                status = "added"
            elif any(c.get("change_type") == "modified" and c.get("entity_name") == (n.get("data", {}) or {}).get("label") for c in changes):
                status = "modified"
            nn = dict(n)
            nn["data"] = {**(n.get("data") if isinstance(n.get("data"), dict) else {}), "diffStatus": status}
            styled_nodes.append(nn)

        for k in removed_keys:
            n = from_node_map[k]
            ghost = dict(n)
            ghost["id"] = f"removed-{n.get('id')}"
            ghost["data"] = {**(n.get("data") if isinstance(n.get("data"), dict) else {}), "diffStatus": "removed"}
            styled_nodes.append(ghost)

        styled_edges = []
        for e in to_edges:
            key = _edge_key(e, to_id_map)
            status = "added" if key not in from_edge_map else "unchanged"
            ee = dict(e)
            ee["data"] = {**(e.get("data") if isinstance(e.get("data"), dict) else {}), "diffStatus": status}
            styled_edges.append(ee)

        for k in sorted(set(from_edge_map.keys()) - set(to_edge_map.keys())):
            e = dict(from_edge_map[k])
            src = str(e.get("source") or "")
            tgt = str(e.get("target") or "")
            if src in from_id_map and _node_key(from_id_map[src]) in removed_keys:
                e["source"] = f"removed-{src}"
            if tgt in from_id_map and _node_key(from_id_map[tgt]) in removed_keys:
                e["target"] = f"removed-{tgt}"
            e["id"] = f"removed-{e.get('id') or k}"
            e["data"] = {**(e.get("data") if isinstance(e.get("data"), dict) else {}), "diffStatus": "removed"}
            styled_edges.append(e)

        summary = {
            "added": len([c for c in changes if c.get("change_type") == "added"]),
            "removed": len([c for c in changes if c.get("change_type") == "removed"]),
            "modified": len([c for c in changes if c.get("change_type") == "modified"]),
            "unchanged": len([c for c in changes if c.get("change_type") == "unchanged"]),
            "relationships_added": len([r for r in rel_changes if r.get("change_type") == "added"]),
            "relationships_removed": len([r for r in rel_changes if r.get("change_type") == "removed"]),
        }

        return {
            "summary": summary,
            "changes": changes,
            "relationships": rel_changes,
            "styled_graph": {
                "nodes": styled_nodes,
                "edges": styled_edges,
                "meta": {
                    "from_snapshot_id": from_snapshot_id,
                    "to_snapshot_id": to_snapshot_id,
                    "include_system_tables": include_system_tables,
                },
            },
        }
    except Exception as e:
        logger.debug(f"Error comparing snapshots: {str(e)}")
        return {
            "summary": {"added": 0, "removed": 0, "modified": 0, "unchanged": 0},
            "changes": [],
            "relationships": [],
            "styled_graph": {"nodes": [], "edges": []},
        }
