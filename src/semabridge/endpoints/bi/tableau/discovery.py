"""Local Tableau workbook discovery (.twb / .twbx / .tds) under the caller's readable roots."""

from __future__ import annotations

from typing import Any, List, Mapping

from semabridge.spi import DiscoveredOption, RunCredentials
from semabridge.spi.file_access import readable_roots


def discover_tableau_resources(
    resource_kind: str,
    config: Mapping[str, Any],
    creds: RunCredentials,
) -> List[DiscoveredOption]:
    """List local Tableau workbooks under exactly the roots the read guard accepts for this caller."""
    if resource_kind != "local_workbooks":
        return []
    seen: set[str] = set()
    options: List[DiscoveredOption] = []
    for root in readable_roots(config):
        if not root.exists():
            continue
        for f in sorted(root.rglob("*")):
            if f.is_file() and f.suffix.lower() in {".twb", ".twbx", ".tds"} and str(f) not in seen:
                seen.add(str(f))
                options.append(DiscoveredOption(value=str(f), label=f"{f.name} ({root.name}/)", description=str(f)))
    return options
