"""Symbolic and Live Mathematical Verification Engine."""

from __future__ import annotations

from semabridge.verifier.calc_columns import demote_failing_calculated_columns
from semabridge.verifier.duckdb_symbolic import (
    MetricVerificationResult,
    SymbolicVerificationReport,
    check_metric_equivalence,
    verify_model_symbolically,
)

__all__ = [
    "MetricVerificationResult",
    "SymbolicVerificationReport",
    "check_metric_equivalence",
    "demote_failing_calculated_columns",
    "verify_model_symbolically",
]
