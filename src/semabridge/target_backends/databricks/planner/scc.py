"""Strongly connected components of the measure reference graph (Tarjan), shared by
the measure reader (constant-only check) and the stage-1 loop check: one source of
truth for reference loops.

Iterative (no recursion limit) and linear in measures + references. Components
come out in dependency order: a component is emitted only after every component
it references, so a single pass over the result goes "dependencies first"."""

from __future__ import annotations

from typing import Dict, Iterable, List, Set


def strongly_connected(nodes: Iterable[str], refs: Dict[str, List[str]]) -> List[List[str]]:
    index: Dict[str, int] = {}
    low: Dict[str, int] = {}
    on_stack: Set[str] = set()
    stack: List[str] = []
    out: List[List[str]] = []
    counter = 0
    for root in nodes:
        if root in index:
            continue
        work = [(root, iter(refs.get(root, ())))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(refs.get(child, ()))))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                component: List[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                out.append(component)
    return out


def is_loop(component: List[str], refs: Dict[str, List[str]]) -> bool:
    """A component is a reference loop when it has several measures, or one that
    references itself."""
    return len(component) > 1 or component[0] in refs.get(component[0], ())
