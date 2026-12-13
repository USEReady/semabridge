"""Normalized Multi-Tenant SQLAlchemy 2.0 Schema (RLS + RBAC + Accounts + Drift + Audit)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


ACTIVE_RUN_STATUSES: tuple[str, ...] = ("queued", "running")
ACTIVE_RUN_PREDICATE = "status IN ('queued', 'running')"


class ProjectRole(str, Enum):
    VIEWER = "viewer"
    EDITOR = "editor"
    ADMIN = "admin"


class SavedAccountRow(Base):
    """Fernet-encrypted saved connector accounts (Snowflake, Databricks, Fabric, Tableau)."""

    __tablename__ = "sb_saved_accounts"

    # Account ids are only unique within a tenant (composite key, migration 0004).
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True, default="default")
    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    plugin_id: Mapped[str] = mapped_column(String(48), index=True, nullable=False)
    auth_mode: Mapped[str] = mapped_column(String(48), default="pat")
    config_json: Mapped[str] = mapped_column(Text, default="{}")
    encrypted_secrets: Mapped[str] = mapped_column(Text, default="")
    last_test_status: Mapped[str] = mapped_column(String(24), default="untested")
    last_test_message: Mapped[str] = mapped_column(Text, default="")
    last_tested_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), default="local_admin")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class LocalFolderRow(Base):
    """Registered local folders scanned for .pbix / .bim / .twb / .twbx files."""

    __tablename__ = "sb_local_folders"

    folder_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    label: Mapped[str] = mapped_column(String(160), nullable=False)
    folder_path: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class AiProviderConfigRow(Base):
    """Configured AI providers for Neuro-Symbolic SIR lifting & Ask AI."""

    __tablename__ = "sb_ai_providers"

    provider_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    provider_kind: Mapped[str] = mapped_column(String(48), nullable=False)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), default="")
    endpoint_url: Mapped[str] = mapped_column(Text, default="")
    encrypted_api_key: Mapped[str] = mapped_column(Text, default="")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class WorkspacePreferenceRow(Base):
    """Tenant/system-wide preferences & global configuration."""

    __tablename__ = "sb_workspace_preferences"

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    preferences_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now, onupdate=_utc_now)


class ProjectRow(Base):
    __tablename__ = "sb_projects"

    project_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    source_plugin: Mapped[str] = mapped_column(String(48), nullable=False)
    target_plugin: Mapped[str] = mapped_column(String(48), nullable=False)
    source_account_id: Mapped[str] = mapped_column(String(64), default="")
    target_account_id: Mapped[str] = mapped_column(String(64), default="")
    source_model_key: Mapped[str] = mapped_column(String(255), index=True, default="")
    source_config_json: Mapped[str] = mapped_column(Text, default="{}")
    target_config_json: Mapped[str] = mapped_column(Text, default="{}")
    owner_id: Mapped[str] = mapped_column(String(128), index=True, default="local_admin")
    readiness_fingerprint: Mapped[str] = mapped_column(String(64), default="")
    readiness_status: Mapped[str] = mapped_column(String(32), default="unverified")
    readiness_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    deployed_view_fqn: Mapped[str] = mapped_column(String(255), default="")
    active_names_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now, onupdate=_utc_now)


class ProjectMemberRow(Base):
    __tablename__ = "sb_project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_proj_member"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), ForeignKey("sb_projects.project_id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    role: Mapped[str] = mapped_column(String(24), default=ProjectRole.VIEWER.value)
    granted_by: Mapped[str] = mapped_column(String(128), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class SirSnapshotRow(Base):
    __tablename__ = "sb_sir_snapshots"

    snapshot_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), ForeignKey("sb_projects.project_id", ondelete="CASCADE"), index=True)
    version_tag: Mapped[int] = mapped_column(Integer, nullable=False)
    model_hash: Mapped[str] = mapped_column(String(64), index=True)
    sir_json: Mapped[str] = mapped_column(Text, nullable=False)
    drop_ledger_json: Mapped[str] = mapped_column(Text, default="{}")
    artifacts_json: Mapped[str] = mapped_column(Text, default="{}")
    created_by: Mapped[str] = mapped_column(String(128), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class RunJobRow(Base):
    __tablename__ = "sb_run_jobs"
    __table_args__ = (
        Index("ix_run_jobs_status_created", "status", "created_at"),
        # At most one queued/running run per project (race-safe on SQLite and PostgreSQL).
        Index(
            "uq_run_jobs_active_project",
            "project_id",
            unique=True,
            sqlite_where=text(ACTIVE_RUN_PREDICATE),
            postgresql_where=text(ACTIVE_RUN_PREDICATE),
        ),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), ForeignKey("sb_projects.project_id", ondelete="CASCADE"), index=True)
    run_kind: Mapped[str] = mapped_column(String(24), default="dry_run")
    status: Mapped[str] = mapped_column(String(24), default="queued")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    worker_id: Mapped[str] = mapped_column(String(96), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    summary_json: Mapped[str] = mapped_column(Text, default="{}")
    error_message: Mapped[str] = mapped_column(Text, default="")
    triggered_by: Mapped[str] = mapped_column(String(128), default="local_admin")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class TruthCaseRow(Base):
    __tablename__ = "sb_truth_cases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "project_id", "metric_id", name="uq_truth_case_metric"),
    )

    case_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    metric_id: Mapped[str] = mapped_column(String(128))
    question: Mapped[str] = mapped_column(Text, nullable=False)
    expected_source_value: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    expected_sql: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="approved")
    source_value_origin: Mapped[str] = mapped_column(String(24), default="")  # "live_source" | "editor"
    source_value_entered_by: Mapped[str] = mapped_column(String(128), default="")
    last_target_value: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    last_passed: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class VerifiedQueryRow(Base):
    """Reviewed & execution-verified Ask AI SQL queries per project."""

    __tablename__ = "sb_verified_queries"

    query_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    sql_text: Mapped[str] = mapped_column(Text, nullable=False)
    verified_by: Mapped[str] = mapped_column(String(128), default="local_admin")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class EvidenceApprovalRow(Base):
    __tablename__ = "sb_evidence_approvals"

    approval_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    approved_by: Mapped[str] = mapped_column(String(128))
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class CanonicalMetricRow(Base):
    __tablename__ = "sb_canonical_metrics"

    # One canonical definition per metric id *per tenant* (composite key, migration 0004).
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True, default="default")
    metric_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    label: Mapped[str] = mapped_column(String(160))
    canonical_expr_hash: Mapped[str] = mapped_column(String(64))
    source_project_id: Mapped[str] = mapped_column(String(64))
    promoted_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class DriftScheduleRow(Base):
    """Persistent cron/interval drift monitoring schedules & notification channels."""

    __tablename__ = "sb_drift_schedules"

    schedule_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    cron_expr: Mapped[str] = mapped_column(String(64), default="0 */6 * * *")
    direction: Mapped[str] = mapped_column(String(24), default="both")  # "bi_side" | "data_side" | "both"
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    webhook_url: Mapped[str] = mapped_column(Text, default="")
    slack_webhook_url: Mapped[str] = mapped_column(Text, default="")
    email_to: Mapped[str] = mapped_column(String(255), default="")
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class DriftEventRow(Base):
    __tablename__ = "sb_drift_events"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    direction: Mapped[str] = mapped_column(String(24))
    severity: Mapped[str] = mapped_column(String(24), default="warning")
    summary: Mapped[str] = mapped_column(Text)
    details_json: Mapped[str] = mapped_column(Text, default="{}")
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    alert_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class DriftFindingRow(Base):
    """Per-object SIR drift finding with lifecycle state and review audit."""

    __tablename__ = "sb_drift_findings"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "project_id", "direction", "object_kind", "object_id",
            name="ux_drift_finding_identity",
        ),
    )

    finding_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    event_id: Mapped[str] = mapped_column(String(64), index=True, default="")
    direction: Mapped[str] = mapped_column(String(24))
    object_kind: Mapped[str] = mapped_column(String(16))  # metric | table | join
    object_id: Mapped[str] = mapped_column(String(255))
    category: Mapped[str] = mapped_column(String(32))  # MODIFIED | REMOVED | JOIN_CHANGED
    severity: Mapped[str] = mapped_column(String(24), default="warning")
    baseline_hash: Mapped[str] = mapped_column(String(128), default="")
    live_hash: Mapped[str] = mapped_column(String(128), default="")
    detail_json: Mapped[str] = mapped_column(Text, default="{}")
    state: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    review_actor: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    review_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str] = mapped_column(Text, default="")


class AuditEventRow(Base):
    __tablename__ = "sb_audit_events"
    __table_args__ = (Index("ix_audit_proj_created", "project_id", "created_at"),)

    audit_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), index=True, default="")
    actor: Mapped[str] = mapped_column(String(128), index=True)
    action: Mapped[str] = mapped_column(String(64))
    object_type: Mapped[str] = mapped_column(String(48))
    object_id: Mapped[str] = mapped_column(String(128))
    diff_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class DeployLeaseRow(Base):
    """Cross-process deployment mutual-exclusion lease (epoch-second expiry)."""

    __tablename__ = "sb_deploy_leases"

    scope: Mapped[str] = mapped_column(String(128), primary_key=True)
    holder: Mapped[str] = mapped_column(String(128), nullable=False)
    acquired_at: Mapped[float] = mapped_column(Float, nullable=False)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False)


class DeployJournalRow(Base):
    """Append-only statement journal of executed deployment plan steps."""

    __tablename__ = "sb_deploy_journal"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    phase: Mapped[str] = mapped_column(String(24), nullable=False)
    object_name: Mapped[str] = mapped_column(String(255), default="")
    sql_text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    recorded_at: Mapped[float] = mapped_column(Float, nullable=False)
    error: Mapped[str] = mapped_column(Text, default="")


class AdvisorAssessmentRow(Base):
    """Persisted Migration Advisor workspace assessment (JSON payload), shared by every replica."""

    __tablename__ = "sb_advisor_assessments"
    __table_args__ = (Index("ix_advisor_tenant_created", "tenant_id", "created_at"),)

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True, default="default")
    assessment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class GoldenDatasetRow(Base):
    """Version-pinned reference dataset for a deployed metric/slice."""

    __tablename__ = "sb_golden_datasets"
    __table_args__ = (Index("ix_golden_proj_metric", "project_id", "metric_id", "version"),)

    dataset_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, default="default")
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    metric_id: Mapped[str] = mapped_column(String(128))
    dimension_key: Mapped[str] = mapped_column(String(160), default="")
    name: Mapped[str] = mapped_column(String(160), default="")
    snapshot_hash: Mapped[str] = mapped_column(String(128), default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    headers_json: Mapped[str] = mapped_column(Text, default="[]")
    rows_json: Mapped[str] = mapped_column(Text, default="[]")
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    duplicate_keys_count: Mapped[int] = mapped_column(Integer, default=0)
    null_count: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(128), default="local_admin")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
