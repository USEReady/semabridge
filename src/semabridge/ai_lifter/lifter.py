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
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Set, Tuple

from pydantic import TypeAdapter, ValidationError

from semabridge.sir import MetricExpr, SIRMetric, SIRModel, UnresolvedExpr
from semabridge.verifier import verify_model_symbolically

_METRIC_ADAPTER = TypeAdapter(MetricExpr)
_LOG = logging.getLogger(__name__)

_SCHEMA_GUIDE = (
    "Return ONLY one JSON object for MetricExpr. Supported kinds:\n"
    '- {"kind":"measure_agg","op":"sum|avg|min|max|count|count_distinct|count_distinct_no_blank|count_rows","table_id":"...","expr":{"kind":"column_ref","table_id":"...","column_id":"..."}}\n'
    '- {"kind":"metric_ref","metric_id":"..."}\n'
    '- {"kind":"metric_const","value":0.0}\n'
    '- {"kind":"metric_op","op":"+|-|*|floor|ceil|abs|round|coalesce|min_of|max_of|is_null|=|!=|<|<=|>|>=","left":{...},"right":{...}}\n'
    '- {"kind":"ratio","numerator":{...},"denominator":{...},"on_zero":"null|zero|alternate"}\n'
    '- {"kind":"metric_case","branches":[{"condition":{...},"result":{...}}],"else_expr":{...}}\n'
    '- {"kind":"context_modifier","metric":{...},"add_filters":[{"kind":"scalar_op","op":"=","left":{"kind":"column_ref","table_id":"...","column_id":"..."},"right":{"kind":"literal","value":"...","data_type":"string"}}]}\n'
    '- {"kind":"time_shift","metric":{...},"window":"ytd|qtd|mtd|prior_year|rolling_months","date_column":{"kind":"column_ref","table_id":"...","column_id":"..."},"offset":-1}\n'
    "Literal data_type MUST be one of: string|integer|decimal|float|boolean|date|datetime|time|binary|variant|unknown.\n"
    "Semantics: metric_op / scalar_op use SQL NULL rules (wrap a possibly-BLANK operand in coalesce to treat it as 0). "
    "add_filters intersect with the outer filter context; to replace outer filters on a column (DAX CALCULATE "
    "boolean filter) also list that column in clear_columns.\n"
    "NEVER output SQL or markdown fences. Use ONLY table_id, column_id, and metric_id values from the provided schema."
)

_DATA_TYPE_ALIASES: Dict[str, str] = {
    "int": "integer",
    "int32": "integer",
    "int64": "integer",
    "bigint": "integer",
    "smallint": "integer",
    "tinyint": "integer",
    "long": "integer",
    "str": "string",
    "text": "string",
    "varchar": "string",
    "nvarchar": "string",
    "char": "string",
    "bool": "boolean",
    "double": "float",
    "float64": "float",
    "float32": "float",
    "real": "float",
    "number": "float",
    "numeric": "decimal",
    "timestamp": "datetime",
    "timestamptz": "datetime",
}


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
    transport_error: bool = False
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


def _normalize_candidate_json(obj: Any) -> Any:
    """Recursively coerce common LLM data_type aliases (e.g. 'int' -> 'integer') before Pydantic validation."""
    if isinstance(obj, list):
        return [_normalize_candidate_json(item) for item in obj]
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            if k == "data_type" and isinstance(v, str):
                low = v.strip().lower()
                out[k] = _DATA_TYPE_ALIASES.get(low, low)
            else:
                out[k] = _normalize_candidate_json(v)
        return out
    return obj


def _parse_and_verify_candidate(
    raw_text: str,
    metric: SIRMetric,
    working: SIRModel,
) -> Tuple[SIRModel, MetricExpr, str]:
    """Parse, normalize, validate, and DuckDB-verify one LLM MetricExpr candidate."""
    raw_json = _extract_json_object(raw_text)
    parsed = _normalize_candidate_json(json.loads(raw_json))
    candidate_expr = _METRIC_ADAPTER.validate_python(parsed)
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
    return probe_model, candidate_expr, m_ver.rendered_sql


def make_ai_resolution_entry(expr_json: Mapping[str, Any], *, approved: bool) -> Dict[str, Any]:
    """Persisted form of one AI resolution: the MetricExpr JSON plus its human-approval flag."""
    return {"expr": dict(expr_json), "approved": approved}


def read_ai_resolution_entry(entry: Mapping[str, Any]) -> Tuple[Mapping[str, Any], bool]:
    """Return (MetricExpr JSON, approved). Legacy entries are a bare MetricExpr and count as approved."""
    if "approved" in entry and "expr" in entry:
        return entry["expr"], bool(entry["approved"])
    return entry, True


def ai_resolution_flags(metric_id: str, resolutions: Mapping[str, Any]) -> Dict[str, bool]:
    """Report flags for one metric: AI-resolved at all, and still awaiting human approval."""
    entry = resolutions.get(metric_id)
    if not isinstance(entry, Mapping):
        return {"ai_resolved": False, "ai_pending_approval": False}
    _, approved = read_ai_resolution_entry(entry)
    return {"ai_resolved": True, "ai_pending_approval": not approved}


