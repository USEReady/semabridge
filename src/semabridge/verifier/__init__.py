"""Dry-Run checks: symbolic verification on a PostgreSQL scratch database (see ``scratch_db``)."""

from __future__ import annotations

from semabridge.verifier.calc_columns import demote_failing_calculated_columns
from semabridge.verifier.scratch_db import VerifierUnavailableError
from semabridge.verifier.symbolic import (
    MetricVerificationResult,
    SymbolicVerificationReport,
    check_metric_equivalence,
    verify_model_symbolically,
)

__all__ = [
    "MetricVerificationResult",
    "SymbolicVerificationReport",
    "VerifierUnavailableError",
    "check_metric_equivalence",
    "demote_failing_calculated_columns",
    "verify_model_symbolically",
]
