"""Regression test for build_comparable_model forwarding target_cfg to demote_for_target."""

from __future__ import annotations

from typing import Any, Mapping

from semabridge.endpoints.data.snowflake.plugin import SnowflakeEndpointPlugin
from semabridge.engine.model_build import build_comparable_model
from semabridge.sir import (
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
from semabridge.sir.types import AggOp
from semabridge.spi import RunCredentials


class _FakeSourcePlugin:
    def __init__(self, model: SIRModel) -> None:
        self._model = model

    def extract_to_sir(self, config: Mapping[str, Any], creds: RunCredentials) -> SIRModel:
        return self._model


def _sample_model_with_pq_table() -> SIRModel:
    tbl = SIRTable(
        table_id="tbl_alpha",
        source_name="TableAlpha",
        is_fact=True,
        columns=(
            SIRColumn(column_id="id", source_name="ID", data_type=SIRDataType.INTEGER, is_key=True),
            SIRColumn(column_id="amount", source_name="AMOUNT", data_type=SIRDataType.DECIMAL),
        ),
    )
    met = SIRMetric(
        metric_id="m_total",
        source_name="Total Amount",
        home_table_id="tbl_alpha",
        expr=MeasureAgg(op=AggOp.SUM, table_id="tbl_alpha", expr=ColumnRef(table_id="tbl_alpha", column_id="amount")),
    )
    issue = SIRExtractionIssue(
        object_type="table",
        object_id="tbl_alpha",
        source_name="TableAlpha",
        disposition="unresolved",
        reason_code="power_query_transform_not_migrated",
        reason_detail="Power Query step(s) Table.SelectRows change rows or values.",
    )
    return SIRModel(
        model_id="mdl_one",
        name="Model One",
        tables=(tbl,),
        metrics=(met,),
        extraction_issues=(issue,),
    )


def test_build_comparable_model_honors_materialized_power_query_tables() -> None:
    plugin = _FakeSourcePlugin(_sample_model_with_pq_table())

    tgt = SnowflakeEndpointPlugin()
    without_opt_in, _ = build_comparable_model(
        {"target_plugin": "snowflake", "target_config": {"database": "DB_ONE", "schema": "SCH_ONE"}},
        plugin,
        {},
        RunCredentials(),
        target_plugin_obj=tgt,
    )
    m_off = without_opt_in.metric_map()["m_total"]
    assert isinstance(m_off.expr, UnresolvedExpr)
    assert m_off.expr.reason_code == "power_query_transform_not_migrated"

    with_opt_in, _ = build_comparable_model(
        {
            "target_plugin": "snowflake",
            "target_config": {
                "database": "DB_ONE",
                "schema": "SCH_ONE",
                "materialized_power_query_tables": ["tbl_alpha"],
            },
        },
        plugin,
        {},
        RunCredentials(),
        target_plugin_obj=tgt,
    )
    m_on = with_opt_in.metric_map()["m_total"]
    assert m_on.is_deployable