def _note_rejected_resolution(metric: SIRMetric, error: str) -> SIRMetric:
    if not isinstance(metric.expr, UnresolvedExpr):
        return metric
    detail = f"{metric.expr.reason_detail} | Stored AI resolution rejected: {error}".strip(" |")
    return metric.model_copy(update={"expr": metric.expr.model_copy(update={"reason_detail": detail})})


def apply_ai_resolutions_to_sir(
    model: SIRModel,
    resolutions: Optional[Mapping[str, Any]],
) -> SIRModel:
    """Apply persisted, human-approved AI MetricExpr overrides to a SIRModel.

    Unapproved resolutions are ignored (the metric stays a visible loss until approved). A
    stored resolution that no longer validates is logged and noted on the metric's ledger entry.
    """
    if not resolutions:
        return model
    updated: List[SIRMetric] = []
    changed = False
    for m in model.metrics:
        entry = resolutions.get(m.metric_id)
        if not entry:
            updated.append(m)
            continue
        raw_expr, approved = read_ai_resolution_entry(entry)
        if not approved:
            updated.append(m)
            continue
        try:
            expr_obj = _METRIC_ADAPTER.validate_python(raw_expr)
        except ValidationError as exc:
            _LOG.warning("Stored AI resolution for metric '%s' failed validation: %s", m.metric_id, exc)
            updated.append(_note_rejected_resolution(m, f"invalid MetricExpr JSON ({exc.error_count()} error(s))"))
            changed = True
            continue
        if isinstance(expr_obj, UnresolvedExpr):
            updated.append(m)
            continue
        updated.append(m.model_copy(update={"expr": expr_obj}))
        changed = True
    if not changed:
        return model
    return model.model_copy(update={"metrics": tuple(updated)}).with_propagated_deployability()


def lift_unresolved_metrics(
    model: SIRModel,
    llm_client: Optional[HostLLMClient],
    target_metric_ids: Optional[Set[str]] = None,
    blocked_table_ids: Optional[Set[str]] = None,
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

    blocked_tables = {t.strip().lower() for t in (blocked_table_ids or ()) if t and t.strip()}
    for idx, metric in enumerate(targets):
        if metric.expr.reason_code == "empty_formula" or not (metric.expr.raw_formula or "").strip():
            outcomes.append(
                LiftOutcome(
                    metric_id=metric.metric_id,
                    lifted=False,
                    provider=llm_client.provider_name,
                    error="Empty DAX placeholder measure — drop rather than lifting to a constant.",
                )
            )
            continue
        if (
            metric.expr.reason_code == "power_query_transform_not_migrated"
            or (metric.home_table_id and metric.home_table_id.lower() in blocked_tables)
        ):
            outcomes.append(
                LiftOutcome(
                    metric_id=metric.metric_id,
                    lifted=False,
                    provider=llm_client.provider_name,
                    error=(
                        f"Table '{metric.home_table_id}' has unmigrated Power Query M steps — "
                        "materialize it in Power Query Studio (or mark it already materialized) before lifting."
                    ),
                )
            )
            continue

        req_payload = {
            "dialect": metric.expr.source_dialect,
            "metric_id": metric.metric_id,
            "source_name": metric.source_name,
            "home_table_id": metric.home_table_id,
            "formula": metric.expr.raw_formula,
            "compiler_error": metric.expr.reason_detail or metric.expr.reason_code,
            "available_tables_and_columns": schema_summary,
            "available_deployable_metrics": known_metrics,
        }
        user_prompt = json.dumps(req_payload)
        try:
            raw_response = llm_client.complete_json(system_prompt, user_prompt)
        except Exception as exc:
            err_text = str(exc)
            outcomes.append(
                LiftOutcome(
                    metric_id=metric.metric_id,
                    lifted=False,
                    provider=llm_client.provider_name,
                    error=err_text,
                    transport_error=True,
                )
            )
            for rem in targets[idx + 1 :]:
                outcomes.append(
                    LiftOutcome(
                        metric_id=rem.metric_id,
                        lifted=False,
                        provider=llm_client.provider_name,
                        error=f"Not attempted (AI provider unreachable: {err_text})",
                        transport_error=True,
                    )
                )
            break

        try:
            try:
                probe_model, candidate_expr, rendered_sql = _parse_and_verify_candidate(
                    raw_response, metric, working
                )
            except (json.JSONDecodeError, ValidationError, ValueError) as first_exc:
                repair_prompt = json.dumps(
                    {
                        **req_payload,
                        "previous_response": _extract_json_object(raw_response),
                        "validation_error": str(first_exc),
                        "instruction": (
                            "Fix the previous MetricExpr JSON to resolve validation_error. "
                            "Return ONLY the corrected JSON object."
                        ),
                    }
                )
                repaired_response = llm_client.complete_json(system_prompt, repair_prompt)
                probe_model, candidate_expr, rendered_sql = _parse_and_verify_candidate(
                    repaired_response, metric, working
                )

            working = probe_model
            known_metrics.append(metric.metric_id)
            outcomes.append(
                LiftOutcome(
                    metric_id=metric.metric_id,
                    lifted=True,
                    provider=llm_client.provider_name,
                    rendered_sql=rendered_sql,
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
