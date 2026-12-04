"""Pydantic contracts for the Enterprise Migration Advisor."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class AdvisorScanRequest(BaseModel):
    """Input scope for scanning any supported source against any supported target."""

    source_platform: str = Field(..., min_length=1, description="Source platform (fabric | pbix | snowflake | databricks)")
    workspace_id: str = Field(default="", description="Source Fabric workspace ID, PBIX folder path, or source catalog/database")
    workspace_name: Optional[str] = Field(default=None, description="Human-readable source scope name")
    source_database: Optional[str] = Field(default=None, description="Optional source database/catalog")
    source_schema: Optional[str] = Field(default=None, description="Optional source schema")
    target_platform: str = Field(..., min_length=1, description="Target platform (snowflake | databricks | fabric)")
    target_database: str = Field(default="", description="Target database, catalog, or workspace ID")
    target_schema: str = Field(default="", description="Target schema or workspace name")
    target_warehouse: Optional[str] = Field(default=None, description="Optional Snowflake warehouse")
    usage_window_days: int = Field(default=90, ge=7, le=365, description="Usage lookback window in days")
    identity_id: Optional[str] = Field(default=None, description="Optional saved account/identity ID")


class MeasureReadiness(BaseModel):
    """Full readiness detail for a single measure (never truncated)."""

    name: str
    table: str = ""
    expression: str = ""
    status: Literal["synced", "pending"] = "pending"
    target_expression: Optional[str] = None
    has_conflict: bool = False
    referenced_columns: List[str] = Field(default_factory=list)


class MissingColumnDetail(BaseModel):
    """A column required by a model table or DAX measure that is missing on target."""

    table: str
    column: str
    required_by: List[str] = Field(default_factory=list)


class TableReadiness(BaseModel):
    """Target data-layer presence for one semantic model table."""

    name: str
    target_table: Optional[str] = None
    status: Literal["present", "missing"] = "present"
    column_count: int = 0
    present_columns: List[str] = Field(default_factory=list)
    missing_columns: List[str] = Field(default_factory=list)


class ConflictItem(BaseModel):
    """A formula drift, cross-model overlap, or schema mismatch conflict."""

    id: str
    type: Literal["Formula Drift", "Cross-Model Overlap", "Schema Mismatch"]
    item: str
    detail: str
    source_expression: Optional[str] = None
    target_expression: Optional[str] = None
    resolved: bool = False
    canonical_choice: Optional[str] = None


class ModelAssessment(BaseModel):
    """Complete migration readiness profile for one semantic model in the workspace."""

    id: str
    name: str
    suggested: bool = False
    rank: int = 1
    priority_score: float = 0.0
    views_window: int = 0
    users_window: int = 0
    last_viewed: str = "Unknown"
    usage_source: str = "metadata_heuristic"
    total_measures: int = 0
    deployed_measures: int = 0
    sync_pct: int = 0
    all_measures: List[MeasureReadiness] = Field(default_factory=list)
    tables: List[TableReadiness] = Field(default_factory=list)
    missing_tables: List[str] = Field(default_factory=list)
    missing_columns: List[MissingColumnDetail] = Field(default_factory=list)
    conflicts: List[ConflictItem] = Field(default_factory=list)
    target_view_name: str = ""
    target_exists: bool = False
    existing_project_id: Optional[str] = None
    ready_to_sync: bool = False
    definition_error: Optional[str] = None


class WorkspaceSummary(BaseModel):
    """Executive coverage KPIs for the scanned workspace."""

    suggested_total: int = 0
    suggested_synced: int = 0
    suggested_pending: int = 0
    suggested_pct: int = 0
    all_total: int = 0
    all_synced: int = 0
    all_pending: int = 0
    all_unused: int = 0
    all_pct: int = 0
    blocked_models: int = 0
    missing_tables_total: int = 0
    missing_columns_total: int = 0
    open_conflicts: int = 0


class WorkspaceAssessment(BaseModel):
    """Full persisted scan result for a workspace -> target pair."""

    assessment_id: str
    created_at: str
    source_platform: str
    workspace_id: str
    workspace_name: str
    target_platform: str
    target_database: str
    target_schema: str
    target_warehouse: Optional[str] = None
    usage_window_days: int = 90
    target_tables_discovered: int = 0
    target_views_discovered: int = 0
    warnings: List[str] = Field(default_factory=list)
    summary: WorkspaceSummary = Field(default_factory=WorkspaceSummary)
    models: List[ModelAssessment] = Field(default_factory=list)


class ConflictDecisionRequest(BaseModel):
    """Approve or revert a conflict resolution decision."""

    resolved: bool = True
    canonical_choice: Optional[str] = "source"


class BatchSyncRequest(BaseModel):
    """Queue sync runs for multiple selected models in one action."""

    model_ids: List[str] = Field(..., min_length=1)
    dry_run: bool = False


class BatchSyncItemResult(BaseModel):
    model_id: str
    model_name: str
    project_id: Optional[str] = None
    run_id: Optional[str] = None
    status: str
    message: str = ""


class BatchSyncResult(BaseModel):
    assessment_id: str
    queued_count: int
    failed_count: int
    items: List[BatchSyncItemResult] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class AdvisorScanJobStatus(BaseModel):
    """Progress and final result for an asynchronous workspace scan job."""

    job_id: str
    status: Literal["running", "completed", "failed"] = "running"
    stage: str = "starting"
    message: str = "Starting workspace scan…"
    completed: int = 0
    total: int = 0
    progress_pct: int = 0
    assessment: Optional[WorkspaceAssessment] = None
    error: Optional[str] = None


