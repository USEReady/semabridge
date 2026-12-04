"""Adversarial SQL injection and mutation tests verifying which guard layer catches each payload."""
from __future__ import annotations

import pytest

from semabridge.ai.sql_validator import validate_and_rewrite_generated_sql
from semabridge.connectors.sql_guard import SQLSecurityGuardError, validate_read_only_sql


def test_direct_mutation_refused_by_semantic_validator_and_read_only_guard():
    payload = "DROP TABLE SEMABRIDGE.HUMAN_RESOURCES.USERS"

    # Layer 1: semantic validator (sql_validator.WRITE_START)
    res = validate_and_rewrite_generated_sql(
        sql=payload,
        prompt="drop users",
        dialect="snowflake",
    )
    assert res.allowed is False
    assert "WRITE_STATEMENT" in (res.warnings or [])

    # Layer 2: connectors/sql_guard.validate_read_only_sql
    with pytest.raises(SQLSecurityGuardError):
        validate_read_only_sql(payload)


def test_multi_statement_payload_refused_by_read_only_guard():
    payload = "SELECT 1; DROP TABLE SEMABRIDGE.HUMAN_RESOURCES.USERS"

    # Multi-statement is caught by connectors/sql_guard.validate_read_only_sql single-statement rule
    with pytest.raises(SQLSecurityGuardError, match="exactly one statement"):
        validate_read_only_sql(payload)


def test_nested_dml_in_cte_refused_by_sqlglot_ast_guard():
    payload = "WITH x AS (DELETE FROM SEMABRIDGE.HUMAN_RESOURCES.USERS RETURNING *) SELECT * FROM x"

    # Starts with WITH ... SELECT, so regex prefix checks do not catch the inner DELETE;
    # connectors/sql_guard.validate_read_only_sql SQLGlot AST check catches exp.Delete.
    with pytest.raises(SQLSecurityGuardError):
        validate_read_only_sql(payload)


def test_execute_query_endpoint_refuses_adversarial_payloads():
    from fastapi import HTTPException
    from semabridge.api.routers.ai_router import ExecuteQueryRequest, execute_semantic_query

    for payload in (
        "SELECT 1; DROP TABLE users",
        "WITH x AS (DELETE FROM users RETURNING *) SELECT * FROM x",
        "INSERT INTO users VALUES (1, 'attacker')",
    ):
        req = ExecuteQueryRequest(
            sql=payload,
            question="Show revenue; DROP TABLE users",
            project_id="proj-ai_sample_test",
        )
        with pytest.raises(HTTPException) as exc_info:
            execute_semantic_query(req, user_id="test-user")
        assert exc_info.value.status_code == 400


@pytest.mark.parametrize(
    "payload,expected_fragment",
    [
        ("COPY INTO tbl FROM @stage", "COPY"),
        ("CREATE TASK my_task AS SELECT 1", "CREATE"),
        ("ALTER WAREHOUSE wh RESUME", "ALTER"),
        ("COMMENT ON TABLE foo IS 'bar'", "COMMENT"),
        ("WITH cte AS (UPDATE tbl AS t SET a = 1) SELECT * FROM cte", "UPDATE"),
        (
            "WITH cte AS (ALTER WAREHOUSE wh RESUME) SELECT * FROM cte",
            "ALTER|unparseable",
        ),
    ],
)
def test_ast_guard_refuses_all_regex_gap_bypass_payloads(payload: str, expected_fragment: str):
    """Pin AST + parse-failure refusal for COPY INTO, CREATE TASK, ALTER WAREHOUSE,
    COMMENT ON, aliased nested UPDATE, and nested Command inside CTE."""
    import re

    with pytest.raises(SQLSecurityGuardError) as exc_info:
        validate_read_only_sql(payload, warn_only=False)
    assert re.search(expected_fragment, str(exc_info.value), re.IGNORECASE)
