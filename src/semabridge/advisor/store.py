"""Lightweight persistent store for Enterprise Migration Advisor assessments."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import List, Optional

from semabridge.advisor.models import WorkspaceAssessment

logger = logging.getLogger(__name__)

_STORE_LOCK = threading.RLock()
_DEFAULT_STORE_PATH = Path(".semabridge_runtime") / "advisor_assessments.json"
_MAX_HISTORY = 25


class AdvisorStore:
    """Thread-safe JSON-backed persistence for workspace assessments."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = path or _DEFAULT_STORE_PATH

    def _load_raw(self) -> List[dict]:
        if not self._path.exists():
            return []
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception as exc:
            logger.warning("Failed to read advisor store %s: %s", self._path, exc)
            return []

    def _save_raw(self, records: List[dict]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(records[:_MAX_HISTORY], indent=2), encoding="utf-8")
        tmp.replace(self._path)

    def save(self, assessment: WorkspaceAssessment) -> WorkspaceAssessment:
        with _STORE_LOCK:
            records = [
                r for r in self._load_raw()
                if r.get("assessment_id") != assessment.assessment_id
            ]
            records.insert(0, assessment.model_dump())
            self._save_raw(records)
        return assessment

    def list_all(self, limit: int = 15) -> List[WorkspaceAssessment]:
        with _STORE_LOCK:
            records = self._load_raw()[:limit]
        out: List[WorkspaceAssessment] = []
        for rec in records:
            try:
                out.append(WorkspaceAssessment.model_validate(rec))
            except Exception as exc:
                logger.debug("Skipping invalid advisor record: %s", exc)
        return out

    def get(self, assessment_id: str) -> Optional[WorkspaceAssessment]:
        with _STORE_LOCK:
            for rec in self._load_raw():
                if rec.get("assessment_id") == assessment_id:
                    return WorkspaceAssessment.model_validate(rec)
        return None

    def update_conflict_decision(
        self,
        assessment_id: str,
        conflict_id: str,
        resolved: bool,
        canonical_choice: Optional[str] = None,
    ) -> Optional[WorkspaceAssessment]:
        with _STORE_LOCK:
            assessment = self.get(assessment_id)
            if not assessment:
                return None
            found = False
            for model in assessment.models:
                for conflict in model.conflicts:
                    if conflict.id == conflict_id:
                        conflict.resolved = resolved
                        conflict.canonical_choice = canonical_choice if resolved else None
                        found = True
            if not found:
                return None
            assessment.summary.open_conflicts = sum(
                1 for m in assessment.models for c in m.conflicts if not c.resolved
            )
            return self.save(assessment)


advisor_store = AdvisorStore()

