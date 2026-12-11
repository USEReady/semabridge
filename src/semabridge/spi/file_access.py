"""The one server-side path guard for endpoint plugins that read user-chosen model files or write exports.

Reads are confined to the caller tenant's upload folder, the workspace ``Examples`` folder, operator
roots from ``SEMABRIDGE_MODEL_ROOTS`` and the tenant's registered watch folders (injected by the server
under ``WATCH_DIRS_KEY``). Writes are confined to ``<data dir>/outputs/<tenant>``. Paths are
resolved (symlinks followed) before the containment check, so a link can never escape its root.

Uploads and outputs live under the durable runtime data dir ``SEMABRIDGE_DATA_DIR`` (default
``.semabridge_runtime`` in the working directory), the same volume that holds the SQLite store and
vault key, so every API replica that mounts it sees the same files.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable, List, Mapping, Optional

DATA_DIR_ENV = "SEMABRIDGE_DATA_DIR"
DEFAULT_DATA_DIR = ".semabridge_runtime"
EXAMPLES_ROOT = Path("Examples")
MODEL_ROOTS_ENV = "SEMABRIDGE_MODEL_ROOTS"
TENANT_KEY = "_tenant_id"
WATCH_DIRS_KEY = "_watch_dirs"  # server-injected list of the tenant's registered watch folders


def runtime_data_dir(env: Optional[Mapping[str, str]] = None) -> Path:
    """The durable runtime data dir (``SEMABRIDGE_DATA_DIR``, default ``.semabridge_runtime``)."""
    src = env if env is not None else os.environ
    return Path(str(src.get(DATA_DIR_ENV) or DEFAULT_DATA_DIR)).expanduser()


def uploads_root() -> Path:
    return runtime_data_dir() / "uploads"


def outputs_root() -> Path:
    return runtime_data_dir() / "outputs"


def safe_tenant_dir(tenant_id: str) -> str:
    """Sanitise a tenant id exactly as the upload API does when choosing its folder."""
    return "".join(ch if (ch.isalnum() or ch in {"_", "-"}) else "_" for ch in tenant_id).strip("_")


def _tenant(config: Mapping[str, Any]) -> str:
    return safe_tenant_dir(str(config.get(TENANT_KEY) or ""))


def tenant_uploads_dir(config: Mapping[str, Any]) -> Optional[Path]:
    """The caller tenant's upload folder, or None when no tenant is pinned."""
    tenant = _tenant(config)
    return uploads_root() / tenant if tenant else None


def configured_watch_dirs(config: Mapping[str, Any]) -> List[Path]:
    raw = config.get(WATCH_DIRS_KEY) or []
    items = [raw] if isinstance(raw, str) else list(raw)
    return [Path(str(d)).expanduser() for d in items if str(d).strip()]


def operator_model_roots() -> List[Path]:
    """Operator-configured ``SEMABRIDGE_MODEL_ROOTS`` (``os.pathsep`` separated)."""
    return [Path(r.strip()).expanduser() for r in os.environ.get(MODEL_ROOTS_ENV, "").split(os.pathsep) if r.strip()]


def readable_roots(config: Mapping[str, Any]) -> List[Path]:
    """Every folder a plugin may read model files from for this caller (discovery and resolution alike)."""
    roots = [EXAMPLES_ROOT]
    uploads = tenant_uploads_dir(config)
    if uploads is not None:
        roots.append(uploads)
    return roots + operator_model_roots() + configured_watch_dirs(config)


def _check_suffix(path: Path, suffixes: Iterable[str]) -> None:
    allowed = {s.lower() for s in suffixes}
    if path.suffix.lower() not in allowed:
        raise PermissionError(f"Blocked file extension '{path.suffix}'; allowed: {', '.join(sorted(allowed))}.")


def resolve_read_path(raw_path: str, config: Mapping[str, Any], suffixes: Iterable[str]) -> Path:
    """Resolve a user-supplied model path, refusing anything outside the caller's readable roots."""
    if not str(raw_path or "").strip():
        raise ValueError("A model file path is required.")
    resolved = Path(str(raw_path)).expanduser().resolve()
    _check_suffix(resolved, suffixes)
    uploads_dir = uploads_root().resolve()
    if resolved.is_relative_to(uploads_dir):
        tenant_dir = tenant_uploads_dir(config)
        if tenant_dir is None:
            raise PermissionError("Uploaded model files require an authenticated tenant context.")
        if not resolved.is_relative_to(tenant_dir.resolve()):
            raise PermissionError("Cross-tenant access to uploaded model files is forbidden.")
        return resolved
    other_roots = [r.resolve() for r in readable_roots(config)]
    if not any(resolved.is_relative_to(root) and not root.is_relative_to(uploads_dir) for root in other_roots):
        raise PermissionError(f"Model path '{raw_path}' is outside allowed workspace/upload/watch directories.")
    return resolved


def ensure_within(path: Path, root: Path) -> Path:
    """Resolve ``path`` (following links) and refuse it unless it stays inside the already-vetted ``root``."""
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise PermissionError(f"'{path.name}' resolves outside its model folder.")
    return resolved


def tenant_outputs_dir(config: Mapping[str, Any]) -> Path:
    tenant = _tenant(config)
    if not tenant:
        raise PermissionError("Writing export files requires an authenticated tenant context.")
    return outputs_root() / tenant


def resolve_write_path(raw_path: str, config: Mapping[str, Any], suffixes: Iterable[str]) -> Path:
    """Map a user-supplied output path into the tenant's output folder, refusing any escape."""
    if not str(raw_path or "").strip():
        raise ValueError("An output file path is required.")
    root = tenant_outputs_dir(config)
    root.mkdir(parents=True, exist_ok=True)
    root_resolved = root.resolve()
    candidate = Path(str(raw_path))
    if candidate.is_absolute() and not candidate.resolve().is_relative_to(root_resolved):
        raise PermissionError("Absolute output paths are not allowed; give a path relative to the tenant output folder.")
    _check_suffix(candidate, suffixes)
    dest = (root_resolved / candidate).resolve()
    if not dest.is_relative_to(root_resolved) or dest == root_resolved:
        raise PermissionError(f"Output path '{raw_path}' escapes the tenant output folder.")
    _check_suffix(dest, suffixes)
    return dest


def write_text_guarded(raw_path: str, config: Mapping[str, Any], suffixes: Iterable[str], text: str) -> Path:
    """Write ``text`` to a guarded output path (never through a symlink); returns the cwd-relative path."""
    dest = resolve_write_path(raw_path, config, suffixes)
    dest.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(dest, flags, 0o640), "w", encoding="utf-8") as fh:
        fh.write(text)
    cwd = Path.cwd().resolve()
    return dest.relative_to(cwd) if dest.is_relative_to(cwd) else dest
