"""ORM models for AI query execution receipts, project-scoped verified queries,
and per-metric reconciliation certifications."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, validates

from semabridge.repository.orm.base import Base
from semabridge.repository.schema_compat import PROJECT_ID_LENGTH

_UTC_DT = DateTime(timezone=True)


def _new_id() -> str:
    return str(uuid.uuid4())


class AIQueryExecutionRow(Base):
    """Receipt of one query execution against a real warehouse.

    Only non-simulated successful receipts satisfy the verified-query gate.
    """

    __tablename__ = "ai_query_executions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    project_id: Mapped[Optional[str]] = mapped_column(String(PROJECT_ID_LENGTH), nullable=True, index=True)
    question: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sql: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_sql: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    view_name: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    target: Mapped[Optional[str]] = mapped_column(String(50), nullable=True, default="SNOWFLAKE")
    user_id: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    executed_at: Mapped[datetime] = mapped_column(_UTC_DT, server_default=func.now(), nullable=False)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_simulated: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    execution_time_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"<AIQueryExecutionRow(id={self.id}, success={self.success}, rows={self.row_count})>"


class AIVerifiedQueryRow(Base):
    """Project-scoped, human-confirmed question/SQL pair backed by a live execution."""

    __tablename__ = "ai_verified_queries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    project_id: Mapped[str] = mapped_column(String(PROJECT_ID_LENGTH), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    sql: Mapped[str] = mapped_column(Text, nullable=False)
    view_name: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    target: Mapped[Optional[str]] = mapped_column(String(50), nullable=True, default="SNOWFLAKE")
    domain: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    verified_by: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    verified_at: Mapped[int] = mapped_column(Integer, nullable=False)  # Unix epoch seconds
    is_onboarding: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(_UTC_DT, server_default=func.now(), nullable=False)
    execution_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)

    def __repr__(self) -> str:
        return f"<AIVerifiedQueryRow(project_id={self.project_id}, name={self.name})>"


class MetricCertification(Base):
    """Per-metric BI-vs-warehouse reconciliation certification record."""

    __tablename__ = "ai_metric_certifications"
    __table_args__ = (
        Index("ix_ai_cert_proj_metric", "project_id", "metric_name"),
        Index("ix_ai_cert_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    project_id: Mapped[Optional[str]] = mapped_column(String(PROJECT_ID_LENGTH), nullable=True)
    domain: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    metric_name: Mapped[str] = mapped_column(String(255), nullable=False)
    view_metric: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    dimensions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    certification_badge: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    dax_query: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sql_query: Mapped[str] = mapped_column(Text, nullable=False, default="")
    dax_row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sql_row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    matched_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    mismatched_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_absolute_delta: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    max_percentage_delta: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    absolute_tolerance: Mapped[float] = mapped_column(Float, nullable=False, default=0.01)
    relative_tolerance: Mapped[float] = mapped_column(Float, nullable=False, default=0.0001)
    max_mismatch_percentage: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    certified_by: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    certified_at: Mapped[datetime] = mapped_column(_UTC_DT, nullable=False)


class BITruthCaseRow(Base):
    """Certified, draft, or rejected Q&A accuracy benchmarking test case."""

    __tablename__ = "ai_truth_cases"
    __table_args__ = (
        Index("ix_ai_truth_case_proj", "project_id"),
        Index("ix_ai_truth_case_status", "status"),
        Index("ix_ai_truth_case_metric", "metric_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    project_id: Mapped[Optional[str]] = mapped_column(String(PROJECT_ID_LENGTH), nullable=True)
    domain: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    metric_name: Mapped[str] = mapped_column(String(255), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    expected_sql: Mapped[str] = mapped_column(Text, nullable=False)
    expected_dax: Mapped[str] = mapped_column(Text, nullable=False, default="")
    expected_row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_value_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    power_bi_reference_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    certified_parity: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True, default=False)
    expected_evaluated_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    evaluation_status: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    evaluation_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    dimensions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    windows_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    is_critical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tolerance: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    question_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="total")

    def __repr__(self) -> str:
        return f"<BITruthCaseRow(id={self.id}, metric={self.metric_name}, status={self.status})>"


class BITruthRunRow(Base):
    """Historical execution run record for the BI-Truth test suite."""

    __tablename__ = "ai_truth_runs"
    __table_args__ = (
        Index("ix_ai_truth_run_proj", "project_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    project_id: Mapped[Optional[str]] = mapped_column(String(PROJECT_ID_LENGTH), nullable=True)
    run_at: Mapped[str] = mapped_column(String(64), nullable=False)
    total_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    accuracy_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    results_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")

    def __repr__(self) -> str:
        return f"<BITruthRunRow(id={self.id}, score={self.accuracy_score})>"


class MetricComparisonConfigRow(Base):
    """Project-level or metric-level comparison configuration (tolerance, floor, null policy)."""

    __tablename__ = "metric_comparison_configs"
    __table_args__ = (
        Index("ix_metric_cmp_cfg_proj_metric", "project_id", "metric_name", unique=True),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    project_id: Mapped[str] = mapped_column(String(PROJECT_ID_LENGTH), nullable=False, index=True)
    metric_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)  # NULL implies project default
    source_platform: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, default="fabric")
    target_platform: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, default="snowflake")
    target_semantic_view: Mapped[Optional[str]] = mapped_column(String(512), nullable=True, default="")
    tolerance_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.01)
    absolute_floor: Mapped[float] = mapped_column(Float, nullable=False, default=0.01)
    null_policy: Mapped[str] = mapped_column(String(64), nullable=False, default="STRICT_NULL")
    execution_timeout: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    configuration: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(_UTC_DT, server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_UTC_DT, server_default=func.now(), onupdate=func.now(), nullable=False)

    @property
    def metric_id(self) -> Optional[str]:
        return self.metric_name

    @property
    def tolerance_percentage(self) -> float:
        return self.tolerance_pct

    def __repr__(self) -> str:
        return f"<MetricComparisonConfigRow(project={self.project_id}, metric={self.metric_name}, tol={self.tolerance_pct})>"


_CANONICAL_LOWERCASE_PLATFORMS = frozenset({"cross_platform", "golden_dataset"})


def _normalize_run_platform(value: Optional[str]) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    low = cleaned.lower()
    if low in _CANONICAL_LOWERCASE_PLATFORMS:
        return low
    if "," in cleaned:
        return ",".join(part.strip().lower() for part in cleaned.split(",") if part.strip())
    return cleaned.upper()


class MetricComparisonRunRow(Base):
    """Historical run of real-time source-to-target metric comparison."""

    __tablename__ = "metric_comparison_runs"
    __table_args__ = (
        Index("ix_metric_cmp_run_proj", "project_id"),
        Index("ix_metric_cmp_run_metric", "project_id", "metric_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    project_id: Mapped[str] = mapped_column(String(PROJECT_ID_LENGTH), nullable=False)
    configuration_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    metric_name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_platform: Mapped[str] = mapped_column(String(64), nullable=False)
    target_platform: Mapped[str] = mapped_column(String(64), nullable=False)
    target_view: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    execution_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="LIVE")
    source_query: Mapped[str] = mapped_column(Text, nullable=False, default="")
    target_query: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    target_value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    variance_pct: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    absolute_difference: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tolerance_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.01)
    verdict: Mapped[str] = mapped_column(String(32), nullable=False, default="NOT_COMPARABLE")
    source_execution_status: Mapped[str] = mapped_column(String(32), nullable=False, default="SUCCESS")
    target_execution_status: Mapped[str] = mapped_column(String(32), nullable=False, default="SUCCESS")
    source_execution_duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    target_execution_duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    execution_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    mock_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    execution_metadata: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    executed_at: Mapped[datetime] = mapped_column(_UTC_DT, server_default=func.now(), nullable=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(_UTC_DT, nullable=True)

    @validates("source_platform", "target_platform")
    def _validate_platform_casing(self, _key: str, value: Optional[str]) -> str:
        return _normalize_run_platform(value)

    @validates("execution_mode")
    def _validate_execution_mode_casing(self, _key: str, value: Optional[str]) -> str:
        cleaned = str(value or "").strip().upper()
        return cleaned or "LIVE"

    @property
    def metric_id(self) -> str:
        return self.metric_name

    @property
    def absolute_variance(self) -> Optional[float]:
        return self.absolute_difference

    @property
    def percentage_variance(self) -> Optional[float]:
        return self.variance_pct

    @property
    def tolerance_percentage(self) -> float:
        return self.tolerance_pct

    @property
    def generated_dax(self) -> str:
        return self.source_query

    @property
    def generated_sql(self) -> str:
        return self.target_query

    @property
    def created_at(self) -> datetime:
        return self.executed_at

    def __repr__(self) -> str:
        return f"<MetricComparisonRunRow(id={self.id}, metric={self.metric_name}, verdict={self.verdict})>"


class AIImpactRunRow(Base):
    """Persisted AI Impact Check run for description drift traceability."""

    __tablename__ = "ai_impact_runs"
    __table_args__ = (
        Index("ix_ai_impact_run_proj", "project_id"),
        Index("ix_ai_impact_run_event", "drift_event_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_id)
    project_id: Mapped[Optional[str]] = mapped_column(String(PROJECT_ID_LENGTH), nullable=True)
    drift_event_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    view_name: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    object_name: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="METRIC")
    classification: Mapped[str] = mapped_column(String(32), nullable=False, default="UNCLASSIFIED")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    question_source: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    questions_tested: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    questions_compared: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    questions_changed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    questions_unchanged: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    questions_not_comparable: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    overall_impact: Mapped[str] = mapped_column(String(32), nullable=False, default="NOT_ASSESSED")
    partial_failure_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    results_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(_UTC_DT, server_default=func.now(), nullable=False)


# Backward-compatible aliases (names used by the ontology_validations branch).
QueryExecutionHistory = AIQueryExecutionRow
VerifiedQuery = AIVerifiedQueryRow
