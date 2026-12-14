"""The iterative measure reader must give EXACTLY the results of the recursive reader
it replaced (frozen copy: legacy_planner_reference.py), on any reference graph:
chains, diamonds, loops, self-references, measures built on loops, parse failures,
unrecognised shapes, constants -- in any read order. Plus: chains far beyond
Python's recursion limit now work end to end."""

from __future__ import annotations

import dataclasses
import random
import sys

import pytest

import legacy_planner_reference as legacy  # noqa: E402  (same directory)
from semabridge.target_backends.databricks.planner import PlannerSettings, plan_metric_views
from semabridge.target_backends.databricks.planner.anchors import _order
from semabridge.target_backends.databricks.planner.graph import ModelGraph
from semabridge.target_backends.databricks.planner.semantics import SemanticsReader

from test_databricks_planner import measure, store_sales  # noqa: E402

LEAVES = [
    "SUM(Sales[Amount])", "COUNTROWS(Sales)", "SUM(Store[Capacity])", "AVERAGE(Product[Price])",
    "DISTINCTCOUNT(Sales[StoreID])", "14", "-3", "2.5",
    "CALCULATE(SUM(Sales[Amount]), Store[StoreName] = \"A\")",
    "SUMX(Sales, Sales[Qty] * RELATED(Product[Price]))",
    "UNKNOWNFN(1)",            # unrecognised shape
    "SUM(Nope[x])",            # unknown column
    "((",                      # does not parse
]


def _expr(rng: random.Random, i: int, n: int, *, allow_loops: bool, depth: int = 0) -> str:
    def ref() -> str:
        j = rng.randrange(n) if allow_loops else rng.randrange(i + 1, n) if i + 1 < n else None
        return f"[M{j}]" if j is not None else rng.choice(LEAVES[:8])

    if depth > 2 or rng.random() < 0.35:
        return ref() if rng.random() < 0.55 else rng.choice(LEAVES)
    a = _expr(rng, i, n, allow_loops=allow_loops, depth=depth + 1)
    b = _expr(rng, i, n, allow_loops=allow_loops, depth=depth + 1)
    shape = rng.randrange(5)
    if shape == 0:
        return f"{a} + {b}"
    if shape == 1:
        return f"DIVIDE({a}, {b})"
    if shape == 2:
        return f"{a} * 2"
    if shape == 3:
        return f"IF({a} > 0, {b}, 0)"
    return f"CALCULATE({a}, Store[StoreName] = \"B\")"


def _model(seed: int, n: int, allow_loops: bool):
    rng = random.Random(seed)
    homes = ["Sales", "Store", "Product"]
    ms = [measure(f"M{i}", rng.choice(homes), _expr(rng, i, n, allow_loops=allow_loops), "x") for i in range(n)]
    rng.shuffle(ms)                                  # model order unrelated to the references
    return store_sales(ms)


def _same(a, b) -> bool:
    return dataclasses.asdict(a) == dataclasses.asdict(b)


@pytest.mark.parametrize("allow_loops", [False, True])
@pytest.mark.parametrize("seed", range(150))
def test_reader_matches_the_recursive_reader(seed, allow_loops):
    mdl = _model(seed, n=12, allow_loops=allow_loops)
    graph = ModelGraph(mdl)
    names = list(graph.measures)
    # the planner reads in model order first (stage 1 loop check), then in any order
    for order in (names, random.Random(seed + 1).sample(names, len(names))):
        new, old = SemanticsReader(graph), legacy.SemanticsReader(graph)
        for name in order:
            a, b = new.read(name), old.read(name)
            assert _same(a, b), (seed, name, dataclasses.asdict(a), dataclasses.asdict(b))
        assert _order(graph, new) == legacy.legacy_order(graph, old)


@pytest.mark.parametrize("seed", range(40))
def test_dense_models_match(seed):
    rng = random.Random(seed)
    n = 9
    ms = [measure(f"M{i}", "Sales", " + ".join(f"[M{j}]" for j in rng.sample(range(n), 4)) +
                  (" + SUM(Sales[Amount])" if rng.random() < 0.5 else ""), "x") for i in range(n)]
    graph = ModelGraph(store_sales(ms))
    new, old = SemanticsReader(graph), legacy.SemanticsReader(graph)
    for name in graph.measures:
        assert _same(new.read(name), old.read(name))
    assert _order(graph, new) == legacy.legacy_order(graph, old)


def test_reviewer_diamond_and_loops_by_hand():
    graph = ModelGraph(store_sales([
        measure("Target", "Store", "1000000", "x"),
        measure("B", "Store", "[Target] * 2", "x"),
        measure("C", "Store", "[B] + 1", "x"),
        measure("A", "Store", "[B] + [C]", "x"),
        measure("L1", "Sales", "[L2] + 1", "x"),
        measure("L2", "Sales", "[L1] + 1", "x"),
        measure("Self", "Sales", "[Self] + 1", "x"),
        measure("OnLoop", "Sales", "[L1] * 2", "x"),
    ]))
    r = SemanticsReader(graph)
    for name in ("Target", "B", "C", "A"):
        assert r.read(name).issue is None, name
    old = legacy.SemanticsReader(graph)
    for name in graph.measures:
        assert _same(r.read(name), old.read(name)), name


def test_chain_far_beyond_the_recursion_limit():
    n = sys.getrecursionlimit() * 3
    ms = [measure(f"M{i}", "Sales", f"[M{i + 1}] + 1", "x") for i in range(n - 1)]
    ms.append(measure(f"M{n - 1}", "Sales", "SUM(Sales[Amount])", "SUM(SALES.`AMOUNT`::DOUBLE)"))
    graph = ModelGraph(store_sales(ms))
    r = SemanticsReader(graph)
    top = r.read("M0")
    # the aggregate keeps the measure it really comes from (the deepest one), as before
    assert top.issue is None and len(top.aggregates) == 1 and top.aggregates[0].via_measure == f"M{n - 1}"
    assert len(_order(graph, r)) == n


def test_long_chain_plans_end_to_end():
    n = 2500
    ms = [measure(f"M{i}", "Sales", f"[M{i + 1}] + 1", f"(SUM(SALES.`AMOUNT`::DOUBLE)) + {n - 1 - i}")
          for i in range(n - 1)]
    ms.append(measure(f"M{n - 1}", "Sales", "SUM(Sales[Amount])", "SUM(SALES.`AMOUNT`::DOUBLE)"))
    result = plan_metric_views(store_sales(ms), settings=PlannerSettings())
    assert result.placed("M0") is not None and result.left_out_reason("M0") is None
