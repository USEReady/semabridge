"""Live & Local Resource Discovery for Tableau (.twb / .twbx / .tds & Tableau Cloud)."""

from __future__ import annotations

import pathlib
from typing import Any, List, Mapping

from semabridge.spi import DiscoveredOption, RunCredentials


def discover_tableau_resources(
    resource_kind: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> List[DiscoveredOption]:
    """List local Tableau workbooks (.twb, .twbx, .tds) across workspace & watch folders."""
    if resource_kind != "local_workbooks":
        return []

    roots = [pathlib.Path("Examples"), pathlib.Path(".semabridge_runtime") / "uploads"]
    for d in config.get("watch_dirs") or []:
        roots.append(pathlib.Path(str(d)))

    seen: set[str] = set()
    options: List[DiscoveredOption] = []
    for root in roots:
        if not root.exists():
            continue
        for f in sorted(root.rglob("*")):
            if f.is_file() and f.suffix.lower() in {".twb", ".twbx", ".tds"}:
                resolved = str(f)
                if resolved not in seen:
                    seen.add(resolved)
                    options.append(
                        DiscoveredOption(
                            value=resolved,
                            label=f"{f.name} ({root.name}/)",
                            description=resolved,
                        )
                    )
    return options

