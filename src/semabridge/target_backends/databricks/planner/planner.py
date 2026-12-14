"""Orchestration: Stage 0 to 7, then the self-check."""

from __future__ import annotations

from typing import Any, Dict, Optional

from semabridge.target_backends.databricks.planner import (
    anchors, checks, fields, joins, locations, measures, names, requests, views,
)
from semabridge.target_backends.databricks.planner.bindings import Bindings
from semabridge.target_backends.databricks.planner.graph import ModelGraph
from semabridge.target_backends.databricks.planner.model import (
    Blocker,
    LeftOut,
    MeasurePlan,
    PlannerResult,
    PlannerSettings,
    ViewPlan,
)
from semabridge.target_backends.databricks.planner.semantics import SemanticsReader


def _custom_expressions(result: PlannerResult, decisions: Dict[str, Any], graph: ModelGraph, reader: Any,
                        bindings: Bindings, settings: PlannerSettings) -> list:
    """Record each custom expression's context fingerprint; one whose context changed
    since the user acknowledged it blocks its view until acknowledged again."""
    if not settings.expression_overrides:
        return []
    from semabridge.target_backends.databricks.planner.custom_expressions import context_fingerprint

    view_of = {m.source_name: v.name for v in result.views for m in v.measures}
    blockers = []
    for name, record in sorted(settings.expression_overrides.items()):
        d = decisions.get(name)
        if name not in graph.measures or d is None:
            result.custom_expressions.append({"measure": name, "status": "not_in_model",
                                              "detail": "this measure is no longer in the Power BI model"})
            continue
        if d.left_out is not None:
            result.custom_expressions.append({"measure": name, "status": "left_out",
                                              "detail": d.left_out.detail, "reason": d.left_out.reason})
            continue
        fp = context_fingerprint(name, graph, reader, bindings, d.semantics)
        stale = bool(record.get("fingerprint")) and record.get("fingerprint") != fp
        entry = {"measure": name, "view": view_of.get(name), "status": "stale" if stale else "current",
                 "fingerprint": fp, "set_by": record.get("set_by"), "set_at": record.get("set_at")}
        result.custom_expressions.append(entry)
        if stale:
            blockers.append(Blocker(
                "custom_expression_stale",
                f"[{name}] was written by hand, and what it was written against changed since (its DAX, the "
                "measures it uses, its tables' columns or relationships, or its view): review and acknowledge it",
                view=view_of.get(name), scope="view", details={"measure": name}))
    return blockers


