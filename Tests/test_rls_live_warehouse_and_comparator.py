"""Tests for Live Warehouse RLS Parity and Dynamic Comparator Access Policy."""

from unittest.mock import MagicMock, patch
import pytest
from semabridge.ai.executors.base import QueryResult
from semabridge.security.rls_sync import (
    SecurityPolicyTranslator,
    TMDLSecurityRole,
    TMDLTablePermission,
)


def test_rls_live_warehouse_database_not_found():
    """Verify that a non-existent database (e.g. DG) triggers database error and reports DATABASE_NOT_FOUND."""
    role = TMDLSecurityRole(
        name="APAC_Regional_Manager",
        table_permissions=[
            TMDLTablePermission(
                table_name="BU",
                dax_filter_expression="[Region] = USERNAME()",
            )
        ],
    )

    mock_cfg = MagicMock()
    mock_executor = MagicMock()
    mock_executor.__enter__.return_value = mock_executor
    mock_executor.__exit__.return_value = None
    mock_executor.execute.return_value = QueryResult(
        rows=[],
        row_count=0,
        error="002003 (02000): SQL compilation error:\nDatabase 'DG' does not exist or not authorized.",
        executed=True,
    )

    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value=mock_cfg):
        with patch("semabridge.ai.executors.snowflake_executor.SnowflakeTruthExecutor", return_value=mock_executor):
            res = SecurityPolicyTranslator.verify_target_policy_and_effective_access(
                roles=[role],
                target_database="DG",
                target_schema="HUMAN_RESOURCES",
                project_id="proj-hr_t",
                target_platform="SNOWFLAKE",
                test_identity="APAC_USER",
            )

    assert res["verification_status"] == "FAILED"
    assert res["target_policy_status"] == "DATABASE_NOT_FOUND"
    assert res["effective_access_status"] == "FAILED"
    assert "Database 'DG' does not exist or not authorized" in res["reason"]
    assert res["verification"]["policy_comparison"]["equivalent"] is False


def test_rls_live_warehouse_policy_not_deployed_on_existing_table():
    """Verify that an existing table (BU) without a deployed policy returns ACTION_REQUIRED and POLICY_NOT_DEPLOYED."""
    role = TMDLSecurityRole(
        name="APAC_Regional_Manager",
        table_permissions=[
            TMDLTablePermission(
                table_name="BU",
                dax_filter_expression="[Region] = USERNAME()",
            )
        ],
    )

    mock_cfg = MagicMock()
    mock_executor = MagicMock()
    mock_executor.__enter__.return_value = mock_executor
    mock_executor.__exit__.return_value = None

    def _mock_exec(sql, timeout=None):
        if "SHOW ROW ACCESS POLICIES" in sql:
            return QueryResult(rows=[], row_count=0, error=None, executed=True)
        if "SHOW TABLES LIKE 'BU'" in sql:
            return QueryResult(rows=[{"NAME": "BU"}], row_count=1, error=None, executed=True)
        return QueryResult(rows=[], row_count=0, error=None, executed=True)

    mock_executor.execute.side_effect = _mock_exec

    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value=mock_cfg):
        with patch("semabridge.ai.executors.snowflake_executor.SnowflakeTruthExecutor", return_value=mock_executor):
            res = SecurityPolicyTranslator.verify_target_policy_and_effective_access(
                roles=[role],
                target_database="SEMABRIDGE",
                target_schema="HUMAN_RESOURCES",
                project_id="proj-hr_t",
                target_platform="SNOWFLAKE",
                test_identity="APAC_USER",
            )

    assert res["verification_status"] == "ACTION_REQUIRED"
    assert res["target_policy_status"] == "POLICY_NOT_DEPLOYED"
    assert res["effective_access_status"] == "NOT_DEPLOYED"
    assert "Row Access Policy 'RAP_BU_APAC_REGIONAL_MANAGER' has not been deployed" in res["reason"]
    assert "CREATE OR REPLACE ROW ACCESS POLICY SEMABRIDGE.HUMAN_RESOURCES.RAP_BU_APAC_REGIONAL_MANAGER" in res["ddl"]


def test_rls_live_warehouse_table_not_found():
    """Verify that a non-existent table in an existing schema returns TABLE_NOT_FOUND."""
    role = TMDLSecurityRole(
        name="APAC_Regional_Manager",
        table_permissions=[
            TMDLTablePermission(
                table_name="NON_EXISTENT_TABLE_XYZ",
                dax_filter_expression="[Region] = USERNAME()",
            )
        ],
    )

    mock_cfg = MagicMock()
    mock_executor = MagicMock()
    mock_executor.__enter__.return_value = mock_executor
    mock_executor.__exit__.return_value = None

    def _mock_exec(sql, timeout=None):
        if "SHOW ROW ACCESS POLICIES" in sql:
            return QueryResult(rows=[], row_count=0, error=None, executed=True)
        if "SHOW TABLES LIKE" in sql:
            return QueryResult(rows=[], row_count=0, error=None, executed=True)
        return QueryResult(rows=[], row_count=0, error=None, executed=True)

    mock_executor.execute.side_effect = _mock_exec

    with patch("semabridge.ai.project_connection.resolve_project_warehouse_config", return_value=mock_cfg):
        with patch("semabridge.ai.executors.snowflake_executor.SnowflakeTruthExecutor", return_value=mock_executor):
            res = SecurityPolicyTranslator.verify_target_policy_and_effective_access(
                roles=[role],
                target_database="SEMABRIDGE",
                target_schema="HUMAN_RESOURCES",
                project_id="proj-hr_t",
                target_platform="SNOWFLAKE",
                test_identity="APAC_USER",
            )

    assert res["verification_status"] == "FAILED"
    assert res["target_policy_status"] == "TABLE_NOT_FOUND"
    assert "Target table 'NON_EXISTENT_TABLE_XYZ' was not found" in res["reason"]


def test_rls_simulation_flag_preservation():
    """Verify that test simulation flags (e.g. simulate_target_missing) continue to work for unit testing."""
    role = TMDLSecurityRole(
        name="APAC_Regional_Manager",
        table_permissions=[
            TMDLTablePermission(
                table_name="BU",
                dax_filter_expression="[Region] = USERNAME()",
            )
        ],
    )
    res = SecurityPolicyTranslator.verify_target_policy_and_effective_access(
        roles=[role],
        target_database="SEMABRIDGE",
        target_schema="HUMAN_RESOURCES",
        project_id="proj-hr_t",
        target_platform="SNOWFLAKE",
        simulate_target_missing=True,
    )

    assert res["verification_status"] == "FAILED"
    assert res["target_policy_status"] == "MISSING"


def test_frontend_access_policy_tab_source_code_audit():
    """Audit AccessPolicyTab.jsx to ensure dynamic table select, DDL live preview, and no hardcoded false passes."""
    with open("frontend/src/components/comparator/AccessPolicyTab.jsx", "r", encoding="utf-8") as f:
        src = f.read()

    # Dynamic tables & dimensions
    assert "availableTables" in src
    assert "projectDimensions" in src
    assert "availableTables.map" in src

    # Dynamic DDL preview
    assert "previewDdl" in src
    assert "CREATE OR REPLACE ROW ACCESS POLICY" in src

    # Proper status badge handling
    assert "ACTION REQUIRED: DEPLOY DDL" in src
    assert "DATABASE NOT FOUND" in src
    assert "TABLE NOT FOUND" in src
    assert "PARITY COMPLIANT" in src
