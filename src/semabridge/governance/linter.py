"""SIR-native CI/CD semantic model linter (stewardship, docs, naming, collision checks)."""

from __future__ import annotations

import re
from typing import Any, Dict, List

from semabridge.sir import SIRModel


def _norm_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name or "").strip().lower())


def lint_sir_model(model: SIRModel) -> Dict[str, Any]:
    """Walk SIRModel for stewardship, documentation, naming, and separator-normalised collisions."""
    findings: List[Dict[str, str]] = []
    seen_metrics: Dict[str, str] = {}

    for m in model.metrics:
        if not m.presentation.description.strip():
            findings.append({"severity": "warning", "rule": "documentation_completeness", "object": m.metric_id, "message": f"Metric '{m.source_name}' has no description."})
        if not m.presentation.business_owner.strip():
            findings.append({"severity": "warning", "rule": "stewardship", "object": m.metric_id, "message": f"Metric '{m.source_name}' has no business owner."})
        nk = _norm_key(m.source_name)
        if nk in seen_metrics:
            findings.append({"severity": "error", "rule": "naming_collision", "object": m.metric_id, "message": f"Metric '{m.source_name}' collides with '{seen_metrics[nk]}' after separator normalisation."})
        else:
            seen_metrics[nk] = m.source_name

    for tbl in model.tables:
        if not tbl.presentation.description.strip():
            findings.append({"severity": "warning", "rule": "documentation_completeness", "object": tbl.table_id, "message": f"Table '{tbl.source_name}' has no description."})

    errors = sum(1 for f in findings if f["severity"] == "error")
    warnings = sum(1 for f in findings if f["severity"] == "warning")
    return {"passed": errors == 0, "error_count": errors, "warning_count": warnings, "findings": findings}
