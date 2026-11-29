"""Per-repository collectors. Each returns one source envelope and never raises.

Every collector delegates to the module that already owns that truth (project
doctor, delivery status, local CI evidence, event ledger, toolchain, knowledge,
worktree reservation) and keeps only allowlisted, bounded fields: no raw logs,
command output, environment, configuration bodies or credentials.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from devxkit.gitnexus.inventory import RepoEntry, RepoInventory

from .models import Scrubber, guarded, source

GIT_TIMEOUT = 15.0
MAX_DIRTY_SCAN = 10_000
_SLUG = re.compile(r"github\.com[:/](?P<slug>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_FULL_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


@dataclass(frozen=True, slots=True)
class Options:
    """What the caller explicitly asked for; everything defaults to offline/read-only."""

    network: bool = False
    timeout: float = 20.0
    evidence_dir: Path | None = None
    ledger_dir: Path | None = None
    route_state_dir: Path | None = None
    include_paths: bool = False


def _git(root: Path, *args: str) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_SSH"}
    env.update({"GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"})
    done = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(root), *args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=GIT_TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    return done.returncode, done.stdout.strip()


def _slug(root: Path) -> str | None:
    code, url = _git(root, "remote", "get-url", "origin")
    match = _SLUG.search(url) if code == 0 else None
    return match.group("slug") if match else None


def _head(root: Path) -> str | None:
    code, out = _git(root, "rev-parse", "HEAD")
    return out if code == 0 and _FULL_SHA.match(out) else None


# ---------------------------------------------------------------- identity / git


def collect_identity(entry: RepoEntry, scrub: Scrubber) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        root = entry.path
        if not root.is_dir():
            return source("error", detail="repository path is not a directory")
        project_name: str | None = None
        toml_path = root / ".project.toml"
        if toml_path.is_file():
            try:
                project = tomllib.loads(toml_path.read_text(encoding="utf-8")).get("project")
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
                project = None
            if isinstance(project, dict) and isinstance(project.get("name"), str):
                project_name = project["name"][:64]
        code, _top = _git(root, "rev-parse", "--show-toplevel")
        if code != 0:
            return source("error", detail="not a Git worktree")
        return source(
            "ok",
            {
                "name": entry.name,
                "project": project_name,
                "project_toml": toml_path.is_file(),
                "github": _slug(root),
                "declared_branch": entry.branch,
                "declared_upstream": entry.upstream,
            },
        )

    return guarded(scrub, run)


def collect_git(entry: RepoEntry, scrub: Scrubber) -> dict[str, Any]:
    """Branch/HEAD/dirty and local-vs-remote-tracking sync. Never fetches."""

    def run() -> dict[str, Any]:
        root = entry.path
        head = _head(root)
        if head is None:
            return source("error", detail="HEAD is unreadable")
        _c, branch = _git(root, "symbolic-ref", "-q", "--short", "HEAD")
        code, status = _git(root, "status", "--porcelain=v1", "--untracked-files=normal")
        if code != 0:
            return source("error", detail="working tree status is unreadable")
        changed = len(status.splitlines()[:MAX_DIRTY_SCAN]) if status else 0
        ref = entry.upstream
        if ref is None:
            c, out = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
            ref = out if c == 0 and out else None
        sync: dict[str, Any] = {
            "basis": "local remote-tracking ref; no fetch was performed",
            "ref": ref,
            "state": "unknown",
            "ahead": None,
            "behind": None,
        }
        if ref is not None:
            c1, _o = _git(root, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
            if c1 == 0:
                c2, counts = _git(root, "rev-list", "--left-right", "--count", f"HEAD...{ref}")
                parts = counts.split()
                if c2 == 0 and len(parts) == 2 and all(p.isdigit() for p in parts):
                    ahead, behind = int(parts[0]), int(parts[1])
                    sync.update(ahead=ahead, behind=behind)
                    sync["state"] = (
                        "in_sync"
                        if ahead == behind == 0
                        else "ahead"
                        if behind == 0
                        else "behind"
                        if ahead == 0
                        else "diverged"
                    )
            else:
                sync["reason"] = "tracking ref not present locally"
        else:
            sync["reason"] = "no upstream declared or configured"
        return source(
            "ok",
            {
                "head": head,
                "branch": branch or None,
                "detached": not branch,
                "branch_matches_inventory": (
                    None if entry.branch is None else (branch or None) == entry.branch
                ),
                "dirty": changed > 0,
                "changed_entries": changed,
                "sync": sync,
            },
        )

    return guarded(scrub, run)


# ---------------------------------------------------------------------- version


def _declared_version(root: Path) -> tuple[str | None, str | None, str | None]:
    """Return (version, package name, file) from the first manifest that declares one."""
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project")
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            project = None
        if isinstance(project, dict) and isinstance(project.get("version"), str):
            name = project.get("name")
            return project["version"], name if isinstance(name, str) else None, "pyproject.toml"
    package = root / "package.json"
    if package.is_file():
        try:
            payload = json.loads(package.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("version"), str):
            name = payload.get("name")
            return payload["version"], name if isinstance(name, str) else None, "package.json"
    return None, None, None


def installed_version(name: str | None) -> dict[str, Any]:
    """Version of the distribution in the Python environment running this command.

    This is not a statement about any other environment or about a Nix profile.
    """
    out: dict[str, Any] = {
        "scope": "python environment running this devxkit",
        "version": None,
        "state": "unknown",
    }
    if not name:
        out["reason"] = "no declared package name"
        return out
    try:
        out["version"] = importlib.metadata.version(name)[:64]
        out["state"] = "installed"
    except importlib.metadata.PackageNotFoundError:
        out["state"] = "not_installed"
    return out


def collect_version(
    entry: RepoEntry,
    scrub: Scrubber,
    head: str | None,
    installed: Callable[[str | None], dict[str, Any]] = installed_version,
) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        root = entry.path
        version, package, manifest = _declared_version(root)
        if version is None:
            return source(
                "unknown",
                {
                    "declared": None,
                    "installed": installed(None),
                    "tag": {"state": "unknown"},
                },
                detail="no declared version (pyproject.toml or package.json)",
            )
        tag: dict[str, Any] = {"state": "absent", "name": None, "commit": None}
        for candidate in (f"v{version}", version):
            code, commit = _git(
                root, "rev-parse", "-q", "--verify", f"refs/tags/{candidate}^{{commit}}"
            )
            if code == 0 and _FULL_SHA.match(commit):
                tag = {
                    "state": "at_head" if commit == head else "elsewhere",
                    "name": candidate,
                    "commit": commit,
                    "basis": "local tag; remote tags are not queried offline",
                }
                break
        inst = installed(package)
        inst["matches_declared"] = None if inst["version"] is None else inst["version"] == version
        return source(
            "ok",
            {
                "declared": {"version": version[:64], "file": manifest, "package": package},
                "tag": tag,
                "installed": inst,
            },
        )

    return guarded(scrub, run)


# ---------------------------------------------------------- reused repo sources


def collect_project(entry: RepoEntry, scrub: Scrubber, inventory: RepoInventory) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        from devxkit.project import build_project_summary

        single = RepoInventory(source=inventory.source, repos=(entry,))
        results, _aggregate = build_project_summary(single)
        result = results[0]
        return source(
            "ok" if result.result == "PASS" else "error",
            {
                "result": result.result,
                "project_toml": result.project_toml,
                "counts": {
                    "ok": result.ok,
                    "info": result.info,
                    "warnings": result.warnings,
                    "errors": result.errors,
                },
            },
            detail=scrub.text(result.error) if result.error else None,
        )

    return guarded(scrub, run)


def collect_delivery(entry: RepoEntry, scrub: Scrubber, opts: Options) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        from devxkit.delivery.status import build_delivery_status_report

        report = build_delivery_status_report(entry.path, query_ci=opts.network)
        data: dict[str, Any] = {
            "readiness": report.readiness,
            "blockers": scrub.many(dict.fromkeys(report.blockers)),
            "unverified_count": len(report.unverified),
            "validation": {
                "command_count": report.validation.count,
                "static_status": report.validation.static_status,
                "executed": False,
            },
            "release_notes_present": report.release.notes_present,
            "release_plan": None,
        }
        if report.ci is not None:
            data["release_plan"] = {
                "queried": True,
                "status": report.ci.get("status"),
                "state": report.ci.get("state"),
                "tag": report.ci.get("tag"),
                "can_create": report.ci.get("can_create"),
                "error": scrub.text(report.ci["error"]) if report.ci.get("error") else None,
            }
        if (
            opts.network
            and report.ci is not None
            and report.ci.get("status") in ("error", "unknown")
        ):
            return source("error", data, detail="remote release state could not be established")
        return source("ok" if report.readiness != "unknown" else "unknown", data)

    return guarded(scrub, run)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def collect_local_ci(
    entry: RepoEntry, scrub: Scrubber, head: str | None, opts: Options
) -> dict[str, Any]:
    """Latest exact local CI evidence; local only, never a hosted check."""

    def run() -> dict[str, Any]:
        from devxkit.ci.runner import load_latest

        payload, problem = load_latest(entry.path, opts.evidence_dir, None)
        if payload is None:
            absent = problem is not None and problem.startswith("no local CI evidence")
            return source("unknown" if absent else "error", detail=scrub.text(problem or ""))
        steps = [
            {
                "index": s.get("index"),
                "status": s.get("status"),
                "exit_code": s.get("exit_code"),
                "duration_seconds": s.get("duration_seconds"),
            }
            for s in (payload.get("steps") or [])[:50]
            if isinstance(s, dict)
        ]
        evidence_head = payload.get("head")
        matches = (
            None
            if head is None
            else evidence_head == head and (payload.get("final_head") in (None, head))
        )
        data = {
            "scope": "local",
            "hosted_checks": "not_evaluated",
            "run_id": payload.get("run_id"),
            "state": payload.get("state"),
            "result": payload.get("result"),
            "head": evidence_head,
            "started_at": payload.get("started_at"),
            "finished_at": payload.get("finished_at"),
            "duration_seconds": payload.get("duration_seconds"),
            "matches_current_head": matches,
            "steps": steps,
        }
        if payload.get("state") != "complete":
            return source("stale", data, detail="latest run is not complete")
        if matches is False:
            return source("stale", data, detail="evidence is for a different HEAD")
        if matches is None:
            return source("unknown", data, detail="current HEAD is unreadable; cannot compare")
        return source("ok", data)

    return guarded(scrub, run)


def collect_hosted_checks(
    scrub: Scrubber, slug: str | None, head: str | None, opts: Options
) -> dict[str, Any]:
    """Hosted GitHub check-runs for the exact local HEAD; explicit network opt-in only."""
    if not opts.network:
        return source("skipped", detail="network not enabled (pass --network)")

    def run() -> dict[str, Any]:
        from devxkit.tasks import github_source as gs

        if slug is None or head is None:
            return source("unknown", detail="no GitHub origin or no readable HEAD")
        checks = gs.exact_head_checks(slug, head, gs.gh_fetcher(opts.timeout))
        status = checks.get("status")
        data = {
            "scope": "hosted",
            "head": head,
            "status": status,
            "total": checks.get("total"),
            "counts": checks.get("counts"),
        }
        if status == "unknown" and checks.get("error"):
            return source("error", data, detail=scrub.text(checks["error"]))
        return source("ok" if status != "unknown" else "unknown", data)

    return guarded(scrub, run)


def collect_tasks(scrub: Scrubber, slug: str | None, opts: Options) -> dict[str, Any]:
    if not opts.network:
        return source("skipped", detail="network not enabled (pass --network)")

    def run() -> dict[str, Any]:
        from devxkit.tasks import github_source as gs

        if slug is None:
            return source("unknown", detail="no GitHub origin")
        inv = gs.collect(
            [(slug, "ecosystem")],
            fetch=gs.gh_fetcher(opts.timeout),
            max_issues=gs.DEFAULT_MAX_ISSUES,
            max_dependency_calls=0,
        )
        src = inv.sources[0]
        return source(
            "ok" if not src.truncated else "unknown",
            {
                "open_count": src.issues_fetched,
                "truncated": src.truncated,
                "readiness": "not_evaluated",
            },
            detail="open issue count only; dependency readiness needs `devxkit task plan`",
        )

    return guarded(scrub, run)


def collect_ownership(entry: RepoEntry, scrub: Scrubber, opts: Options) -> dict[str, Any]:
    """Repo task ownership (explicit worktree reservation), apart from host processes."""

    def run() -> dict[str, Any]:
        from devxkit.agent.observability import ProcFS
        from devxkit.routing import reservation

        base = opts.route_state_dir or reservation.default_state_base()
        raw = reservation.status(entry.path, base, ProcFS())
        record = raw.get("reservation")
        problem = raw.get("problem")
        if problem:
            return source("error", detail=scrub.text("; ".join(map(str, problem))))
        if record is None:
            return source(
                "ok",
                {"reservation": None},
                detail="no reservation recorded; this does not prove that no writer exists",
            )
        owner = raw.get("owner_process") or {}
        return source(
            "ok",
            {
                "reservation": {
                    "task": record.get("task"),
                    "worker": record.get("worker"),
                    "provider": record.get("provider"),
                    "model": record.get("model"),
                    "claimed_head": record.get("claimed_head"),
                },
                "owner_process": {"verdict": owner.get("verdict"), "kind": owner.get("kind")},
                "head_drift": raw.get("head_drift"),
            },
        )

    return guarded(scrub, run)


def collect_events(entry: RepoEntry, scrub: Scrubber, opts: Options) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        from devxkit.events import runner

        payload = runner.status(entry.path, opts.ledger_dir, max_events=1)
        if not payload.get("found"):
            return source("unknown", detail="no event ledger for this worktree")
        return source(
            "ok",
            {
                "counts": payload.get("counts"),
                "sources": len(payload.get("by_source") or []),
                "error_events": len(payload.get("errors") or []),
                "claim": "historical observations, not live readiness",
            },
        )

    return guarded(scrub, run)


def collect_toolchain(entry: RepoEntry, scrub: Scrubber) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        from devxkit.tools.status import build_toolchain_status

        report = build_toolchain_status(entry.path, None)
        rows = report.rows[:50]
        counts: dict[str, int] = {}
        for row in rows:
            counts[str(row.status)] = counts.get(str(row.status), 0) + 1
        return source(
            "ok",
            {
                "tools": len(rows),
                "by_status": counts,
                "attention": [
                    {"name": r.name[:64], "status": str(r.status)}
                    for r in rows
                    if r.status in ("MISMATCH", "MISSING", "UNVERIFIABLE")
                ][:20],
            },
        )

    return guarded(scrub, run)


def collect_knowledge(entry: RepoEntry, scrub: Scrubber) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        from devxkit.context.config import discover_project_root
        from devxkit.knowledge.discovery import discover_knowledge_sources

        if discover_project_root(entry.path) != entry.path:
            return source("unknown", detail="inventory path is not its own project root")
        sources, aggregate = discover_knowledge_sources(entry.path)
        stale = [s.staleness_seconds for s in sources if s.staleness_seconds is not None]
        return source(
            "ok",
            {
                "total": aggregate["total"],
                "by_kind": aggregate["by_kind"],
                "missing": aggregate["missing"],
                "oldest_age_seconds": round(max(stale)) if stale else None,
                "newest_age_seconds": round(min(stale)) if stale else None,
            },
        )

    return guarded(scrub, run)
