"""Host-level sources: agent processes, quota and the capability catalog.

These describe the machine, not any repository's task ownership, and are kept
in a separate section of the snapshot. A process proves presence only; it says
nothing about busy/idle state, quota or whether a repository is claimed.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from devxkit.agent.observability import ProcFS, discover
from devxkit.herdr.layout import resolve_repo_family

from .models import Scrubber, guarded, source

MAX_PROCESSES = 50
MAX_WINDOWS = 4
QUOTA_PROVIDERS = ("codex", "claude", "opencode", "cursor")


def collect_processes(
    scrub: Scrubber,
    repo_paths: dict[str, str],
    *,
    procfs: ProcFS | None = None,
    include_paths: bool = False,
) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        fs = procfs or ProcFS()
        if not fs.available():
            return source("unknown", detail="process table is not readable on this host")
        found = discover(fs)
        agents: list[dict[str, Any]] = []
        # Same repository-family identity as the native Herdr layout; linked
        # worktrees are not separate projects, and ambiguous inventory entries
        # are never silently attributed to one of them.
        families: dict[str, list[str]] = {}
        for path, name in repo_paths.items():
            family = resolve_repo_family(path)
            if family is not None and family.source == "git-family":
                families.setdefault(family.family_key, []).append(name)
        for proc in found[:MAX_PROCESSES]:
            cwd = os.path.normpath(proc.cwd) if proc.cwd else None
            repo = next(
                (
                    name
                    for path, name in repo_paths.items()
                    if cwd and (cwd == path or cwd.startswith(path + os.sep))
                ),
                None,
            )
            if repo is None and cwd:
                family = resolve_repo_family(cwd)
                names = families.get(family.family_key, []) if family else []
                if len(names) == 1:
                    repo = names[0]
            item: dict[str, Any] = {
                "agent": scrub.text(proc.agent, 32),
                "state": scrub.opt(proc.state, 32),
                "mode": scrub.opt(proc.mode, 32),
                "inventory_repo": scrub.opt(repo, 64),
            }
            if include_paths:
                item["pid"] = proc.pid
                item["cwd"] = cwd
            agents.append(item)
        return source(
            "ok",
            {
                "scope": "current user processes only",
                "count": len(found),
                "truncated": len(found) > MAX_PROCESSES,
                "agents": agents,
                "claim": "process presence only; not busy/idle, not quota, not task ownership",
            },
        )

    return guarded(scrub, run)


def _window(raw: Any, scrub: Scrubber) -> dict[str, Any]:
    keys = ("name", "percent_remaining", "window_minutes", "resets_at", "freshness")
    if not isinstance(raw, dict):
        return {}
    return {
        k: (v if isinstance(v, int | float | bool | type(None)) else scrub.text(v, 64))
        for k, v in ((k, raw.get(k)) for k in keys)
    }


def collect_quota(
    scrub: Scrubber,
    *,
    enabled: bool,
    timeout: float,
    providers: Sequence[str] = QUOTA_PROVIDERS,
) -> dict[str, Any]:
    """Quota through the existing native probes; only when the caller opted in."""
    if not enabled:
        return source("skipped", detail="quota probes not enabled (pass --quota)")

    def run() -> dict[str, Any]:
        from devxkit.agent import usage_quota

        payload = usage_quota.build_inventory(providers=tuple(providers), timeout=timeout)
        out: list[dict[str, Any]] = []
        for entry in payload.get("providers", []):
            quota = entry.get("quota") or {}
            out.append(
                {
                    "provider": scrub.opt(entry.get("provider"), 32),
                    "status": scrub.text(quota.get("status", "unknown"), 32),
                    "reason": scrub.text(quota["reason"]) if quota.get("reason") else None,
                    "windows": [
                        _window(w, scrub) for w in (quota.get("windows") or [])[:MAX_WINDOWS]
                    ],
                }
            )
        return source(
            "ok",
            {
                "generated_at": scrub.opt(payload.get("generated_at"), 32),
                "stale_after_seconds": payload.get("stale_after_seconds"),
                "providers": out,
                "claim": "per-provider native evidence; unknown/stale/error is never availability",
            },
        )

    return guarded(scrub, run)


def collect_capabilities(scrub: Scrubber, start: Path) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        from devxkit.agent.capabilities import build_capabilities

        catalog = build_capabilities(start)
        return source(
            "ok",
            {
                "cli_ready": sorted(
                    scrub.text(c["id"], 64) for c in catalog["cli"] if c["status"] == "ready"
                ),
                "cli_missing": sorted(
                    scrub.text(c["id"], 64) for c in catalog["cli"] if c["status"] != "ready"
                ),
                "mcps_declared": sorted(scrub.text(m["id"], 64) for m in catalog["mcps"]),
                "skills": len(catalog["skills"]),
                "skills_scope": "current working directory",
                "claim": "MCPs are declared, not connected; CLI status is PATH presence only",
            },
        )

    return guarded(scrub, run)