def plan_metric_views(sml_model: Any, table_plan: Optional[Any] = None,
                      settings: Optional[PlannerSettings] = None) -> PlannerResult:
    """Plan the metric views for `sml_model` (Step 6 measures, after 3.4's column
    rewrite). `table_plan` is 3.4's TablePlan, or None when no connection exists."""
    settings = settings or PlannerSettings()
    graph = ModelGraph(sml_model)
    bindings = Bindings(table_plan)
    reader = SemanticsReader(graph)
    result = PlannerResult(settings=settings)
    if settings.expression_overrides:
        # the planner's own copy of the model uses the effective expressions
        from semabridge.target_backends.databricks.planner.custom_expressions import apply_overrides

        graph.custom_held, graph.custom_rewritten = apply_overrides(graph, reader, settings.expression_overrides)

    decisions = anchors.decide_all(graph, reader, bindings, settings)          # Stages 0-1
    grouped = views.group(decisions, graph, settings)                          # Stage 2

    placed: Dict[str, MeasurePlan] = {}
    alias_blockers: list = []
    order = list(graph.measures)
    measure_order = {m: i for i, m in enumerate(order)}
    name_requests, unresolved = requests.resolve(settings, graph)                  # saved names -> identities
    events: list = []
    vnames, vrenames = names.view_names(list(grouped), settings.reserved_view_names,
                                        settings.name_prefix)   # Stage 6 (views)
    result.renames += vrenames
    for source in sorted(grouped, key=lambda s: vnames[s]):
        ds = sorted(grouped[source], key=lambda d: order.index(d.measure))
        join_list, where, notes, blocked = joins.build_joins(source, ds, graph, bindings)   # Stage 3
        kept = []
        for d in ds:
            needs = set(d.semantics.tables) if d.semantics is not None else set()
            missing = sorted(t for t in needs if t not in where)
            if missing:
                why = next((blocked[t] for t in missing if t in blocked), "needs_composition")
                d.left_out = LeftOut(d.measure, why, f"needs {missing}, not joinable in {vnames[source]}")
                d.placement = None
            else:
                kept.append(d)
        if not kept:
            continue
        field_list, field_notes = fields.build_fields(source, join_list, where, graph, bindings)  # Stage 4
        view = ViewPlan(
            name=vnames[source],
            source_dataset=source,
            source_table=bindings.uc_table(source),
            version="1.1",  # display_name / synonyms need YAML 1.1 (Runtime 17.3+)
            readiness=bindings.readiness(source),
            joins=join_list,
            fields=field_list,
            notes=notes + field_notes,
        )
        view.measures = measures.build_measures(source, kept, where, graph, bindings, settings, placed)  # Stage 5
        reserved = (settings.reserved_names or {}).get(source, {})
        result.renames += names.assign_names(view, graph, reserved, [j.name.split(".")[-1] for j in join_list],
                                             measure_order, name_requests, events)         # Stage 6
        if any(j.readiness == "structure_only" for j in join_list) or view.readiness == "structure_only":
            stubs = sorted({j.dataset for j in join_list if j.readiness == "structure_only"} |
                           ({source} if view.readiness == "structure_only" else set()))
            view.notes.append(f"partly stub: {', '.join(stubs)} {'has' if len(stubs) == 1 else 'have'} no data yet; their fields are kept out of Genie")
        main_cols = bindings.physical_columns(
            source, [c.unique_name for c in graph.tables[source].columns.values()] if source in graph.tables else ())
        clashes = names.alias_column_clashes([j.alias for j in join_list if j.parent_alias == "source"], main_cols)
        if clashes:   # never expected: join_aliases() avoids them; a safety net before deploy
            alias_blockers.append(Blocker(
                "ambiguous_reference",
                f"join {', '.join(clashes)} in {view.name} has the same name as a column of "
                f"{source}: references through it would be ambiguous",
                view=view.name, scope="view", details={"joins": clashes}))
        by_name = {j.name: j for j in join_list}
        for j in join_list:       # nested joins: same rule against the table they join under
            parent = by_name.get(j.parent) if j.parent_alias != "source" else None
            if parent is None:
                continue
            parent_cols = bindings.physical_columns(
                parent.dataset, [c.unique_name for c in graph.tables[parent.dataset].columns.values()]
                if parent.dataset in graph.tables else ())
            if names.alias_column_clashes([j.alias], parent_cols):
                alias_blockers.append(Blocker(
                    "ambiguous_reference",
                    f"join {j.alias} in {view.name} has the same name as a column of {parent.dataset}, "
                    "the table it joins under: references through it would be ambiguous",
                    view=view.name, scope="view", details={"joins": [j.alias], "parent": parent.dataset}))
        result.views.append(view)

    measures.propagate(placed, anchors._order(graph, reader))
    for view in result.views:
        view.checks = checks.view_checks(view)                                             # Stage 7
    for name in order:
        d = decisions[name]
        if d.left_out is not None:
            result.left_out.append(d.left_out)
    result.name_requests, name_blockers = requests.outcomes(name_requests, unresolved, events)
    result.tables, table_blockers = locations.plan_locations(result, bindings, settings)
    custom_blockers = _custom_expressions(result, decisions, graph, reader, bindings, settings)
    result.blockers = (name_blockers + checks.naming_blockers(settings) + checks.security_blockers(settings)
                       + table_blockers + alias_blockers + custom_blockers)
    result.notes = checks.result_notes(result, settings, graph.two_way_notes, graph.skipped_relationships)
    checks.self_check(result, decisions)
    return result
