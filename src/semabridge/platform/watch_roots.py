"""Where tenant admins may register local watch folders, and the bounded scan of a registered folder.

Policy:
* ``SEMABRIDGE_MODEL_ROOTS`` (operator-configured, ``os.pathsep`` separated) is always allowed.
* The LOCAL profile additionally allows the runtime data dir and the developer's home directory.
* Hosted profiles (azure / snowflake_native / databricks_app) allow nothing else: without
  ``SEMABRIDGE_MODEL_ROOTS`` watch folders are refused there.
* The upload and output trees are never scanned: they hold other tenants' files.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import List, Mapping, Optional

from semabridge.platform.runtime import DeploymentProfile, detect_deployment_profile
from semabridge.spi.file_access import operator_model_roots, outputs_root, runtime_data_dir, uploads_root

logger = logging.getLogger(__name__)

MODEL_FILE_SUFFIXES = frozenset({".pbix", ".bim", ".twb", ".twbx"})
MAX_SCAN_DEPTH = 6
MAX_SCAN_ENTRIES = 5000
MAX_DISCOVERED_FILES = 500


class WatchFolderNotAllowedError(ValueError):
    """The folder lies outside every configured watch root (or watch folders are disabled)."""


def allowed_watch_roots(env: Optional[Mapping[str, str]] = None) -> List[Path]:
    src = env if env is not None else os.environ
    roots = [r.resolve() for r in operator_model_roots()]
    if detect_deployment_profile(src) == DeploymentProfile.LOCAL:
        roots += [runtime_data_dir(src).resolve(), Path.home().resolve()]
    return roots


def _private_trees() -> List[Path]:
    return [uploads_root().resolve(), outputs_root().resolve()]


def is_allowed_watch_dir(path: Path, roots: List[Path]) -> bool:
    resolved = path.resolve()
    if any(resolved.is_relative_to(p) for p in _private_trees()):
        return False
    return any(resolved.is_relative_to(root) for root in roots)


def validate_watch_dir(folder_path: str, roots: List[Path]) -> Path:
    """Resolve ``folder_path`` and refuse it unless it is an existing directory under an allowed root."""
    if not roots:
        raise WatchFolderNotAllowedError(
            "Watch folders are disabled on this deployment: the operator must configure SEMABRIDGE_MODEL_ROOTS."
        )
    resolved = Path(folder_path).expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError(f"Directory does not exist: {folder_path}")
    if not is_allowed_watch_dir(resolved, roots):
        raise WatchFolderNotAllowedError(
            f"'{folder_path}' is outside the allowed watch roots ({', '.join(str(r) for r in roots)})."
        )
    return resolved


def scan_model_files(folder: Path) -> List[str]:
    """Model files under ``folder``: bounded depth/entries/results, no hidden dirs, no symlinked dirs."""
    if not folder.is_dir():
        return []
    private = _private_trees()
    base_depth = len(folder.parts)
    found: List[str] = []
    entries = 0
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".")
            and len(current.parts) - base_depth < MAX_SCAN_DEPTH
            and not any((current / d).resolve().is_relative_to(p) for p in private)
        ]
        for name in filenames:
            entries += 1
            if Path(name).suffix.lower() in MODEL_FILE_SUFFIXES:
                found.append(str(current / name))
            if entries >= MAX_SCAN_ENTRIES or len(found) >= MAX_DISCOVERED_FILES:
                logger.info("Watch-folder scan of %s stopped at its limit (%d entries, %d files)", folder, entries, len(found))
                return sorted(found)
    return sorted(found)
