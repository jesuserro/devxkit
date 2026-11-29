"""Pure dependency-DAG analysis: ready / blocked / unknown, cycles, waves.

Rules (fail closed):
- A closed dependency is satisfied; an open dependency blocks.
- A dependency with unknown state, an unknown dependency list, or membership in a
  cycle makes a task ``unknown`` unless a definite open dependency already blocks it.
- Only ``ready`` tasks have every dependency closed.
"""

from __future__ import annotations

from .models import Inventory, Task


def find_cycles(tasks: list[Task]) -> list[list[str]]:
    """Return strongly connected components that contain a cycle (iterative Tarjan)."""
    graph = {
        task.ref: [edge.ref for edge in (task.dependencies or ())]
        for task in tasks
        if task.state == "open"
    }
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    counter = 0
    result: list[list[str]] = []
    for root in sorted(graph):
        if root in index:
            continue
        work: list[tuple[str, int]] = [(root, 0)]
        while work:
            node, child = work.pop()
            if child == 0:
                index[node] = low[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            children = [c for c in graph.get(node, []) if c in graph]
            recursed = False
            for i in range(child, len(children)):
                nxt = children[i]
                if nxt not in index:
                    work.append((node, i + 1))
                    work.append((nxt, 0))
                    recursed = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if recursed:
                continue
            if low[node] == index[node]:
                component: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1 or node in graph.get(node, []):
                    result.append(sorted(component))
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
    return sorted(result)


def classify(inventory: Inventory) -> None:
    """Assign readiness and reasons in place; record cycles and problems."""
    cycles = find_cycles(inventory.tasks)
    inventory.cycles = cycles
    in_cycle = {ref for component in cycles for ref in component}
    for component in cycles:
        inventory.problems.append(
            {"code": "dependency_cycle", "detail": " -> ".join(component + component[:1])}
        )
    for task in inventory.tasks:
        task.reasons = []
        if task.state == "closed":
            task.readiness = "closed"
            continue
        if task.state != "open":
            task.readiness = "unknown"
            task.reasons.append("unknown_issue_state")
            inventory.problems.append({"code": "unknown_issue_state", "detail": task.ref})
            continue
        if task.dependencies is None:
            task.readiness = "unknown"
            task.reasons.append(f"dependencies_unavailable: {task.dependency_error or 'unknown'}")
            inventory.problems.append({"code": "dependencies_unavailable", "detail": task.ref})
            continue
        open_deps = [e.ref for e in task.dependencies if e.state == "open"]
        unknown_deps = [e.ref for e in task.dependencies if e.state == "unknown"]
        for ref in unknown_deps:
            inventory.problems.append(
                {"code": "unknown_dependency", "detail": f"{task.ref} <- {ref}"}
            )
        if open_deps:
            task.readiness = "blocked"
            task.reasons.append("open_dependencies: " + ", ".join(open_deps))
        elif unknown_deps:
            task.readiness = "unknown"
            task.reasons.append("unknown_dependency_state: " + ", ".join(unknown_deps))
        elif task.ref in in_cycle:
            task.readiness = "unknown"
            task.reasons.append("dependency_cycle")
        else:
            task.readiness = "ready"
        if task.ref in in_cycle and "dependency_cycle" not in task.reasons:
            task.reasons.append("dependency_cycle")


def plan_waves(inventory: Inventory) -> tuple[list[list[str]], list[str]]:
    """Topological waves over open tasks; wave 0 is ready now.

    Returns ``(waves, unschedulable)``. Tasks that wait on open work outside the
    fetched set, on unknown state or on a cycle are unschedulable, never guessed.
    """
    open_tasks = {t.ref: t for t in inventory.tasks if t.state == "open"}
    placed: dict[str, int] = {}
    pending = {
        ref: t
        for ref, t in open_tasks.items()
        if t.dependencies is not None and t.readiness != "unknown"
    }
    waves: list[list[str]] = []
    while True:
        current: list[str] = []
        for ref, task in sorted(pending.items()):
            if ref in placed:
                continue
            ok = True
            for edge in task.dependencies or ():
                if edge.state == "closed":
                    continue
                if edge.state == "open" and edge.ref in placed:
                    continue
                ok = False
                break
            if ok:
                current.append(ref)
        if not current:
            break
        for ref in current:
            placed[ref] = len(waves)
        waves.append(current)
    unschedulable = sorted(ref for ref in open_tasks if ref not in placed)
    return waves, unschedulable
