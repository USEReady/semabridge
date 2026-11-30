"""Which Genie space answers for one Power BI model.

A manual space id from the project's Ask AI settings wins (for testing before a
space is deployed); otherwise the space SemaBridge recorded at its last sync.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from semabridge.target_backends.databricks.genie.space_sync import latest_record


class GenieSpaceLocator:
    def __init__(self, store: Any, overrides: Optional[Mapping[str, str]] = None) -> None:
        self.store = store
        self.overrides = {str(k or ""): str(v).strip() for k, v in (overrides or {}).items() if str(v).strip()}

    def locate(self, project_id: str, model_key: str) -> Optional[str]:
        manual = self.overrides.get(str(model_key or ""))
        if manual:
            return manual
        rec = latest_record(self.store, project_id, model_key)
        return rec.space_id if rec else None
