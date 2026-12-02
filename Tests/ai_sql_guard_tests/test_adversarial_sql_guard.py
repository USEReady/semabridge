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
