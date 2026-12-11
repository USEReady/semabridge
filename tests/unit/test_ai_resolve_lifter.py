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


def test_provider_endpoint_normalization_and_transport_error(monkeypatch, tmp_path) -> None:
    import pytest
    from semabridge.ai_lifter.providers import OpenAICompatClient, normalize_llm_endpoint_url
    from semabridge.api.deps import build_container

    # Scheme-less hostnames normalize to https:// for both Anthropic and OpenAI
    ant = build_llm_client({"provider_kind": "anthropic", "api_key": "k", "endpoint_url": "api.anthropic.com/v1/messages"})
    oai = build_llm_client({"provider_kind": "openai", "api_key": "k", "endpoint_url": "api.openai.com/v1"})
    assert ant.endpoint_url == "https://api.anthropic.com/v1/messages"
    assert oai.endpoint_url == "https://api.openai.com/v1"

    # Bare UUID / non-host endpoint is rejected at save time and normalization time
    with pytest.raises(ValueError, match="Invalid AI provider endpoint URL"):
        normalize_llm_endpoint_url("not-a-valid-host-uuid")
    settings = build_container(f"sqlite:///{tmp_path / 's.db'}").settings
    with pytest.raises(ValueError, match="Invalid AI provider endpoint URL"):
        settings.save_ai_provider(
            provider_kind="anthropic", display_name="Bad", model_name="m", endpoint_url="bad-uuid", api_key="k"
        )

    # Transport error short-circuits remaining metrics as transport_error=True ("Not attempted")
    called = []

    class _BoomClient:
        provider_name = "TestLLM"

        def complete_json(self, system_prompt: str, user_prompt: str) -> str:
            called.append(1)
            raise RuntimeError("Request URL missing protocol")

    tbl = SIRTable(table_id="t", source_name="T", is_fact=True, columns=(SIRColumn(column_id="x", source_name="X", data_type=SIRDataType.FLOAT),))
    u1 = SIRMetric(metric_id="m1", source_name="M1", home_table_id="t", expr=UnresolvedExpr(source_dialect="dax", raw_formula="X", reason_code="r", reason_detail="d"))
    u2 = SIRMetric(metric_id="m2", source_name="M2", home_table_id="t", expr=UnresolvedExpr(source_dialect="dax", raw_formula="X", reason_code="r", reason_detail="d"))
    model = SIRModel(model_id="m", name="M", tables=(tbl,), metrics=(u1, u2))
    _, outcomes = lift_unresolved_metrics(model, _BoomClient())
    assert len(called) == 1
    assert len(outcomes) == 2
    assert all(o.transport_error is True and not o.lifted for o in outcomes)
    assert "Not attempted" in outcomes[1].error


