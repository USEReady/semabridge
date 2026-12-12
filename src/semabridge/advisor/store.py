"""Control-plane-database persistence for SIR Migration Advisor assessments (tenant-scoped).

Assessments live in ``sb_advisor_assessments`` so every API replica sees the same history
(the former per-replica JSON file diverged between replicas and was lost on restart).
"""

from __future__ import annotations

import logging
from typing import List, Optional

from pydantic import ValidationError
from sqlalchemy import delete, select

from semabridge.advisor.models import WorkspaceAssessment
from semabridge.store import AdvisorAssessmentRow, ControlPlaneStore

logger = logging.getLogger(__name__)

_MAX_HISTORY = 25


class AdvisorStore:
    """Stores workspace assessments and conflict approval decisions per tenant."""

    def __init__(self, store: ControlPlaneStore) -> None:
        self._store = store

    def save(self, assessment: WorkspaceAssessment, tenant_id: str = "default") -> WorkspaceAssessment:
        """Upsert, keeping only the newest ``_MAX_HISTORY`` assessments of the tenant."""
        with self._store.session(tenant_id) as sess:
            row = sess.scalar(
                select(AdvisorAssessmentRow).where(
                    AdvisorAssessmentRow.tenant_id == tenant_id,
                    AdvisorAssessmentRow.assessment_id == assessment.assessment_id,
                )
            )
            if row is None:
                sess.add(
                    AdvisorAssessmentRow(
                        tenant_id=tenant_id, assessment_id=assessment.assessment_id, payload_json=assessment.model_dump_json()
                    )
                )
            else:
                row.payload_json = assessment.model_dump_json()
            sess.flush()
            stale = sess.scalars(
                select(AdvisorAssessmentRow.assessment_id)
                .where(AdvisorAssessmentRow.tenant_id == tenant_id)
                .order_by(AdvisorAssessmentRow.created_at.desc())
                .offset(_MAX_HISTORY)
            ).all()
            if stale:
                sess.execute(
                    delete(AdvisorAssessmentRow)
                    .where(AdvisorAssessmentRow.tenant_id == tenant_id, AdvisorAssessmentRow.assessment_id.in_(stale))
                    .execution_options(synchronize_session=False)
                )
        return assessment

    def list_all(self, limit: int = 15, tenant_id: str = "default") -> List[WorkspaceAssessment]:
        with self._store.session(tenant_id) as sess:
            payloads = sess.scalars(
                select(AdvisorAssessmentRow.payload_json)
                .where(AdvisorAssessmentRow.tenant_id == tenant_id)
                .order_by(AdvisorAssessmentRow.created_at.desc())
                .limit(limit)
            ).all()
        out: List[WorkspaceAssessment] = []
        for payload in payloads:
            try:
                out.append(WorkspaceAssessment.model_validate_json(payload))
            except ValidationError as exc:
                logger.warning("Skipping unreadable advisor assessment for tenant %s: %s", tenant_id, exc)
        return out

    def get(self, assessment_id: str, tenant_id: str = "default") -> Optional[WorkspaceAssessment]:
        with self._store.session(tenant_id) as sess:
            payload = sess.scalar(
                select(AdvisorAssessmentRow.payload_json).where(
                    AdvisorAssessmentRow.tenant_id == tenant_id,
                    AdvisorAssessmentRow.assessment_id == assessment_id,
                )
            )
        return WorkspaceAssessment.model_validate_json(payload) if payload else None

    def update_conflict_decision(
        self,
        assessment_id: str,
        conflict_id: str,
        resolved: bool,
        canonical_choice: Optional[str] = None,
        tenant_id: str = "default",
    ) -> Optional[WorkspaceAssessment]:
        assessment = self.get(assessment_id, tenant_id=tenant_id)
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
            1 for m in assessment.models for c in m.conflicts if not c.resolved and c.type != "Not Comparable"
        )
        assessment.summary.not_comparable_count = sum(
            1 for m in assessment.models for c in m.conflicts if not c.resolved and c.type == "Not Comparable"
        )
        return self.save(assessment, tenant_id=tenant_id)
