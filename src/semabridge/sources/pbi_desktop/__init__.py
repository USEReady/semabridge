"""Power BI Desktop semantic model source adapter and live discovery."""

from __future__ import annotations

from semabridge.connectors.pbi_desktop import (
    DiscoveredDesktopInstance,
    check_port,
    discover_desktop_instances,
    discover_running_instances,
    extract_database_name,
    get_process_info_via_powershell,
    get_recent_paths_from_pbi_desktop,
    get_window_titles_for_pids,
    is_port_listening,
    parse_port_file,
)

__all__ = [
    "DiscoveredDesktopInstance",
    "check_port",
    "discover_desktop_instances",
    "discover_running_instances",
    "extract_database_name",
    "get_process_info_via_powershell",
    "get_recent_paths_from_pbi_desktop",
    "get_window_titles_for_pids",
    "is_port_listening",
    "parse_port_file",
]
