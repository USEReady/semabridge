"""Guarded Neuro-Symbolic AI Lifter (Unknown BI Formula -> Validated SIR JSON).

Never emits raw target warehouse SQL:
1. Prompts a pluggable Host LLM (Snowflake CORTEX.COMPLETE, Databricks Mosaic AI,
   Azure OpenAI, or custom callable) to emit structured SIR MetricExpr JSON.
2. Validates the JSON strictly against Pydantic's discriminated MetricExpr schema
   and verifies all referenced tables/columns exist in the SIRModel.
3. Runs the 50ms embedded DuckDB symbolic star-schema verifier; if verification
   fails, keeps the original UnresolvedExpr in the DropLedger (zero silent approximation).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, List, Optional, Protocol

from pydantic import TypeAdapter

from semabridge.sir import MetricExpr, SIRMetric, SIRModel, UnresolvedExpr
from semabridge.verifier import verify_model_symbolically

_METRIC_ADAPTER = TypeAdapter(MetricExpr)


class HostLLMClient(Protocol):
    provider_name: str

    def complete_json(self, system_prompt: str, user_prompt: str) -> str: ...


@dataclass(frozen=True)
class CallableLLMClient:
    provider_name: str
    fn: Callable[[str, str], str]

    def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        return self.fn(system_prompt, user_prompt)


@dataclass(frozen=True)
class LiftOutcome:
    metric_id: str
    lifted: bool
    provider: str
    error: Optional[str] = None


def lift_unresolved_metrics(
    model: SIRModel,
    llm_client: Optional[HostLLMClient],
) -> tuple[SIRModel, List[LiftOutcome]]:
    """Attempt guarded neuro-symbolic lifting on every UnresolvedExpr in a SIRModel."""
    if llm_client is None:
        return model, []

    schema_summary = {
        t.table_id: [c.column_id for c in t.columns]
        for t in model.tables
    }
    system_prompt = (
        "You are the SemaBridge Neuro-Symbolic Semantic Lifter. "
        "Translate the user's BI formula into a valid JSON object matching SemaBridge's "
        "MetricExpr discriminated union (measure_agg, stat_agg, metric_ref, metric_op, "
        "ratio, context_modifier, grain_locked_agg, time_shift, window_metric, semi_additive). "
        "NEVER output SQL strings. Output ONLY valid JSON."
    )

    updated_metrics: List[SIRMetric] = []
    outcomes: List[LiftOutcome] = []

    for metric in model.metrics:
        if not isinstance(metric.expr, UnresolvedExpr):
            updated_metrics.append(metric)
            continue

        user_prompt = json.dumps(
            {
                "dialect": metric.expr.source_dialect,
                "metric_id": metric.metric_id,
                "home_table_id": metric.home_table_id,
                "formula": metric.expr.raw_formula,
                "available_tables_and_columns": schema_summary,
            }
        )
        try:
            raw_json = llm_client.complete_json(system_prompt, user_prompt).strip()
            if raw_json.startswith("```"):
                raw_json = raw_json.strip("`").removeprefix("json").strip()
            candidate_expr = _METRIC_ADAPTER.validate_json(raw_json)
            if isinstance(candidate_expr, UnresolvedExpr):
                raise ValueError("LLM returned an UnresolvedExpr")

            candidate_metric = metric.model_copy(update={"expr": candidate_expr})
            probe_model = model.model_copy(
                update={
                    "metrics": tuple(
                        candidate_metric if m.metric_id == metric.metric_id else m
                        for m in model.metrics
                    )
                }
            )
            ver = verify_model_symbolically(probe_model)
            m_ver = next((r for r in ver.metric_results if r.metric_id == metric.metric_id), None)
            if m_ver is None or not m_ver.passed:
                err_msg = m_ver.error if m_ver else "DuckDB symbolic check did not validate candidate"
                raise ValueError(err_msg)

            updated_metrics.append(candidate_metric)
            outcomes.append(LiftOutcome(metric_id=metric.metric_id, lifted=True, provider=llm_client.provider_name))
        except Exception as exc:
            updated_metrics.append(metric)
            outcomes.append(
                LiftOutcome(
                    metric_id=metric.metric_id,
                    lifted=False,
                    provider=llm_client.provider_name,
                    error=str(exc),
                )
            )

    return model.model_copy(update={"metrics": tuple(updated_metrics)}), outcomes

