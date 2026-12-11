"""Power Query Studio: pinned materialization target, compile reads the materialized object, ledger entries.

Replaces the earlier tests that accepted ``CREATE OR REPLACE VIEW <any name>`` (wrong: an editor could replace
any warehouse object) and that checked only deployability while the compiler still read the raw source table.
"""

from __future__ import annotations

import json
from typing import Any, Dict

import pytest

from semabridge.ai_lifter import CallableLLMClient, lift_unresolved_metrics
from semabridge.endpoints.data.databricks.plugin import DatabricksEndpointPlugin
from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.engine.post_deploy import demote_for_target, demote_unrenderable_metrics
from semabridge.engine.power_query_materialization import POWER_QUERY_MATERIALIZED, materialized_object
from semabridge.engine.power_query_sql import extract_transpiled_body, materialization_body, materialization_ddl
from semabridge.sir import (
    AggOp,
    ColumnRef,
    DropLedger,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRExtractionIssue,
    SIRMetric,
    SIRModel,
    SIRTable,
)
from semabridge.sql_ast import SqlDialect

SNOWFLAKE_CFG: Dict[str, Any] = {"database": "DB", "schema": "SCH"}
DATABRICKS_CFG: Dict[str, Any] = {"catalog": "main", "schema": "sem", "source_catalog": "raw", "source_schema": "bronze", "staging_schema": "stg"}


def _pq_model() -> SIRModel:
    tbl = SIRTable(
        table_id="indicators",
        source_name="Indicators",
        is_fact=True,
        physical_platform="sqlserver",
        physical_database="srcdb",
        physical_schema="dbo",
        physical_table="indicators_raw",
        columns=(SIRColumn(column_id="spend", source_name="Spend", data_type=SIRDataType.DECIMAL),),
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
                source_formula="AVERAGE(Indicators[Spend])",
                expr=MeasureAgg(op=AggOp.AVG, table_id="indicators", expr=ColumnRef(table_id="indicators", column_id="spend")),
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


def _materialized_entry(model: SIRModel) -> str:
    entries = [e for e in DropLedger.from_model(model).entries if e.reason_code == POWER_QUERY_MATERIALIZED]
    assert len(entries) == 1 and entries[0].object_id == "indicators"
    return entries[0].reason_detail


def _compiled_text(plugin: Any, model: SIRModel, cfg: Dict[str, Any]) -> str:
    plan = plugin.compile_artifacts(model, cfg)
    return "\n".join([*(s.sql for s in plan.statements), *map(str, plan.artifacts.values())])


def test_power_query_tables_fail_closed_without_opt_in() -> None:
    blocked = demote_unrenderable_metrics(_pq_model(), "databricks")
    assert blocked.metric_map()["avg_spend"].is_deployable is False
    assert not [e for e in DropLedger.from_model(blocked).entries if e.reason_code == POWER_QUERY_MATERIALIZED]


@pytest.mark.parametrize(
    "plugin,cfg,raw_marker",
    [(SnowflakeEndpointPlugin(), SNOWFLAKE_CFG, "INDICATORS_RAW"), (DatabricksEndpointPlugin(), DATABRICKS_CFG, "indicators_raw")],
)
def test_marked_table_compiles_over_the_pinned_materialized_object(plugin: Any, cfg: Dict[str, Any], raw_marker: str) -> None:
    model = _pq_model()
    fqn, _ = materialized_object(plugin, model, cfg, "indicators")
    target_cfg = {**cfg, "materialized_power_query_tables": ["indicators"]}
    ready = demote_for_target(model, plugin.plugin_id, plugin, target_cfg=target_cfg)

    assert ready.metric_map()["avg_spend"].is_deployable
    text = _compiled_text(plugin, ready, target_cfg)
    assert fqn in text and raw_marker not in text
    detail = _materialized_entry(ready)
    assert fqn in detail and "user-asserted" in detail and "not verified against Power BI" in detail


def test_pinned_location_is_each_targets_own_namespace() -> None:
    model = _pq_model()
    assert materialized_object(SnowflakeEndpointPlugin(), model, SNOWFLAKE_CFG, "indicators") == (
        '"DB"."SCH"."INDICATORS_PQ"',
        SqlDialect.SNOWFLAKE,
    )
    assert materialized_object(DatabricksEndpointPlugin(), model, DATABRICKS_CFG, "indicators") == (
        "`raw`.`bronze`.`indicators_pq`",
        SqlDialect.DATABRICKS,
    )


def test_executed_and_trusted_tables_record_provenance() -> None:
    plugin = SnowflakeEndpointPlugin()
    executed_cfg = {
        **SNOWFLAKE_CFG,
        "materialized_power_query_tables": ["indicators"],
        "materialized_power_query_sql": {"indicators": {"sql": "SELECT 1 AS spend", "executed": True}},
    }
    executed = demote_for_target(_pq_model(), "snowflake", plugin, target_cfg=executed_cfg)
    assert "user-reviewed SQL" in _materialized_entry(executed)

    trusted = demote_for_target(_pq_model(), "snowflake", plugin, target_cfg={**SNOWFLAKE_CFG, "trust_materialized_power_query": True})
    assert trusted.metric_map()["avg_spend"].is_deployable
    detail = _materialized_entry(trusted)
    assert "trust_materialized_power_query" in detail and '"DB"."SCH"."INDICATORS_PQ"' in detail


SF_PIN = '"DB"."SCH"."INDICATORS_PQ"'


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT spend FROM SRC.DBO.T",
        "CREATE OR REPLACE VIEW DB.SCH.INDICATORS_PQ AS SELECT spend FROM SRC.DBO.T",
        'CREATE OR REPLACE TABLE "DB".SCH."INDICATORS_PQ" AS SELECT spend FROM SRC.DBO.T;',
        "create or replace view db.sch.indicators_pq as WITH x AS (SELECT 1 AS spend) SELECT spend FROM x",
        "SELECT 'a -- not a comment; DROP' AS spend",
    ],
)
def test_materialization_body_accepts_the_pinned_object_only(sql: str) -> None:
    body = materialization_body(sql, SF_PIN, SqlDialect.SNOWFLAKE)
    assert body.upper().startswith(("SELECT", "WITH"))
    assert materialization_ddl("view", SF_PIN, body).startswith(f"CREATE OR REPLACE VIEW {SF_PIN} AS\n")


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE OR REPLACE TABLE PROD.FINANCE.GL AS SELECT 1",
        'CREATE OR REPLACE VIEW "db"."sch"."indicators_pq" AS SELECT 1',  # quoted lower-case is another object
        "CREATE OR REPLACE VIEW SCH.INDICATORS_PQ AS SELECT 1",
        "CREATE OR REPLACE VIEW DB.SCH.INDICATORS_PQ_X AS SELECT 1",
        "CREATE OR REPLACE TEMP VIEW DB.SCH.INDICATORS_PQ AS SELECT 1",
        "CREATE OR REPLACE TEMPORARY TABLE DB.SCH.INDICATORS_PQ AS SELECT 1",
        "CREATE OR REPLACE SECURE VIEW DB.SCH.INDICATORS_PQ AS SELECT 1",
        "CREATE OR REPLACE /* x */ TABLE PROD.FINANCE.GL AS SELECT 1",
        "CREATE OR REPLACE VIEW DB.SCH.INDICATORS_PQ -- x\n AS SELECT 1",
        "SELECT 1 // trailing",
        "SELECT 1; DROP TABLE PROD.FINANCE.GL",
        "SELECT 1 AS spend; CREATE OR REPLACE TABLE PROD.FINANCE.GL AS SELECT 1",
        "DELETE FROM PROD.FINANCE.GL",
        "SELECT SYSTEM$CANCEL_ALL_QUERIES(1)",
        "WITH x AS (SELECT 1) INSERT INTO t SELECT * FROM x",
        "",
    ],
)
def test_materialization_body_rejects_other_objects_comments_and_statements(sql: str) -> None:
    with pytest.raises(ValueError):
        materialization_body(sql, SF_PIN, SqlDialect.SNOWFLAKE)


