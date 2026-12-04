"""Enterprise Migration Advisor package.

Analyzes a BI workspace (e.g., Microsoft Fabric) against a target data platform
(e.g., Snowflake), ranking models by usage, verifying target tables/columns,
surfacing every synced and pending measure, detecting target conflicts, and
orchestrating multi-model batch syncs.
"""

from semabridge.advisor.models import (
    AdvisorScanJobStatus,
    AdvisorScanRequest,
    BatchSyncRequest,
    BatchSyncResult,
    ConflictDecisionRequest,
    ConflictItem,
    MeasureReadiness,
    MissingColumnDetail,
    ModelAssessment,
    TableReadiness,
    WorkspaceAssessment,
)

__all__ = [
    "AdvisorScanJobStatus",
    "AdvisorScanRequest",
    "BatchSyncRequest",
    "BatchSyncResult",
    "ConflictDecisionRequest",
    "ConflictItem",
    "MeasureReadiness",
    "MissingColumnDetail",
    "ModelAssessment",
    "TableReadiness",
    "WorkspaceAssessment",
]

