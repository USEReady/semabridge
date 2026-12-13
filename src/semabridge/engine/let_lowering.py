"""SIR-to-SIR pass that extracts multi-referenced LetBinding variables into hidden helper metrics."""

from __future__ import annotations

from typing import Any, Dict, List, Set, Tuple

from semabridge.sir import SIRMetric, SIRModel, SIRPresentation, UnresolvedExpr
from semabridge.sir.metrics import (
    ContextModifier,
    LetBinding,
    LetVar,
    LocalVarRef,
    MeasureAgg,
    MetricCase,
    MetricConst,
    MetricExpr,
    MetricOp,
    MetricRef,
    MetricWhenBranch,
    Ratio,
)


def _count_local_var_refs(node: Any, target_name: str) -> int:
    """Count LocalVarRef(name=target_name) occurrences, stopping at shadowing LetBindings."""
    if isinstance(node, LocalVarRef):
        return 1 if node.name == target_name else 0
    if isinstance(node, LetBinding):
        total = 0
        shadowed = False
        for b in node.bindings:
            if shadowed:
                break
            total += _count_local_var_refs(b.expr, target_name)
            if b.name == target_name:
                shadowed = True
        if not shadowed:
            total += _count_local_var_refs(node.body, target_name)
        return total
    if isinstance(node, ContextModifier):
        return _count_local_var_refs(node.metric, target_name)
    if isinstance(node, MetricOp):
        return _count_local_var_refs(node.left, target_name) + _count_local_var_refs(node.right, target_name)
    if isinstance(node, Ratio):
        return (
            _count_local_var_refs(node.numerator, target_name)
            + _count_local_var_refs(node.denominator, target_name)
            + (_count_local_var_refs(node.alternate, target_name) if node.alternate is not None else 0)
        )
    if isinstance(node, MetricCase):
        return _count_local_var_refs(node.else_expr, target_name) + sum(
            _count_local_var_refs(b.condition, target_name) + _count_local_var_refs(b.result, target_name)
            for b in node.branches
        )
    return 0


def _sub_local_vars(node: MetricExpr, repl: Dict[str, MetricExpr]) -> MetricExpr:
    if not repl:
        return node
    if isinstance(node, LocalVarRef):
        return repl.get(node.name, node)
    if isinstance(node, LetBinding):
        inner_repl = dict(repl)
        new_binds: List[LetVar] = []
        for b in node.bindings:
            new_binds.append(LetVar(name=b.name, expr=_sub_local_vars(b.expr, inner_repl)))
            inner_repl.pop(b.name, None)
        return LetBinding(bindings=tuple(new_binds), body=_sub_local_vars(node.body, inner_repl))
    if isinstance(node, ContextModifier):
        m2 = _sub_local_vars(node.metric, repl)
        return node.model_copy(update={"metric": m2}) if m2 is not node.metric else node
    if isinstance(node, MetricOp):
        l2, r2 = _sub_local_vars(node.left, repl), _sub_local_vars(node.right, repl)
        return node.model_copy(update={"left": l2, "right": r2}) if (l2 is not node.left or r2 is not node.right) else node
    if isinstance(node, Ratio):
        n2, d2 = _sub_local_vars(node.numerator, repl), _sub_local_vars(node.denominator, repl)
        a2 = _sub_local_vars(node.alternate, repl) if node.alternate is not None else None
        return node.model_copy(update={"numerator": n2, "denominator": d2, "alternate": a2})
    if isinstance(node, MetricCase):
        branches = tuple(
            MetricWhenBranch(
                condition=_sub_local_vars(b.condition, repl),
                result=_sub_local_vars(b.result, repl),
            )
            for b in node.branches
        )
        return node.model_copy(update={"branches": branches, "else_expr": _sub_local_vars(node.else_expr, repl)})
    return node


def _has_unbound_local_var(node: Any, bound: Set[str] = set()) -> bool:
    if isinstance(node, LocalVarRef):
        return node.name not in bound
    if isinstance(node, LetBinding):
        cur = set(bound)
        for b in node.bindings:
            if _has_unbound_local_var(b.expr, cur):
                return True
            cur.add(b.name)
        return _has_unbound_local_var(node.body, cur)
    if isinstance(node, ContextModifier):
        return _has_unbound_local_var(node.metric, bound)
    if isinstance(node, MetricOp):
        return _has_unbound_local_var(node.left, bound) or _has_unbound_local_var(node.right, bound)
    if isinstance(node, Ratio):
        return (
            _has_unbound_local_var(node.numerator, bound)
            or _has_unbound_local_var(node.denominator, bound)
            or (node.alternate is not None and _has_unbound_local_var(node.alternate, bound))
        )
    if isinstance(node, MetricCase):
        return _has_unbound_local_var(node.else_expr, bound) or any(
            _has_unbound_local_var(b.condition, bound) or _has_unbound_local_var(b.result, bound)
            for b in node.branches
        )
    return False


