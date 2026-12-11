"""Unit tests for Power Query materialization SQL validation, opt-in unblocking, and AI lifter skip guard."""

from __future__ import annotations

import json
import pytest

from semabridge.ai_lifter import CallableLLMClient, lift_unresolved_metrics
from semabridge.engine.post_deploy import demote_unrenderable_metrics
from semabridge.governance.power_query_materializer import _extract_transpiled_sql, validate_materialization_sql
from semabridge.sir import (
    AggOp,
    ColumnRef,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRExtractionIssue,
    SIRMetric,
    SIRModel,
    SIRTable,
    UnresolvedExpr,
)


def _pq_model() -> SIRModel:
    tbl = SIRTable(
        table_id="indicators",
        source_name="Indicators",
        is_fact=True,
        columns=(
            SIRColumn(column_id="spend", source_name="Spend", data_type=SIRDataType.DECIMAL),
        ),
    )
    return SIRModel(
        model_id="life_exp",
        name="Life Expectancy",
        tables=(tbl,),
        metrics=(
            SIRMetric(
                metric_id="avg_spend",
                source_name="Avg Spend",
                home_table_id="indicators",
                expr=MeasureAgg(
                    op=AggOp.AVG,
                    table_id="indicators",
                    expr=ColumnRef(table_id="indicators", column_id="spend"),
                ),
            ),
            SIRMetric(
                metric_id="broken_spend",
                source_name="Broken Spend",
                home_table_id="indicators",
                expr=UnresolvedExpr(
                    source_dialect="dax",
                    raw_formula="AVERAGE(Indicators[Missing])",
                    reason_code="unknown_column",
                    reason_detail="Unknown column",
                ),
            ),
        ),
        extraction_issues=(
            SIRExtractionIssue(
                object_type="table",
                object_id="indicators",
                source_name="Indicators",
                reason_code="power_query_transform_not_migrated",
                reason_detail="Power Query step(s) Table.Pivot change rows or values of 'Indicators'.",
                disposition="unresolved",
                raw_formula='let Source = ..., Pivoted = Table.Pivot(Source, {}, "k", "v") in Pivoted',
            ),
        ),
    )


def test_demote_unrenderable_respects_materialized_power_query_opt_in() -> None:
    model = _pq_model()

    # Default fail-closed: avg_spend is demoted because indicators has Power Query M transforms
    blocked = demote_unrenderable_metrics(model, "databricks")
    assert blocked.metric_map()["avg_spend"].is_deployable is False

    # Explicit per-table materialization opt-in unblocks avg_spend
    unblocked = demote_unrenderable_metrics(
        model,
        "databricks",
        target_cfg={"materialized_power_query_tables": ["indicators"]},
    )
    assert unblocked.metric_map()["avg_spend"].is_deployable is True

    # Project-wide opt-in also unblocks
    trusted = demote_unrenderable_metrics(
        model,
        "databricks",
        target_cfg={"trust_materialized_power_query": True},
    )
    assert trusted.metric_map()["avg_spend"].is_deployable is True


def test_ai_lifter_skips_power_query_blocked_tables_without_calling_llm() -> None:
    model = _pq_model()
    calls: list[str] = []

    def _never_call(_sys: str, user_prompt: str) -> str:
        calls.append(user_prompt)
        return json.dumps({"kind": "metric_const", "value": 1.0})

    client = CallableLLMClient(provider_name="Anthropic Claude (test)", fn=_never_call)
    _, outcomes = lift_unresolved_metrics(model, client, blocked_table_ids={"indicators"})
    assert calls == []
    assert len(outcomes) == 1
    assert outcomes[0].lifted is False
    assert "Power Query Studio" in (outcomes[0].error or "")


def test_validate_materialization_sql_allows_safe_ddl_and_rejects_destructive() -> None:
    sql = validate_materialization_sql("```sql\nCREATE OR REPLACE VIEW `cat`.`sch`.`indicators` AS SELECT 1 AS spend;\n```")
    assert sql == "CREATE OR REPLACE VIEW `cat`.`sch`.`indicators` AS SELECT 1 AS spend"

    tbl_sql = validate_materialization_sql("CREATE OR REPLACE TABLE DB.SCH.INDICATORS AS SELECT 1 AS SPEND")
    assert tbl_sql.startswith("CREATE OR REPLACE TABLE")

    for bad in [
        "",
        "SELECT 1",
        "DROP TABLE indicators",
        "CREATE OR REPLACE VIEW a AS SELECT 1; DROP TABLE b",
        "CREATE OR REPLACE VIEW a AS DELETE FROM b",
    ]:
        with pytest.raises(ValueError):
            validate_materialization_sql(bad)


def test_extract_transpiled_sql_handles_json_fenced_raw_and_empty() -> None:
    sql1, notes1 = _extract_transpiled_sql('{"sql": "CREATE OR REPLACE VIEW v AS\nSELECT 1", "notes": "ok"}')
    assert "CREATE OR REPLACE VIEW v" in sql1 and notes1 == "ok"

    sql2, _ = _extract_transpiled_sql("Here is the SQL:\n```sql\nCREATE OR REPLACE TABLE t AS SELECT 1;\n```")
    assert sql2 == "CREATE OR REPLACE TABLE t AS SELECT 1"

    sql3, _ = _extract_transpiled_sql("CREATE OR REPLACE VIEW raw_v AS SELECT 1")
    assert sql3 == "CREATE OR REPLACE VIEW raw_v AS SELECT 1"

    with pytest.raises(ValueError, match="empty response"):
        _extract_transpiled_sql("")
