"""Databricks metric-view measures, including native window measures (YAML spec 1.1 ``window:``).

Period-to-date follows the documented metric-view pattern
(https://docs.databricks.com/aws/en/uc-semantics/metric-views/advanced-techniques):

    fields:   date (order field), year: DATE_TRUNC('year', date)   # defined on the field, not the raw column
    measures: ytd: expr SUM(..), window: [{order: date, range: cumulative}, {order: year, range: current}]

``semiadditive: last`` (the documented default, emitted explicitly) makes a query that does not group by
the order field return the value at the last date of each group: the cumulative total through the end of
the month / quarter / year, which equals DAX TOTALYTD/TOTALQTD/TOTALMTD at that grain.

Semi-additive balances (DAX LASTNONBLANK) use the documented balance pattern from the same page:
``window: [{order: date, range: current, semiadditive: last}]``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Tuple

from semabridge.endpoints.data.core import RenameRecord
from semabridge.endpoints.data.databricks.layout import MetricViewLayout
from semabridge.sir import ColumnRef, SIRMetric, SIRModel, UnresolvedExpr
from semabridge.sql_ast import NativeWindowSpec, SIRRenderError, SqlAstRenderer, SqlDialect, native_window_spec


def _order_dimension(layout: MetricViewLayout, col: ColumnRef) -> str:
    """Return the metric-view field used as window ``order``, adding it when the column is not exposed."""
    key = (col.table_id, col.column_id)
    existing = layout.dimension_names.get(key)
    if existing is not None:
        return existing
    if col.table_id not in layout.joined_table_ids or key not in layout.column_names:
        raise SIRRenderError(
            f"Window order column '{col.table_id}.{col.column_id}' is not reachable from metric-view source "
            f"'{layout.fact_table.table_id}'."
        )
    prefix = layout.field_prefix(col.table_id)
    cname = layout.column_names[key]
    is_fact = col.table_id == layout.fact_table.table_id
    name = layout.names.claim(cname if is_fact else f"{prefix}_{cname}")
    layout.dimensions.append({"name": name, "expr": f"{prefix}.{cname}"})
    layout.dimension_names[key] = name
    return name


def _window_entries(layout: MetricViewLayout, spec: NativeWindowSpec, period_dims: Dict[Tuple[str, str], str]) -> List[Dict[str, str]]:
    order_dim = _order_dimension(layout, spec.order_column)
    if spec.semiadditive is not None:
        # Semi-additive balance: no accumulation across dates; a group spanning several dates keeps only
        # the rows at its last (first) date, summed across the other dimensions.
        return [{"order": order_dim, "range": "current", "semiadditive": spec.semiadditive}]
    entries = [{"order": order_dim, "range": "cumulative", "semiadditive": "last"}]
    if spec.period is not None:
        pkey = (order_dim, spec.period)
        if pkey not in period_dims:
            # The period level must be defined on the order *field* by name so the window stays linked to it.
            period_name = layout.names.claim(f"{order_dim}_{spec.period}")
            layout.dimensions.append({"name": period_name, "expr": f"DATE_TRUNC('{spec.period}', {order_dim})"})
            period_dims[pkey] = period_name
        entries.append({"order": period_dims[pkey], "range": "current", "semiadditive": "last"})
    return entries


def build_measure_entries(
    model: SIRModel,
    layout: MetricViewLayout,
    renderer: SqlAstRenderer,
    metrics: List[SIRMetric],
    active_names: Mapping[str, str],
) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """Render measures; returns (YAML measure entries, metric_id -> deployed measure name).

    Window helper fields are claimed before measure names so dimension names stay stable.
    """
    period_dims: Dict[Tuple[str, str], str] = {}
    windows: Dict[str, Tuple[NativeWindowSpec, List[Dict[str, str]]]] = {}
    for m in metrics:
        if isinstance(m.expr, UnresolvedExpr):
            continue
        spec = native_window_spec(model, m.expr, SqlDialect.DATABRICKS)
        if spec is not None:
            windows[m.metric_id] = (spec, _window_entries(layout, spec, period_dims))

    entries: List[Dict[str, Any]] = []
    deployed: Dict[str, str] = {}
    for m in metrics:
        orig = active_names[m.metric_id]
        name = layout.names.claim(orig, suffix_hint="metric")
        if name != orig:
            layout.renames.append(RenameRecord(m.metric_id, m.source_name, name, orig, "metric_view_name_collision"))
        deployed[m.metric_id] = name
        if isinstance(m.expr, UnresolvedExpr):
            reason = m.expr.reason_detail or getattr(m.expr, "remediation_hint", "") or m.expr.reason_code
            entries.append({"name": name, "expr": "CAST(NULL AS DOUBLE)", "comment": reason})
            continue
        window = windows.get(m.metric_id)
        msql = renderer.render_metric(window[0].inner if window else m.expr)
        entry: Dict[str, Any] = {"name": name, "expr": msql}
        if window:
            entry["window"] = window[1]
        syn_txt = f" Synonyms: {', '.join(m.presentation.synonyms)}" if m.presentation.synonyms else ""
        entry["comment"] = f"{m.presentation.description or m.presentation.label}{syn_txt}".strip()
        entries.append(entry)
    return entries, deployed
