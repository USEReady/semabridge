"""
Cross-platform configuration path resolution.

Resolves config/, project, and profile directories with support for
case-insensitive filesystems (Windows: 'Config/' vs Mac/Linux: 'config/').

Usage:
    from semabridge.core.config_paths import ConfigPathResolver
    resolver = ConfigPathResolver()
    cfg_dir = resolver.config_root()        # e.g. /repo/config
    projects = resolver.projects_dir()      # e.g. /repo/config/projects
    profiles = resolver.profiles_dir()      # e.g. /repo/config/profiles
"""
from __future__ import annotations
import logging
import os
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)


def _discover_repo_root(start: Optional[Path] = None) -> Path:
    """Resolve project/config root from env var or by walking up for Config/ or pyproject.toml."""
    env_root = os.environ.get("SEMABRIDGE_PROJECT_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    cur = (start or Path(__file__)).resolve()
    for parent in (cur, *cur.parents):
        if (parent / "Config").is_dir() or (parent / "config").is_dir() or (parent / "pyproject.toml").is_file():
            return parent
    cwd = Path.cwd().resolve()
    logger.warning(
        "Could not locate repository/config root via SEMABRIDGE_PROJECT_ROOT or filesystem markers; falling back to CWD %s",
        cwd,
    )
    return cwd


class ConfigPathResolver:
    """Resolves config, project, and profile paths with cross-platform casing support."""

    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self._base = base_dir or _discover_repo_root()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def repo_root(self) -> Path:
        """Absolute path to the repository/project root."""
        return self._base

    def config_roots(self) -> List[Path]:
        """All candidate config directories in resolution order."""
        env_cfg = os.environ.get("SEMABRIDGE_CONFIG_DIR")
        candidates: List[Path] = []
        if env_cfg:
            candidates.append(Path(env_cfg).expanduser().resolve())
        cwd = Path.cwd()
        candidates.extend([
            cwd / "config",
            cwd / "Config",
            self._base / "config",
            self._base / "Config",
        ])
        return candidates

    def config_root(self) -> Path:
        """First existing candidate from config_roots(); falls back to repo/Config."""
        for candidate in self.config_roots():
            if candidate.exists():
                return candidate
        return self._base / "Config"

    def projects_dirs(self) -> List[Path]:
        """All candidate projects subdirectories."""
        return [r / "projects" for r in self.config_roots()]

    def projects_dir(self) -> Path:
        """Single resolved projects directory."""
        return self.config_root() / "projects"

    def profiles_dir(self) -> Path:
        """Single resolved profiles directory."""
        return self.config_root() / "profiles"


# Module-level singleton for convenience
_default_resolver: Optional[ConfigPathResolver] = None


def get_path_resolver() -> ConfigPathResolver:
    """Return the process-wide default ConfigPathResolver."""
    global _default_resolver
    if _default_resolver is None:
        _default_resolver = ConfigPathResolver()
    return _default_resolver