def test_databricks_identifiers_compare_case_insensitively() -> None:
    pin = "`raw`.`bronze`.`indicators_pq`"
    assert materialization_body("CREATE OR REPLACE VIEW RAW.Bronze.`INDICATORS_PQ` AS SELECT 1", pin, SqlDialect.DATABRICKS) == "SELECT 1"
    with pytest.raises(ValueError):
        materialization_body("CREATE OR REPLACE VIEW `raw`.`gold`.`indicators_pq` AS SELECT 1", pin, SqlDialect.DATABRICKS)


def test_extract_transpiled_body_from_json_fenced_and_raw() -> None:
    assert extract_transpiled_body('{"sql": "SELECT 1 AS spend", "notes": "ok"}', SF_PIN, SqlDialect.SNOWFLAKE) == ("SELECT 1 AS spend", "ok")
    assert extract_transpiled_body("Here:\n```sql\nSELECT 1 AS spend;\n```", SF_PIN, SqlDialect.SNOWFLAKE)[0] == "SELECT 1 AS spend"
    with pytest.raises(ValueError):
        extract_transpiled_body('{"sql": "CREATE OR REPLACE VIEW OTHER.SCH.X AS SELECT 1"}', SF_PIN, SqlDialect.SNOWFLAKE)
    with pytest.raises(ValueError, match="empty response"):
        extract_transpiled_body("", SF_PIN, SqlDialect.SNOWFLAKE)


def test_ai_lifter_skips_power_query_blocked_tables_without_calling_llm() -> None:
    calls: list[str] = []

    def _never_call(_sys: str, user_prompt: str) -> str:
        calls.append(user_prompt)
        return json.dumps({"kind": "metric_const", "value": 1.0})

    model = demote_unrenderable_metrics(_pq_model(), "databricks")
    client = CallableLLMClient(provider_name="Anthropic Claude (test)", fn=_never_call)
    _, outcomes = lift_unresolved_metrics(model, client, blocked_table_ids={"indicators"})
    assert calls == []
    assert len(outcomes) == 1 and outcomes[0].lifted is False
    assert "Power Query Studio" in (outcomes[0].error or "")


_PINNED = '"TGT"."S"."ORDERS_PQ"'


@pytest.mark.parametrize(
    "sql",
    [
        # A quote inside a $$ string must not desynchronise the literal scan and hide code.
        "SELECT $$'$$ AS a, SYSTEM$CANCEL_ALL_QUERIES(1) AS b, $$'$$ AS c FROM x",
        "SELECT $$'$$ AS a FROM x; DROP TABLE y; SELECT '$$'",
        # `$$` inside an identifier (a$$) is not a string opener.
        "SELECT a$$, SYSTEM$CANCEL_ALL_QUERIES(1), b$$ FROM t",
        "SELECT $$abc FROM t",
        "SELECT 'abc FROM t",
    ],
)
def test_materialization_body_rejects_dollar_quote_and_unterminated_tricks(sql: str) -> None:
    with pytest.raises(ValueError):
        materialization_body(sql, _PINNED, SqlDialect.SNOWFLAKE)


def test_materialization_body_accepts_real_literals() -> None:
    body = "SELECT $$it's fine$$ AS note, \"Amount\", 'a''b' AS s FROM src.orders WHERE status = 'Open'"
    assert materialization_body(body, _PINNED, SqlDialect.SNOWFLAKE) == body
