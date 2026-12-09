"""Target-neutral metric lineage helpers shared by warehouse compilers."""

from __future__ import annotations

from typing import Set

from semabridge.sir import SIRModel, collect_lineage


def transitive_metric_tables(model: SIRModel, metric_id: str) -> Set[str]:
    """Return every table referenced by a metric, following MetricRef dependencies transitively."""
    m_map = model.metric_map()
    root = m_map.get(metric_id)
    if root is None:
        return set()
    tables: Set[str] = set()
    stack = [root.expr]
    seen: Set[str] = {metric_id}
    while stack:
        dep_metrics, _, dep_tables, _ = collect_lineage(stack.pop())
        tables.update(dep_tables)
        for dep in dep_metrics:
            if dep not in seen and dep in m_map:
                seen.add(dep)
                stack.append(m_map[dep].expr)
    return tables
