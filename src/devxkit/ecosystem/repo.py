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
                project_name = scrub.text(project["name"], 64)
        code, _top = _git(root, "rev-parse", "--show-toplevel")
        if code != 0:
            return source("error", detail="not a Git worktree")
        return source(
            "ok",
            {
                "name": scrub.text(entry.name, 64),
                "project": project_name,
                "project_toml": toml_path.is_file(),
                "github": scrub.opt(_slug(root), 120),
                "declared_branch": scrub.opt(entry.branch, 100),
                "declared_upstream": scrub.opt(entry.upstream, 100),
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
            "ref": scrub.opt(ref, 100),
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
                "branch": scrub.opt(branch or None, 100),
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


MAX_VERSION_FILE = 256
MAX_HEAD_TAGS = 5
_VERSION_FILE = re.compile(r"^v?(\d+(?:\.\d+){1,3}(?:[-+.][0-9A-Za-z.+-]{1,32})?)$")
# A version-shaped tag name (what the release publisher would tag), not a
# guessed latest: v1.2.3, 1.2.3, v1.2.3-rc1.
_VERSION_TAG = re.compile(r"^v?\d+(?:\.\d+){1,3}(?:[-+][0-9A-Za-z.-]{1,32})?$")
_TAG_MATCH_GLOBS = ("v[0-9]*", "[0-9]*")


def _version_file(root: Path) -> tuple[str | None, str | None]:
    """Read a plain ``VERSION`` file: one release version line, nothing else.

    Returns ``(version, problem)``. Bounded, no symlink, single line, strict
    shape; anything else is a problem and never a guessed version. It declares
    the repository's release version only, not any installed system generation.
    """
    path = root / "VERSION"
    if path.is_symlink() or not path.is_file():
        return None, "VERSION is a symlink" if path.is_symlink() else None
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_VERSION_FILE + 1)
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None, "VERSION is unreadable"
    if len(raw) > MAX_VERSION_FILE:
        return None, "VERSION is larger than 256 bytes"
    lines = text.splitlines()
    match = _VERSION_FILE.fullmatch(lines[0].strip()) if len(lines) == 1 else None
    if match is None:
        return None, "VERSION is not a single release version line"
    return match.group(1), None


def _declared_version(root: Path) -> tuple[str | None, str | None, str | None]:
    """Return (version, package name, file) from the first manifest that declares one.

    Precedence: ``pyproject.toml`` > ``package.json`` > plain ``VERSION`` file.
    A malformed higher-precedence manifest falls through to the next one.
    """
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
    plain, _problem = _version_file(root)
    if plain is not None:
        return plain, None, "VERSION"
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


def _version_shaped(name: str) -> bool:
    return bool(_VERSION_TAG.fullmatch(name))


def observed_head_tags(root: Path, scrub: Scrubber) -> list[str]:
    """Version-shaped local tags pointing exactly at HEAD; independent of manifests.

    A consumer can declare ``0.0.1`` in ``package.json`` while HEAD is tagged
    ``v0.144.1``; this observes the tag without preferring either fact.
    """
    code, out = _git(root, "tag", "--points-at", "HEAD")
    if code != 0:
        return []
    names = [line.strip() for line in out.splitlines() if line.strip()]
    return [scrub.text(name, 64) for name in names if _version_shaped(name)][:MAX_HEAD_TAGS]


def nearest_version_tag(root: Path, scrub: Scrubber) -> dict[str, Any] | None:
    """Nearest version-shaped tag reachable from HEAD; historical once HEAD moves.

    Local history only: no fetch, no remote query, no guessed remote latest.
    """
    args = ["describe", "--tags", "--abbrev=0"]
    for glob in _TAG_MATCH_GLOBS:
        args += ["--match", glob]
    code, name = _git(root, *args)
    if code != 0 or not _version_shaped(name):
        return None
    _c, count = _git(root, "rev-list", "--count", f"refs/tags/{name}..HEAD")
    behind = int(count) if count.isdigit() else None
    return {
        "name": scrub.text(name, 64),
        "commits_behind_head": behind,
        "basis": "nearest reachable local version tag; historical once HEAD moved past it",
    }


def _declared_matches_head(declared: str | None, head_tags: list[str]) -> bool | None:
    """Compare the declared manifest version with observed HEAD tags, no guessing."""
    if not declared or not head_tags:
        return None
    bare = [name[1:] if name.startswith("v") else name for name in head_tags]
    return declared in bare


def collect_version(
    entry: RepoEntry,
    scrub: Scrubber,
    head: str | None,
    installed: Callable[[str | None], dict[str, Any]] = installed_version,
) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        root = entry.path
        version, package, manifest = _declared_version(root)
        # Independently observed local tags: kept apart from the declared
        # version and from the declared-version tag lookup below.
        head_tags = observed_head_tags(root, scrub)
        nearest = nearest_version_tag(root, scrub)
        observed: dict[str, Any] = {
            "head_tags": head_tags,
            "nearest_reachable": nearest,
        }
        if version is None:
            return source(
                "unknown",
                {
                    "declared": None,
                    "installed": installed(None),
                    "tag": {"state": "unknown"},
                    "declared_matches_head_tag": None,
                    **observed,
                },
                detail=scrub.text(
                    _version_file(root)[1]
                    or "no declared version (pyproject.toml, package.json, VERSION)"
                ),
            )
        tag: dict[str, Any] = {"state": "absent", "name": None, "commit": None}
        for candidate in (f"v{version}", version):
            code, commit = _git(
                root, "rev-parse", "-q", "--verify", f"refs/tags/{candidate}^{{commit}}"
            )
            if code == 0 and _FULL_SHA.match(commit):
                tag = {
                    "state": "at_head" if commit == head else "elsewhere",
                    "name": scrub.text(candidate, 64),
                    "commit": commit,
                    "basis": "local tag; remote tags are not queried offline",
                }
                break
        inst = installed(package)
        inst["matches_declared"] = None if inst["version"] is None else inst["version"] == version
        if inst.get("version") is not None:
            inst["version"] = scrub.text(inst["version"], 64)
        return source(
            "ok",
            {
                "declared": {
                    "version": scrub.text(version, 64),
                    "file": manifest,
                    "package": scrub.text(package, 64) if package else None,
                },
                "tag": tag,
                "installed": inst,
                "declared_matches_head_tag": _declared_matches_head(version, head_tags),
                **observed,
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
                "status": scrub.opt(report.ci.get("status"), 32),
                "state": scrub.opt(report.ci.get("state"), 32),
                "tag": scrub.opt(report.ci.get("tag"), 64),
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


def _workspace_fingerprint(root: Path) -> tuple[object, ...] | None:
    """HEAD, tree, config digest and blockers as the CI verifier sees them."""
    from devxkit.ci import runner as ci_runner

    try:
        ws = ci_runner.inspect_workspace(root)
    except (ci_runner.CiRefusal, OSError):
        return None
    return (ws.head, ws.tree, ws.config_sha256, ws.blockers)


_LOCAL_CI_STALE_CODES = (
    "evidence_head_mismatch",
    "evidence_worktree_mismatch",
    "evidence_tree_mismatch",
    "evidence_config_mismatch",
    "worktree_blocked",
)


def _historical_ci(payload: dict[str, Any] | None, scrub: Scrubber) -> dict[str, Any] | None:
    """The last recorded run, labelled historical; never a current PASS."""
    if payload is None:
        return None
    return {
        "claim": "historical; does not describe the current worktree",
        "run_id": scrub.text(payload.get("run_id"), 64),
        "state": scrub.text(payload.get("state"), 32),
        "result": scrub.text(payload.get("result"), 32),
        "head": scrub.text(payload.get("head"), 64),
        "finished_at": scrub.text(payload.get("finished_at"), 32),
    }


def collect_local_ci(
    entry: RepoEntry, scrub: Scrubber, head: str | None, opts: Options
) -> dict[str, Any]:
    """Latest local CI evidence, shown as current only after the strict verifier agrees.

    Verification is the event source's ``local_ci_outcome`` (same worktree, HEAD,
    tree, validation-config digest, clean checkout, complete committed steps);
    no second verifier lives here. Evidence that does not verify is ``stale`` or
    ``error`` and its last run is kept apart under ``historical``.
    """

    def run() -> dict[str, Any]:
        from devxkit.ci.runner import load_latest
        from devxkit.events.models import SOURCE_LOCAL_CI
        from devxkit.events.sources import local_ci_outcome

        before = _workspace_fingerprint(entry.path)
        outcome = local_ci_outcome(entry.path, opts.evidence_dir)
        after = _workspace_fingerprint(entry.path)
        if before is None or before != after:
            return source(
                "error",
                detail="worktree changed or was unreadable while evidence was verified; retry",
            )
        payload, _problem = load_latest(entry.path, opts.evidence_dir, None)
        base: dict[str, Any] = {
            "scope": "local",
            "hosted_checks": "not_evaluated",
            "verified_by": "events.sources.local_ci_outcome",
            "current": False,
            "matches_current_head": False,
        }
        problems = [p for p in outcome.problems if p.get("source") == SOURCE_LOCAL_CI]
        codes = [str(p.get("code", "")) for p in problems]
        detail = "; ".join(
            f"{p.get('code')}: {p.get('detail', '')}".strip(": ") for p in problems[:4]
        ) or (outcome.detail or "")
        if outcome.outcome == "error" and not outcome.observed:
            return source("error", detail=scrub.text(detail))
        if not outcome.observed:
            return source("unknown", detail=scrub.text(detail or "no local CI evidence"))
        if any(c in ("malformed_evidence", "head_conflict") for c in codes):
            return source(
                "error",
                {**base, "historical": _historical_ci(payload, scrub)},
                detail=scrub.text(detail),
            )
        if outcome.events:
            event = outcome.events[0]
            run_id = event.evidence.get("run_id")
            if (
                payload is None
                or payload.get("run_id") != run_id
                or payload.get("finished_at") != event.evidence.get("finished_at")
            ):
                return source("error", detail="evidence changed while it was being verified; retry")
            steps = [
                {
                    "index": s.get("index"),
                    "status": scrub.text(s.get("status"), 16),
                    "exit_code": s.get("exit_code"),
                    "duration_seconds": s.get("duration_seconds"),
                }
                for s in (payload.get("steps") or [])[:50]
                if isinstance(s, dict)
            ]
            data = {
                **base,
                "current": True,
                "matches_current_head": True,
                "run_id": scrub.text(run_id, 64),
                "state": "complete",
                "result": scrub.text(event.state, 16),
                "head": event.evidence.get("head"),
                "started_at": scrub.text(payload.get("started_at"), 32),
                "finished_at": scrub.text(payload.get("finished_at"), 32),
                "duration_seconds": payload.get("duration_seconds"),
                "steps": steps,
            }
            return source("ok", data)
        # Observed but not current: incomplete run or evidence for another state.
        if head is None:
            return source("unknown", detail="current HEAD is unreadable; cannot compare")
        reason = detail or "latest run is not complete"
        if codes and not any(c in _LOCAL_CI_STALE_CODES for c in codes):
            return source(
                "error",
                {**base, "historical": _historical_ci(payload, scrub)},
                detail=scrub.text(reason),
            )
        return source(
            "stale",
            {**base, "historical": _historical_ci(payload, scrub)},
            detail=scrub.text(reason),
        )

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


MAX_PLAN_WAVES = 5
MAX_WAVE_REFS = 10
MAX_TASK_TITLE = 80
MAX_DEPENDENCY_CALLS = 50
MAX_PLAN_ISSUES = 200


def _task_ref(scrub: Scrubber, ref: str, titles: dict[str, str]) -> dict[str, str]:
    return {"ref": scrub.text(ref, 120), "title": scrub.text(titles.get(ref, ""), MAX_TASK_TITLE)}


def collect_tasks(scrub: Scrubber, slug: str | None, opts: Options) -> dict[str, Any]:
    """Open-issue readiness from the native task graph (GitHub stays the authority)."""
    if not opts.network:
        return source("skipped", detail="network not enabled (pass --network)")

    def run() -> dict[str, Any]:
        from devxkit.tasks import github_source as gs
        from devxkit.tasks.graph import classify, plan_waves

        if slug is None:
            return source("unknown", detail="no GitHub origin")
        inv = gs.collect(
            [(slug, "ecosystem")],
            fetch=gs.gh_fetcher(opts.timeout),
            max_issues=MAX_PLAN_ISSUES,
            max_dependency_calls=MAX_DEPENDENCY_CALLS,
        )
        classify(inv)
        waves, unschedulable = plan_waves(inv)
        src = inv.sources[0]
        titles = {t.ref: t.title for t in inv.tasks}
        counts = {
            name: sum(1 for t in inv.tasks if t.readiness == name)
            for name in ("ready", "blocked", "unknown", "closed")
        }
        problem_codes: dict[str, int] = {}
        for problem in inv.problems:
            code = scrub.text(problem.get("code"), 40)
            problem_codes[code] = problem_codes.get(code, 0) + 1
        complete = not inv.problems and not src.truncated and src.dependency_calls_skipped == 0
        unverified_ready = 0
        if not complete:
            # An incomplete graph never certifies anything as ready.
            unverified_ready, counts["ready"] = counts["ready"], 0
        shown = waves[:MAX_PLAN_WAVES] if complete else []
        data: dict[str, Any] = {
            "authority": "github",
            "open_count": src.issues_fetched,
            "truncated": src.truncated,
            "dependency_calls": src.dependency_calls,
            "dependency_calls_skipped": src.dependency_calls_skipped,
            "graph_complete": complete,
            "readiness": "evaluated" if complete else "incomplete",
            "counts": counts,
            "unverified_ready": unverified_ready,
            "problems": problem_codes,
            "waves": [
                {
                    "wave": i,
                    "tasks": [_task_ref(scrub, r, titles) for r in wave[:MAX_WAVE_REFS]],
                    "truncated": len(wave) > MAX_WAVE_REFS,
                }
                for i, wave in enumerate(shown)
            ],
            "waves_total": len(waves) if complete else None,
            "waves_truncated": complete and len(waves) > MAX_PLAN_WAVES,
            "unschedulable": [_task_ref(scrub, r, titles) for r in unschedulable[:MAX_WAVE_REFS]],
            "unschedulable_total": len(unschedulable),
            "cycles": len(inv.cycles),
        }
        if not complete:
            return source(
                "unknown",
                data,
                detail="dependency graph is incomplete; no task is reported ready",
            )
        return source("ok", data)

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
                    "task": scrub.opt(record.get("task"), 64),
                    "worker": scrub.opt(record.get("worker"), 64),
                    "provider": scrub.opt(record.get("provider"), 64),
                    "model": scrub.opt(record.get("model"), 64),
                    "claimed_head": scrub.opt(record.get("claimed_head"), 64),
                },
                "owner_process": {
                    "verdict": scrub.opt(owner.get("verdict"), 32),
                    "kind": scrub.opt(owner.get("kind"), 32),
                },
                "head_drift": raw.get("head_drift")
                if isinstance(raw.get("head_drift"), bool | type(None))
                else scrub.text(raw.get("head_drift"), 64),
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
                "versions": [
                    {
                        "name": scrub.text(r.name, 64),
                        "owner": scrub.text(r.owner, 16),
                        "declared": scrub.opt(r.declared, 64),
                        "locked": scrub.opt(r.locked, 64),
                        "effective": scrub.opt(r.effective, 64),
                        "status": scrub.text(r.status, 24),
                    }
                    for r in rows
                ],
                "versions_source": "tools status rows; no tool was invoked by this snapshot",
                "attention": [
                    {"name": scrub.text(r.name, 64), "status": scrub.text(r.status, 24)}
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