def _rewrite_let_expr(
    expr: MetricExpr,
    owner_metric: SIRMetric,
    existing_ids: Set[str],
    helper_cache: Dict[Tuple[str, str], str],
    new_helpers: List[SIRMetric],
) -> MetricExpr:
    if isinstance(expr, LetBinding):
        repl: Dict[str, MetricExpr] = {}
        kept: List[LetVar] = []
        for idx, b in enumerate(expr.bindings):
            b_expr = _rewrite_let_expr(_sub_local_vars(b.expr, repl), owner_metric, existing_ids, helper_cache, new_helpers)
            rest_refs = _count_local_var_refs(expr.body, b.name) + sum(
                _count_local_var_refs(nb.expr, b.name) for nb in expr.bindings[idx + 1 :]
            )
            if rest_refs > 1 and not isinstance(b_expr, (MetricRef, MetricConst)) and not _has_unbound_local_var(b_expr):
                home_id = b_expr.table_id if isinstance(b_expr, MeasureAgg) else owner_metric.home_table_id
                cache_key = (home_id, b_expr.model_dump_json())
                helper_id = helper_cache.get(cache_key)
                if helper_id is None:
                    base = f"_let_{owner_metric.metric_id}_{b.name}"
                    helper_id = base
                    suffix = 2
                    while helper_id in existing_ids:
                        helper_id = f"{base}_{suffix}"
                        suffix += 1
                    existing_ids.add(helper_id)
                    helper_cache[cache_key] = helper_id
                    new_helpers.append(
                        SIRMetric(
                            metric_id=helper_id,
                            source_name=helper_id,
                            home_table_id=home_id,
                            expr=b_expr,
                            presentation=SIRPresentation(
                                label=f"{owner_metric.source_name} ({b.name} helper)",
                                is_hidden=True,
                            ),
                        )
                    )
                repl[b.name] = MetricRef(metric_id=helper_id)
            else:
                kept.append(LetVar(name=b.name, expr=b_expr))
        body2 = _rewrite_let_expr(_sub_local_vars(expr.body, repl), owner_metric, existing_ids, helper_cache, new_helpers)
        return LetBinding(bindings=tuple(kept), body=body2) if kept else body2
    if isinstance(expr, MetricOp):
        l2 = _rewrite_let_expr(expr.left, owner_metric, existing_ids, helper_cache, new_helpers)
        r2 = _rewrite_let_expr(expr.right, owner_metric, existing_ids, helper_cache, new_helpers)
        return expr.model_copy(update={"left": l2, "right": r2}) if (l2 is not expr.left or r2 is not expr.right) else expr
    if isinstance(expr, Ratio):
        n2 = _rewrite_let_expr(expr.numerator, owner_metric, existing_ids, helper_cache, new_helpers)
        d2 = _rewrite_let_expr(expr.denominator, owner_metric, existing_ids, helper_cache, new_helpers)
        a2 = _rewrite_let_expr(expr.alternate, owner_metric, existing_ids, helper_cache, new_helpers) if expr.alternate is not None else None
        return expr.model_copy(update={"numerator": n2, "denominator": d2, "alternate": a2})
    if isinstance(expr, MetricCase):
        branches = tuple(
            MetricWhenBranch(
                condition=_rewrite_let_expr(b.condition, owner_metric, existing_ids, helper_cache, new_helpers),
                result=_rewrite_let_expr(b.result, owner_metric, existing_ids, helper_cache, new_helpers),
            )
            for b in expr.branches
        )
        return expr.model_copy(update={"branches": branches, "else_expr": _rewrite_let_expr(expr.else_expr, owner_metric, existing_ids, helper_cache, new_helpers)})
    if isinstance(expr, ContextModifier):
        m2 = _rewrite_let_expr(expr.metric, owner_metric, existing_ids, helper_cache, new_helpers)
        return expr.model_copy(update={"metric": m2}) if m2 is not expr.metric else expr
    return expr


def lower_let_bindings(model: SIRModel) -> SIRModel:
    """Extract multi-referenced LetBinding variables into hidden helper metrics for Snowflake."""
    existing_ids: Set[str] = {m.metric_id for m in model.metrics}
    helper_cache: Dict[Tuple[str, str], str] = {}
    new_helpers: List[SIRMetric] = []
    rewritten: List[SIRMetric] = []
    for m in model.metrics:
        if isinstance(m.expr, UnresolvedExpr):
            rewritten.append(m)
            continue
        expr2 = _rewrite_let_expr(m.expr, m, existing_ids, helper_cache, new_helpers)
        rewritten.append(m.model_copy(update={"expr": expr2}) if expr2 is not m.expr else m)
    if not new_helpers:
        return model
    return model.model_copy(update={"metrics": tuple([*new_helpers, *rewritten])})