def test_lifter_normalizes_int_literal_data_type_alias() -> None:
    tbl = SIRTable(
        table_id="indicators",
        source_name="Indicators",
        is_fact=True,
        columns=(
            SIRColumn(column_id="spend", source_name="Spend", data_type=SIRDataType.DECIMAL),
            SIRColumn(column_id="year", source_name="Year", data_type=SIRDataType.INTEGER),
        ),
    )
    model = SIRModel(
        model_id="health_demo",
        name="Health Demo",
        tables=(tbl,),
        metrics=(
            SIRMetric(
                metric_id="health_change",
                source_name="Health Expenditure Government Change",
                home_table_id="indicators",
                expr=UnresolvedExpr(
                    source_dialect="dax",
                    raw_formula="CALCULATE(AVERAGE(Indicators[Spend]), Indicators[Year]=2016) - CALCULATE(AVERAGE(Indicators[Spend]), Indicators[Year]=2010)",
                    reason_code="unknown_column",
                    reason_detail="Unknown column",
                ),
            ),
        ),
    )

    def _claude_with_int_alias(_sys: str, _user: str) -> str:
        return json.dumps(
            {
                "kind": "metric_op",
                "op": "-",
                "left": {
                    "kind": "context_modifier",
                    "metric": {
                        "kind": "measure_agg",
                        "op": "avg",
                        "table_id": "indicators",
                        "expr": {"kind": "column_ref", "table_id": "indicators", "column_id": "spend"},
                    },
                    "add_filters": [
                        {
                            "kind": "scalar_op",
                            "op": "=",
                            "left": {"kind": "column_ref", "table_id": "indicators", "column_id": "year"},
                            "right": {"kind": "literal", "value": 2016, "data_type": "int"},
                        }
                    ],
                },
                "right": {
                    "kind": "context_modifier",
                    "metric": {
                        "kind": "measure_agg",
                        "op": "avg",
                        "table_id": "indicators",
                        "expr": {"kind": "column_ref", "table_id": "indicators", "column_id": "spend"},
                    },
                    "add_filters": [
                        {
                            "kind": "scalar_op",
                            "op": "=",
                            "left": {"kind": "column_ref", "table_id": "indicators", "column_id": "year"},
                            "right": {"kind": "literal", "value": 2010, "data_type": "INT"},
                        }
                    ],
                },
            }
        )

    client = CallableLLMClient(provider_name="Anthropic Claude (test)", fn=_claude_with_int_alias)
    lifted_model, outcomes = lift_unresolved_metrics(model, client)
    assert len(outcomes) == 1
    assert outcomes[0].lifted is True, outcomes[0].error
    assert lifted_model.metric_map()["health_change"].is_deployable is True
    assert outcomes[0].lifted_expr["left"]["add_filters"][0]["right"]["data_type"] == "integer"
    assert outcomes[0].lifted_expr["right"]["add_filters"][0]["right"]["data_type"] == "integer"


def test_lifter_refuses_empty_formula_placeholders_without_calling_llm() -> None:
    tbl = SIRTable(
        table_id="sales",
        source_name="Sales",
        is_fact=True,
        columns=(SIRColumn(column_id="units", source_name="Units", data_type=SIRDataType.INTEGER),),
    )
    model = SIRModel(
        model_id="empty_demo",
        name="Empty Demo",
        tables=(tbl,),
        metrics=(
            SIRMetric(
                metric_id="measure",
                source_name="Measure",
                home_table_id="sales",
                expr=UnresolvedExpr(
                    source_dialect="dax",
                    raw_formula="",
                    reason_code="empty_formula",
                    reason_detail="Measure has an empty DAX expression.",
                ),
            ),
        ),
    )
    calls: list[str] = []

    def _should_not_be_called(_sys: str, user_prompt: str) -> str:
        calls.append(user_prompt)
        return json.dumps({"kind": "metric_const", "value": 0.0})

    client = CallableLLMClient(provider_name="Anthropic Claude (test)", fn=_should_not_be_called)
    out_model, outcomes = lift_unresolved_metrics(model, client)
    assert calls == []
    assert len(outcomes) == 1
    assert outcomes[0].lifted is False
    assert "Empty DAX placeholder" in (outcomes[0].error or "")
    assert out_model.metric_map()["measure"].is_deployable is False


def test_lifter_repairs_invalid_candidate_on_second_attempt() -> None:
    model = _sample_model_with_unresolved()
    attempts: list[dict] = []

    def _flaky_claude(_sys: str, user_prompt: str) -> str:
        req = json.loads(user_prompt)
        attempts.append(req)
        if "validation_error" not in req:
            # First attempt uses a nonexistent column so DuckDB verification fails
            return json.dumps(
                {
                    "kind": "measure_agg",
                    "op": "sum",
                    "table_id": "sales",
                    "expr": {"kind": "column_ref", "table_id": "sales", "column_id": "wrong_col"},
                }
            )
        return json.dumps(
            {
                "kind": "measure_agg",
                "op": "sum",
                "table_id": "sales",
                "expr": {"kind": "column_ref", "table_id": "sales", "column_id": "units"},
            }
        )

    client = CallableLLMClient(provider_name="Anthropic Claude (test)", fn=_flaky_claude)
    lifted_model, outcomes = lift_unresolved_metrics(model, client, target_metric_ids={"m_units"})
    assert len(attempts) == 2
    assert "validation_error" in attempts[1]
    assert len(outcomes) == 1 and outcomes[0].lifted is True
    assert lifted_model.metric_map()["m_units"].is_deployable is True
