"""Unit tests for per-row and one-click Resolve-All AI Lifter (Claude default + DuckDB guardrails)."""

from __future__ import annotations

import json

from semabridge.ai_lifter import (
    AnthropicClaudeClient,
    CallableLLMClient,
    apply_ai_resolutions_to_sir,
    build_llm_client,
    lift_unresolved_metrics,
)
from semabridge.sir import (
    AggOp,
    ColumnRef,
    ExcludedByDesign,
    ExclusionCategory,
    MeasureAgg,
    SIRColumn,
    SIRDataType,
    SIRMetric,
    SIRModel,
    SIRTable,
    UnresolvedExpr,
)


def _sample_model_with_unresolved() -> SIRModel:
    tbl = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(
            SIRColumn(column_id="units", source_name="Units", data_type=SIRDataType.INTEGER),
            SIRColumn(column_id="revenue", source_name="Revenue", data_type=SIRDataType.DECIMAL),
        ),
    )
    return SIRModel(
        model_id="sales_demo",
        name="Sales Demo",
        tables=(tbl,),
        metrics=(
            SIRMetric(
                metric_id="m_units",
                source_name="Units Total",
                home_table_id="sales",
                expr=UnresolvedExpr(source_dialect="dax", raw_formula="CUSTOMSUM(Sales[Units])", reason_code="unsupported_fn", reason_detail="Unsupported fn"),
            ),
            SIRMetric(
                metric_id="m_rev",
                source_name="Revenue Total",
                home_table_id="sales",
                expr=UnresolvedExpr(source_dialect="dax", raw_formula="CUSTOMSUM(Sales[Revenue])", reason_code="unsupported_fn", reason_detail="Unsupported fn"),
            ),
            SIRMetric(
                metric_id="ui_hex",
                source_name="#Color",
                home_table_id="sales",
                expr=ExcludedByDesign(category=ExclusionCategory.UI_PRESENTATION_HELPER, reason="Hex color"),
            ),
        ),
    )


def test_per_row_and_resolve_all_ai_lifter_with_duckdb_verification() -> None:
    model = _sample_model_with_unresolved()

    def _fake_claude(_sys: str, user_prompt: str) -> str:
        req = json.loads(user_prompt)
        col = "units" if req["metric_id"] == "m_units" else "revenue"
        return json.dumps(
            {
                "kind": "measure_agg",
                "op": "sum",
                "table_id": "sales",
                "expr": {"kind": "column_ref", "table_id": "sales", "column_id": col},
            }
        )

    client = CallableLLMClient(provider_name="Anthropic Claude (test)", fn=_fake_claude)

    # 1. Single-row AI resolve touches ONLY m_units
    one_model, one_out = lift_unresolved_metrics(model, client, target_metric_ids={"m_units"})
    assert len(one_out) == 1 and one_out[0].lifted is True
    assert one_model.metric_map()["m_units"].is_deployable is True
    assert one_model.metric_map()["m_rev"].is_deployable is False
    assert isinstance(one_model.metric_map()["ui_hex"].expr, ExcludedByDesign)

    # 2. Resolve All touches all unresolved metrics and leaves ExcludedByDesign untouched
    all_model, all_out = lift_unresolved_metrics(model, client, target_metric_ids=None)
    assert len(all_out) == 2 and all(o.lifted for o in all_out)
    assert all_model.metric_map()["m_units"].is_deployable is True
    assert all_model.metric_map()["m_rev"].is_deployable is True
    assert isinstance(all_model.metric_map()["ui_hex"].expr, ExcludedByDesign)

    # 3. Persisted AI resolutions re-apply cleanly on future runs
    saved = {o.metric_id: o.lifted_expr for o in all_out if o.lifted}
    reapplied = apply_ai_resolutions_to_sir(model, saved)
    assert reapplied.metric_map()["m_units"].is_deployable is True
    assert reapplied.metric_map()["m_rev"].is_deployable is True
    assert isinstance(reapplied.metric_map()["m_units"].expr, MeasureAgg)
    assert reapplied.metric_map()["m_units"].expr.op == AggOp.SUM
    assert reapplied.metric_map()["m_units"].expr.expr == ColumnRef(table_id="sales", column_id="units")


def test_build_llm_client_defaults_to_anthropic_claude() -> None:
    client = build_llm_client({"provider_kind": "anthropic", "api_key": "sk-ant-test-key"})
    assert isinstance(client, AnthropicClaudeClient)
    assert "Anthropic Claude" in client.provider_name
