"""Build the typed ecosystem snapshot from an explicit repository inventory."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from devxkit.agent.observability import ProcFS
from devxkit.gitnexus.inventory import InventoryError, RepoEntry, RepoInventory

from . import host, repo
from .models import (
    CLAIM,
    ECOSYSTEM_GENERATOR,
    ECOSYSTEM_SCHEMA_VERSION,
    Scrubber,
    iso_now,
    source,
)

REPO_SOURCES = (
    "identity",
    "git",
    "version",
    "project",
    "delivery",
    "local_ci",
    "hosted_checks",
    "tasks",
    "ownership",
    "events",
    "toolchain",
    "knowledge",
)

Installed = Callable[[str | None], dict[str, Any]]


def _collect_repo(
    entry: RepoEntry,
    inventory: RepoInventory,
    scrub: Scrubber,
    opts: repo.Options,
    installed: Installed,
) -> dict[str, dict[str, Any]]:
    identity = repo.collect_identity(entry, scrub)
    if identity["status"] == "error":
        # Path unusable: say so once; every dependent source is skipped, not guessed.
        sources = {
            name: source("skipped", detail="repository unavailable") for name in REPO_SOURCES
        }
        sources["identity"] = identity
        return sources
    git = repo.collect_git(entry, scrub)
    head = (git.get("data") or {}).get("head")
    slug = (identity.get("data") or {}).get("github")
    return {
        "identity": identity,
        "git": git,
        "version": repo.collect_version(entry, scrub, head, installed),
        "project": repo.collect_project(entry, scrub, inventory),
        "delivery": repo.collect_delivery(entry, scrub, opts),
        "local_ci": repo.collect_local_ci(entry, scrub, head, opts),
        "hosted_checks": repo.collect_hosted_checks(scrub, slug, head, opts),
        "tasks": repo.collect_tasks(scrub, slug, opts),
        "ownership": repo.collect_ownership(entry, scrub, opts),
        "events": repo.collect_events(entry, scrub, opts),
        "toolchain": repo.collect_toolchain(entry, scrub),
        "knowledge": repo.collect_knowledge(entry, scrub),
    }


def build_snapshot(
    inventory: RepoInventory,
    *,
    names: list[str] | None = None,
    opts: repo.Options | None = None,
    quota: bool = False,
    procfs: ProcFS | None = None,
    cwd: Path | None = None,
    installed: Installed = repo.installed_version,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Collect every source once. Source failures are recorded, never raised."""
    options = opts or repo.Options()
    entries = inventory.select(names)
    scrub = Scrubber(
        include_paths=options.include_paths,
        home=str(Path.home()),
        repo_paths={str(e.path): e.name for e in entries},
    )
    repos: list[dict[str, Any]] = []
    for entry in entries:
        item: dict[str, Any] = {"name": entry.name, "sources": {}}
        if options.include_paths:
            item["path"] = str(entry.path)
        item["sources"] = _collect_repo(entry, inventory, scrub, options, installed)
        repos.append(item)

    repo_paths = {str(e.path): e.name for e in entries}
    host_sources = {
        "processes": host.collect_processes(
            scrub, repo_paths, procfs=procfs, include_paths=options.include_paths
        ),
        "quota": host.collect_quota(scrub, enabled=quota, timeout=options.timeout),
        "capabilities": host.collect_capabilities(scrub, cwd or Path.cwd()),
    }

    coverage: dict[str, dict[str, int]] = {}
    for item in repos:
        for name, env in item["sources"].items():
            bucket = coverage.setdefault(name, {})
            bucket[env["status"]] = bucket.get(env["status"], 0) + 1
    for name, env in host_sources.items():
        bucket = coverage.setdefault(f"host.{name}", {})
        bucket[env["status"]] = bucket.get(env["status"], 0) + 1
    errors = sum(b.get("error", 0) for b in coverage.values())

    return {
        "schema_version": ECOSYSTEM_SCHEMA_VERSION,
        "generator": ECOSYSTEM_GENERATOR,
        "kind": "ecosystem_snapshot",
        "generated_at": iso_now(now),
        "read_only": True,
        "claim": CLAIM,
        "options": {
            "network": options.network,
            "quota": quota,
            "include_paths": options.include_paths,
        },
        "inventory": {
            "source": str(inventory.source) if options.include_paths else None,
            "repos": len(entries),
        },
        "repos": repos,
        "host": host_sources,
        "coverage": coverage,
        "complete": errors == 0,
        "error_sources": errors,
    }


def failed_inventory_snapshot(
    error: InventoryError, scrub_home: str | None = None
) -> dict[str, Any]:
    """Payload for an unusable inventory: no repository is invented, nothing else runs."""
    scrub = Scrubber(home=scrub_home or str(Path.home()))
    return {
        "schema_version": ECOSYSTEM_SCHEMA_VERSION,
        "generator": ECOSYSTEM_GENERATOR,
        "kind": "ecosystem_snapshot",
        "generated_at": iso_now(),
        "read_only": True,
        "claim": CLAIM,
        "inventory": {"source": None, "repos": 0, "error": scrub.text(error)},
        "repos": [],
        "complete": False,
    }


def render_snapshot(payload: dict[str, Any]) -> str:
    """Compact human rendering; JSON is the contract."""
    lines = [
        "devxkit ecosystem status (read-only)",
        f"generated: {payload['generated_at']}  repos: {payload['inventory']['repos']}",
        "options: "
        + ", ".join(f"{k}={'on' if v else 'off'}" for k, v in payload["options"].items()),
        "",
    ]
    for item in payload["repos"]:
        s = item["sources"]
        git = s["git"].get("data") or {}
        ver = s["version"].get("data") or {}
        declared = (ver.get("declared") or {}).get("version") or "unknown"
        tag = (ver.get("tag") or {}).get("state", "unknown")
        inst = (ver.get("installed") or {}).get("version") or "-"
        ci = s["local_ci"]
        sync = (git.get("sync") or {}).get("state", "unknown")
        lines.append(
            f"{item['name']:<18} {((git.get('branch') or '(detached)') if git else '-')[:24]:<24} "
            f"{(git.get('head') or '?')[:10]:<10} "
            f"dirty={'?' if not git else ('yes' if git['dirty'] else 'no')} sync={sync}"
        )
        version_parts = [f"declared={declared}"]
        if ver.get("head_tags"):
            head_tags = ",".join(ver["head_tags"])
            if ver.get("declared_matches_head_tag") is False:
                head_tags += " (mismatch)"
            version_parts.append(f"head_tag={head_tags}")
        version_parts.append(f"tag={tag} installed={inst}")
        lines.append(
            "  version " + " ".join(version_parts) + "  "
            f"local_ci={ci['status']}({(ci.get('data') or {}).get('result', '-')})  "
            f"hosted={s['hosted_checks']['status']}"
        )
        bad = [f"{n}:{e['status']}" for n, e in s.items() if e["status"] in ("error", "stale")]
        if bad:
            lines.append("  attention: " + ", ".join(bad))
    proc = payload["host"]["processes"]
    lines += [
        "",
        f"host processes: {proc['status']}"
        + (
            f" ({proc['data']['count']} agent process(es); presence only)"
            if proc.get("data")
            else ""
        ),
        f"host quota: {payload['host']['quota']['status']}",
        f"complete: {'yes' if payload['complete'] else 'no'} "
        f"({payload['error_sources']} source error(s))",
        "",
    ]
    return "\n".join(lines)
