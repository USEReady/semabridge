"""Pydantic contracts for the SIR-native Enterprise Migration Advisor."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class AdvisorScanRequest(BaseModel):
    """Input scope for scanning any SPI source plugin against any SPI target plugin."""

    source_platform: str = Field(..., min_length=1)
    workspace_id: str = Field(default="")
    workspace_name: Optional[str] = Field(default=None)
    source_database: Optional[str] = Field(default=None)
    source_schema: Optional[str] = Field(default=None)
    source_account_id: Optional[str] = Field(default=None)
    target_platform: str = Field(..., min_length=1)
    target_database: str = Field(default="")
    target_schema: str = Field(default="")
    target_warehouse: Optional[str] = Field(default=None)
    target_account_id: Optional[str] = Field(default=None)
    usage_window_days: int = Field(default=90, ge=7, le=365)


class MeasureReadiness(BaseModel):
    """Full readiness detail for a single SIR metric (zero truncation)."""

    name: str
    table: str = ""
    expression: str = ""
    status: Literal["synced", "pending"] = "pending"
    target_expression: Optional[str] = None
    has_conflict: bool = False
    comparison_status: Literal["comparable", "not_comparable"] = "comparable"
    is_deployable: bool = True
    referenced_columns: List[str] = Field(default_factory=list)


class MissingColumnDetail(BaseModel):
    """A column required by a table, SIR metric, or report visual that is missing on target."""

    table: str
    column: str
    required_by: List[str] = Field(default_factory=list)


class TableReadiness(BaseModel):
    """Target data-layer presence for one SIR table."""

    name: str
    target_table: Optional[str] = None
    table_kind: str = "physical"
    status: Literal["present", "missing", "ambiguous", "non_physical"] = "present"
    match_rule: Optional[Literal["exact", "normalised", "suffix", "ambiguous"]] = None
    ambiguous_candidates: List[str] = Field(default_factory=list)
    column_count: int = 0
    present_columns: List[str] = Field(default_factory=list)
    missing_columns: List[str] = Field(default_factory=list)


class ConflictItem(BaseModel):
    """Formula drift, cross-model overlap, or schema mismatch conflict."""

    id: str
    type: Literal["Formula Drift", "Cross-Model Overlap", "Schema Mismatch", "Not Comparable"]
    item: str
    detail: str
    source_expression: Optional[str] = None
    target_expression: Optional[str] = None
    resolved: bool = False
    canonical_choice: Optional[str] = None


class ModelAssessment(BaseModel):
    """Complete migration readiness profile for one semantic model."""

    id: str
    name: str
    suggested: bool = False
    rank: int = 1
    priority_score: float = 0.0
    views_window: Optional[int] = None  # None = usage not tracked for this source
    users_window: Optional[int] = None
    usage_tracked: bool = False
    last_viewed: str = "Unknown"
    usage_source: str = "sir_metadata"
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
    not_comparable_count: int = 0
    usage_tracked: bool = False


class WorkspaceAssessment(BaseModel):
    """Full persisted scan result for a source -> target pair."""

    assessment_id: str
    created_at: str
    source_platform: str
    workspace_id: str
    workspace_name: str
    source_account_id: str = ""
    target_platform: str
    target_database: str
    target_schema: str
    target_warehouse: Optional[str] = None
    target_account_id: str = ""
    usage_window_days: int = 90
    usage_tracked: bool = False
    target_tables_discovered: int = 0
    target_views_discovered: int = 0
    warnings: List[str] = Field(default_factory=list)
    summary: WorkspaceSummary = Field(default_factory=WorkspaceSummary)
    models: List[ModelAssessment] = Field(default_factory=list)


class ConflictDecisionRequest(BaseModel):
    resolved: bool = True
    canonical_choice: Optional[str] = "source"


class BatchSyncRequest(BaseModel):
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

