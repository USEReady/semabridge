"""Guarded Neuro-Symbolic AI Lifter (Unknown BI Formula -> Validated SIR JSON).

Never emits raw target warehouse SQL:
1. Prompts a pluggable Host LLM (Anthropic Claude default, OpenAI/Azure, or custom callable)
   to emit structured SIR MetricExpr JSON.
2. Validates the JSON strictly against Pydantic's discriminated MetricExpr schema
   and verifies all referenced tables/columns exist in the SIRModel.
3. Runs the 50ms embedded DuckDB symbolic star-schema verifier; if verification
   fails, keeps the original UnresolvedExpr in the DropLedger (zero silent approximation).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Set

from pydantic import TypeAdapter

from semabridge.sir import MetricExpr, SIRMetric, SIRModel, UnresolvedExpr
from semabridge.verifier import verify_model_symbolically

_METRIC_ADAPTER = TypeAdapter(MetricExpr)

_SCHEMA_GUIDE = (
    "Return ONLY one JSON object for MetricExpr. Supported kinds:\n"
    '- {"kind":"measure_agg","op":"sum|avg|min|max|count|count_distinct|count_rows","table_id":"...","expr":{"kind":"column_ref","table_id":"...","column_id":"..."}}\n'
    '- {"kind":"metric_ref","metric_id":"..."}\n'
    '- {"kind":"metric_const","value":0.0}\n'
    '- {"kind":"metric_op","op":"+|-|*|floor|ceil|abs|round|coalesce|min_of|max_of|is_null|=|!=|<|<=|>|>=","left":{...},"right":{...}}\n'
    '- {"kind":"ratio","numerator":{...},"denominator":{...},"on_zero":"null|zero|alternate"}\n'
    '- {"kind":"metric_case","branches":[{"condition":{...},"result":{...}}],"else_expr":{...}}\n'
    '- {"kind":"context_modifier","metric":{...},"add_filters":[{"kind":"scalar_op","op":"=","left":{"kind":"column_ref","table_id":"...","column_id":"..."},"right":{"kind":"literal","value":"...","data_type":"string"}}]}\n'
    '- {"kind":"time_shift","metric":{...},"window":"ytd|qtd|mtd|prior_year|rolling_months","date_column":{"kind":"column_ref","table_id":"...","column_id":"..."},"offset":-1}\n'
    "NEVER output SQL or markdown fences. Use ONLY table_id, column_id, and metric_id values from the provided schema."
)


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
    rendered_sql: str = ""
    lifted_expr: Optional[Dict[str, Any]] = None


def _extract_json_object(raw_text: str) -> str:
    txt = raw_text.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt).strip()
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end != -1 and end > start:
        return txt[start : end + 1]
    return txt


def apply_ai_resolutions_to_sir(
    model: SIRModel,
    resolutions: Optional[Mapping[str, Any]],
) -> SIRModel:
    """Apply persisted, previously DuckDB-verified AI MetricExpr JSON overrides to a SIRModel."""
    if not resolutions:
        return model
    updated: List[SIRMetric] = []
    changed = False
    for m in model.metrics:
        raw_expr = resolutions.get(m.metric_id)
        if raw_expr:
            try:
                expr_obj = _METRIC_ADAPTER.validate_python(raw_expr)
                if not isinstance(expr_obj, UnresolvedExpr):
                    updated.append(m.model_copy(update={"expr": expr_obj}))
                    changed = True
                    continue
            except Exception:
                pass
        updated.append(m)
    if not changed:
        return model
    return model.model_copy(update={"metrics": tuple(updated)}).with_propagated_deployability()


def lift_unresolved_metrics(
    model: SIRModel,
    llm_client: Optional[HostLLMClient],
    target_metric_ids: Optional[Set[str]] = None,
) -> tuple[SIRModel, List[LiftOutcome]]:
    """Attempt guarded neuro-symbolic lifting on UnresolvedExpr metrics in a SIRModel."""
    if llm_client is None:
        return model, []

    schema_summary = {t.table_id: [c.column_id for c in t.columns] for t in model.tables}
    known_metrics = [m.metric_id for m in model.metrics if m.is_deployable]
    system_prompt = (
        "You are the SemaBridge Neuro-Symbolic Semantic Lifter. "
        "Translate the BI measure formula into a valid SemaBridge MetricExpr JSON object.\n"
        + _SCHEMA_GUIDE
    )

    working = model
    outcomes: List[LiftOutcome] = []
    ordered_metrics, _ = model.topological_metrics()
    targets = [
        m for m in ordered_metrics
        if isinstance(m.expr, UnresolvedExpr)
        and (target_metric_ids is None or m.metric_id in target_metric_ids)
    ]

    for metric in targets:
        user_prompt = json.dumps(
            {
                "dialect": metric.expr.source_dialect,
                "metric_id": metric.metric_id,
                "source_name": metric.source_name,
                "home_table_id": metric.home_table_id,
                "formula": metric.expr.raw_formula,
                "compiler_error": metric.expr.reason_detail or metric.expr.reason_code,
                "available_tables_and_columns": schema_summary,
                "available_deployable_metrics": known_metrics,
            }
        )
        try:
            raw_json = _extract_json_object(llm_client.complete_json(system_prompt, user_prompt))
            candidate_expr = _METRIC_ADAPTER.validate_json(raw_json)
            if isinstance(candidate_expr, UnresolvedExpr):
                raise ValueError("LLM returned an UnresolvedExpr")

            candidate_metric = metric.model_copy(update={"expr": candidate_expr})
            probe_model = working.model_copy(
                update={
                    "metrics": tuple(
                        candidate_metric if m.metric_id == metric.metric_id else m
                        for m in working.metrics
                    )
                }
            )
            ver = verify_model_symbolically(probe_model)
            m_ver = next((r for r in ver.metric_results if r.metric_id == metric.metric_id), None)
            if m_ver is None or not m_ver.passed:
                err_msg = m_ver.error if m_ver else "DuckDB symbolic check did not validate candidate"
                raise ValueError(err_msg)

            working = probe_model
            known_metrics.append(metric.metric_id)
            outcomes.append(
                LiftOutcome(
                    metric_id=metric.metric_id,
                    lifted=True,
                    provider=llm_client.provider_name,
                    rendered_sql=m_ver.rendered_sql,
                    lifted_expr=candidate_expr.model_dump(mode="json"),
                )
            )
        except Exception as exc:
            outcomes.append(
                LiftOutcome(
                    metric_id=metric.metric_id,
                    lifted=False,
                    provider=llm_client.provider_name,
                    error=str(exc),
                )
            )

    return working.with_propagated_deployability(), outcomes
