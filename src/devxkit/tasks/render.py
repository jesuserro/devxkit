"""Schema-versioned JSON payloads and concise text for the task commands."""

from __future__ import annotations

from typing import Any

from .graph import plan_waves
from .models import SCHEMA_VERSION, Inventory, Task

GENERATOR = "devxkit task"


def _task_json(task: Task) -> dict[str, Any]:
    return {
        "ref": task.ref,
        "repo": task.repo,
        "number": task.number,
        "title": task.title,
        "url": task.url,
        "state": task.state,
        "readiness": task.readiness,
        "milestone": (
            None
            if task.milestone is None
            else {
                "number": task.milestone.number,
                "title": task.milestone.title,
                "state": task.milestone.state,
            }
        ),
        "labels": list(task.labels),
        "updated_at": task.updated_at,
        "blocked_by": (
            None
            if task.dependencies is None
            else [{"ref": e.ref, "state": e.state} for e in task.dependencies]
        ),
        "reasons": task.reasons,
    }


def _envelope(kind: str, inventory: Inventory, tasks: list[Task]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "generator": GENERATOR,
        "kind": kind,
        "read_only": True,
        "authority": "github",
        "fetched_at": inventory.fetched_at,
        "complete": not inventory.problems,
        "problems": inventory.problems,
        "sources": [
            {
                "repo": s.repo,
                "repo_source": s.repo_source,
                "state_filter": s.state_filter,
                "issues_fetched": s.issues_fetched,
                "pull_requests_skipped": s.pull_requests_skipped,
                "truncated": s.truncated,
                "api_calls": s.api_calls,
                "dependency_calls": s.dependency_calls,
                "dependency_calls_skipped": s.dependency_calls_skipped,
            }
            for s in inventory.sources
        ],
        "counts": {
            name: sum(1 for t in tasks if t.readiness == name)
            for name in ("ready", "blocked", "unknown", "closed")
        },
    }


def _prs_json(inventory: Inventory) -> list[dict[str, Any]] | None:
    if inventory.pull_requests is None:
        return None
    return [
        {
            "ref": pr.ref,
            "title": pr.title,
            "url": pr.url,
            "draft": pr.draft,
            "head_sha": pr.head_sha,
            "head_ref": pr.head_ref,
            "base_ref": pr.base_ref,
            "checks": pr.checks if pr.checks is not None else {"status": "not_queried"},
        }
        for pr in inventory.pull_requests
    ]


def list_payload(inventory: Inventory, tasks: list[Task]) -> dict[str, Any]:
    payload = _envelope("task_list", inventory, tasks)
    payload["tasks"] = [_task_json(t) for t in tasks]
    payload["pull_requests"] = _prs_json(inventory)
    return payload


def plan_payload(inventory: Inventory, tasks: list[Task]) -> dict[str, Any]:
    visible = {t.ref for t in tasks}
    waves, unschedulable = plan_waves(inventory)
    payload = _envelope("task_plan", inventory, tasks)
    payload["cycles"] = inventory.cycles
    payload["waves"] = [
        {"wave": i, "tasks": [r for r in wave if r in visible]} for i, wave in enumerate(waves)
    ]
    payload["unschedulable"] = [r for r in unschedulable if r in visible]
    payload["tasks"] = [_task_json(t) for t in tasks if t.state == "open"]
    payload["pull_requests"] = _prs_json(inventory)
    return payload


def render_text(payload: dict[str, Any]) -> str:
    counts = payload["counts"]
    lines = [
        f"{payload['kind']} (schema {payload['schema_version']}, read-only, GitHub authority)",
        "repos: "
        + ", ".join(f"{s['repo']}[{s['issues_fetched']} issues]" for s in payload["sources"]),
        "ready={ready} blocked={blocked} unknown={unknown} closed={closed}  complete={c}".format(
            c=str(payload["complete"]).lower(), **counts
        ),
    ]
    by_ref = {t["ref"]: t for t in payload["tasks"]}
    if payload["kind"] == "task_plan":
        for wave in (w for w in payload["waves"] if w["tasks"]):
            lines.append(f"wave {wave['wave']}:")
            lines += [f"  {r}  {by_ref[r]['title']}" for r in wave["tasks"] if r in by_ref]
        if payload["unschedulable"]:
            lines.append("unschedulable:")
            for ref in payload["unschedulable"]:
                task = by_ref.get(ref)
                why = "; ".join(task["reasons"]) if task else ""
                lines.append(f"  {ref}  [{task['readiness'] if task else '?'}] {why}")
    else:
        for task in payload["tasks"]:
            extra = f"  <- {'; '.join(task['reasons'])}" if task["reasons"] else ""
            lines.append(f"{task['readiness']:<8} {task['ref']}  {task['title']}{extra}")
    for cycle in payload.get("cycles", []):
        lines.append("cycle: " + " -> ".join(cycle + cycle[:1]))
    for problem in payload["problems"]:
        lines.append(f"problem: {problem['code']}: {problem['detail']}")
    prs = payload.get("pull_requests")
    if prs:
        lines.append("pull requests (exact head evidence):")
        for pr in prs:
            lines.append(
                f"  {pr['ref']}  head={pr['head_sha'][:12]}  checks={pr['checks']['status']}"
            )
    return "\n".join(lines) + "\n"
