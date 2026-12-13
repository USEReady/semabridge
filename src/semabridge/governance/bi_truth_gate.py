"""BI-Truth deploy gate: reads stored evaluation results without executing the suite."""

from __future__ import annotations

from typing import Any, Dict

from sqlalchemy import select

from semabridge.store import ControlPlaneStore, TruthCaseRow


def evaluate_bi_truth_gate(
    store: ControlPlaneStore,
    *,
    project_id: str,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Return gate verdict ('PASS' | 'FAIL' | 'NOT_RUN') from persisted BI-Truth cases.

    Deliberately does NOT execute the suite during deployment so the gate never tests
    the model about to be replaced.
    """
    with store.session(tenant_id) as sess:
        cases = sess.scalars(
            select(TruthCaseRow).where(
                TruthCaseRow.project_id == project_id,
                TruthCaseRow.tenant_id == tenant_id,
                TruthCaseRow.status == "approved",
            )
        ).all()
        if not cases:
            return {"project_id": project_id, "verdict": "NOT_RUN", "total_cases": 0, "passed_cases": 0}
        evaluated = [c for c in cases if c.last_passed is not None]
        if not evaluated:
            return {"project_id": project_id, "verdict": "NOT_RUN", "total_cases": len(cases), "passed_cases": 0}
        passed = sum(1 for c in evaluated if c.last_passed is True)
        verdict = "PASS" if passed == len(evaluated) else "FAIL"
        return {
            "project_id": project_id,
            "verdict": verdict,
            "total_cases": len(evaluated),
            "passed_cases": passed,
            "accuracy_pct": round((passed / len(evaluated)) * 100.0, 2),
        }
