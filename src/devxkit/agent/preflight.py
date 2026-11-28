"""Read-only workspace preflight / postflight for isolated agent orientation.

These surfaces answer Git identity questions that ``doctor`` (tooling readiness)
and ``inventory`` (harness catalog) do not. They never mutate Git/GitHub, never
launch backends, and soft-degrade when ``gh`` auth or network is unavailable.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..output import render_json
from . import github
from .config import AgentConfig, AgentConfigError, load_agent_config
from .metadata import MetadataError, read_metadata
from .report import (
    PrReport,
    build_pr_report,
    build_scorecard,
    pr_report_to_dict,
)

PREFLIGHT_SCHEMA_VERSION = 1
PREFLIGHT_GENERATOR = "devxkit agent preflight"
POSTFLIGHT_SCHEMA_VERSION = 1
POSTFLIGHT_GENERATOR = "devxkit agent postflight"

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")

__all__ = [
    "PreflightError",
    "build_postflight_report",
    "build_preflight_report",
    "render_postflight",
    "render_postflight_json",
    "render_preflight",
    "render_preflight_json",
]


class PreflightError(RuntimeError):
    """Raised when workspace identity cannot be collected at all."""


@dataclass(frozen=True, slots=True)
class PreflightDeps:
    load_config: Callable[[Path], AgentConfig] = load_agent_config
    git_run: Callable[..., Any] | None = None
    find_open_pr: Callable[[Path, str], int | None] = github.find_open_pr_for_branch
    view_pr: Callable[[Path, int], dict[str, Any]] = github.view_pr_publication
    build_report: Callable[..., PrReport] = build_pr_report


def build_preflight_report(
    cwd: Path,
    *,
    local_only: bool = False,
    deps: PreflightDeps | None = None,
) -> dict[str, Any]:
    """Collect read-only Git workspace identity for the current checkout."""
    effective = deps or PreflightDeps()
    root = _resolve_git_root(cwd, effective)
    config = _load_config(root, effective)
    head = _git_stdout(root, ["rev-parse", "HEAD"], effective)
    if _SHA_RE.fullmatch(head) is None:
        raise PreflightError("unable to determine exact current HEAD")
    branch = _current_branch(root, effective)
    dirty = _dirty_state(root, effective)
    upstream = _upstream_state(root, effective)
    worktrees = _list_worktrees(root, effective)
    git_dir = Path(
        _git_stdout(root, ["rev-parse", "--path-format=absolute", "--git-dir"], effective)
    )
    common_dir = Path(
        _git_stdout(root, ["rev-parse", "--path-format=absolute", "--git-common-dir"], effective)
    )
    is_linked = git_dir.resolve() != common_dir.resolve()
    primary_path = worktrees[0]["path"] if worktrees else str(root)
    is_primary = Path(primary_path).resolve() == root.resolve()
    on_shared_base = branch is not None and branch == config.base_branch
    refuse_shared_mutation = on_shared_base
    open_pr = _open_pr_section(
        root,
        branch=branch,
        local_only=local_only,
        deps=effective,
    )
    guidance = _mutation_guidance(
        on_shared_base=on_shared_base,
        is_primary=is_primary,
        is_linked=is_linked,
        base_branch=config.base_branch,
    )
    return {
        "schema_version": PREFLIGHT_SCHEMA_VERSION,
        "generator": PREFLIGHT_GENERATOR,
        "root": str(root),
        "head": head,
        "branch": branch,
        "detached_head": branch is None,
        "base_branch": config.base_branch,
        "on_shared_base": on_shared_base,
        "dirty": dirty,
        "upstream": upstream,
        "worktree": {
            "path": str(root),
            "git_dir": str(git_dir),
            "common_dir": str(common_dir),
            "is_linked": is_linked,
            "is_primary": is_primary,
        },
        "worktrees": worktrees,
        "open_pr": open_pr,
        "mutation_policy": {
            "refuse_shared_base_mutation": refuse_shared_mutation,
            "ok_for_isolated_agent_work": not on_shared_base and branch is not None,
            "guidance": guidance,
        },
        "effects": ["READ_ONLY"],
    }


def build_postflight_report(
    cwd: Path,
    issue_number: int,
    *,
    local_only: bool = False,
    deps: PreflightDeps | None = None,
) -> dict[str, Any]:
    """Summarize exact HEAD plus existing validation/PR primitives for an issue.

    Never re-runs validation commands. Soft-degrades when slice metadata or
    GitHub identity is missing.
    """
    effective = deps or PreflightDeps()
    workspace = build_preflight_report(cwd, local_only=local_only, deps=effective)
    root = Path(workspace["root"])
    config = _load_config(root, effective)
    run_dir = root / config.runs_dir / str(issue_number)
    slice_section = _slice_section(run_dir, issue_number)
    gates = _validation_gates(run_dir)
    pr_section: dict[str, Any]
    scorecard: dict[str, Any] | None
    warnings: list[str] = []
    try:
        report = effective.build_report(root, issue_number, local_only=local_only)
        pr_section = {
            "source": "devxkit agent ops pr-report",
            "report": pr_report_to_dict(report),
        }
        scorecard = build_scorecard(report)
    except (github.GitHubCliError, MetadataError, OSError, AgentConfigError) as error:
        warnings.append(f"pr report unavailable: {error}")
        pr_section = {"source": "devxkit agent ops pr-report", "report": None}
        scorecard = None
    return {
        "schema_version": POSTFLIGHT_SCHEMA_VERSION,
        "generator": POSTFLIGHT_GENERATOR,
        "issue_number": issue_number,
        "workspace": {
            "root": workspace["root"],
            "head": workspace["head"],
            "branch": workspace["branch"],
            "dirty": workspace["dirty"],
            "upstream": workspace["upstream"],
            "on_shared_base": workspace["on_shared_base"],
            "mutation_policy": workspace["mutation_policy"],
            "open_pr": workspace["open_pr"],
            "worktree": workspace["worktree"],
        },
        "slice": slice_section,
        "validation_gates": gates,
        "pr": pr_section,
        "scorecard": scorecard,
        "warnings": warnings,
        "notes": [
            "postflight is read-only and does not re-run validation commands",
            "authoritative test gates remain: devxkit agent validate <issue>",
            "authoritative PR/CI facts remain: devxkit agent ops pr-report <issue>",
        ],
        "effects": ["READ_ONLY"],
    }


def render_preflight_json(report: Mapping[str, Any]) -> str:
    return render_json(dict(report))


def render_postflight_json(report: Mapping[str, Any]) -> str:
    return render_json(dict(report))


def render_preflight(report: Mapping[str, Any]) -> str:
    dirty = report["dirty"]
    upstream = report["upstream"]
    worktree = report["worktree"]
    policy = report["mutation_policy"]
    open_pr = report["open_pr"]
    lines = [
        "devxkit agent preflight (read-only)",
        f"Root: {report['root']}",
        f"HEAD: {report['head']}",
        f"Branch: {report['branch'] or '(detached)'}",
        f"Base branch: {report['base_branch']}",
        f"On shared base: {'yes' if report['on_shared_base'] else 'no'}",
        f"Dirty: {'yes' if dirty['dirty'] else 'no'}",
    ]
    if dirty["dirty"]:
        lines.append(f"  tracked={dirty['tracked_changes']} untracked={dirty['untracked_files']}")
    if upstream.get("name"):
        ahead = upstream.get("ahead")
        behind = upstream.get("behind")
        ahead_behind = ""
        if ahead is not None and behind is not None:
            ahead_behind = f" (ahead {ahead}, behind {behind})"
        lines.append(f"Upstream: {upstream['name']}{ahead_behind}")
    else:
        lines.append(f"Upstream: (none) [{upstream.get('detail') or 'missing'}]")
    lines.append(
        f"Worktree: {'linked' if worktree['is_linked'] else 'primary'}; path={worktree['path']}"
    )
    lines.append("Worktrees / reservations:")
    for item in report.get("worktrees") or []:
        branch = item.get("branch") or "(detached)"
        bare = " bare" if item.get("bare") else ""
        lines.append(f"  - {item['path']}  {branch}  {item['head'][:12]}{bare}")
    status = open_pr.get("status")
    if status == "found":
        draft = "draft" if open_pr.get("is_draft") else "ready"
        lines.append(
            f"Open PR: #{open_pr['number']} ({draft}, {open_pr.get('state')}) {open_pr.get('url')}"
        )
    elif status == "skipped":
        lines.append(f"Open PR: skipped ({open_pr.get('detail')})")
    elif status == "unavailable":
        lines.append(f"Open PR: unavailable ({open_pr.get('detail')})")
    else:
        lines.append("Open PR: none")
    lines.append(f"Mutation policy: {policy['guidance']}")
    lines.append(
        f"OK for isolated agent work: {'yes' if policy['ok_for_isolated_agent_work'] else 'no'}"
    )
    return "\n".join(lines) + "\n"


def render_postflight(report: Mapping[str, Any]) -> str:
    workspace = report["workspace"]
    gates = report["validation_gates"]
    slice_section = report["slice"]
    scorecard = report.get("scorecard")
    lines = [
        "devxkit agent postflight (read-only)",
        f"Issue: #{report['issue_number']}",
        f"Root: {workspace['root']}",
        f"HEAD: {workspace['head']}",
        f"Branch: {workspace['branch'] or '(detached)'}",
        (f"Dirty: {'yes' if workspace['dirty']['dirty'] else 'no'}"),
        f"Slice metadata: {'present' if slice_section.get('metadata_present') else 'missing'}",
    ]
    if slice_section.get("target_branch"):
        lines.append(f"Target branch: {slice_section['target_branch']}")
    lines.append(
        "Validation evidence: "
        + (f"present (passed={gates.get('passed')})" if gates.get("evidence_present") else "absent")
    )
    if gates.get("closure_request_present"):
        lines.append(f"Closure request: present ({gates.get('closure_state') or 'unknown'})")
    else:
        lines.append("Closure request: absent")
    if scorecard is not None:
        lines.append(
            f"Scorecard: {scorecard.get('overall')} (merge_ready={scorecard.get('merge_ready')})"
        )
        if scorecard.get("reason"):
            lines.append(f"  reason: {scorecard['reason']}")
    elif report.get("warnings"):
        for warning in report["warnings"]:
            lines.append(f"Warning: {warning}")
    open_pr = workspace.get("open_pr") or {}
    if open_pr.get("status") == "found":
        lines.append(f"Open PR: #{open_pr['number']} {open_pr.get('url')}")
    lines.append(f"Mutation policy: {workspace['mutation_policy']['guidance']}")
    for note in report.get("notes") or []:
        lines.append(f"Note: {note}")
    return "\n".join(lines) + "\n"


def _resolve_git_root(cwd: Path, deps: PreflightDeps) -> Path:
    try:
        return Path(
            _git_stdout(cwd.expanduser().resolve(), ["rev-parse", "--show-toplevel"], deps)
        ).resolve()
    except PreflightError as error:
        raise PreflightError("not inside a Git repository") from error


def _load_config(root: Path, deps: PreflightDeps) -> AgentConfig:
    try:
        return deps.load_config(root)
    except AgentConfigError:
        return AgentConfig()


def _current_branch(root: Path, deps: PreflightDeps) -> str | None:
    completed = _git(root, ["branch", "--show-current"], deps, allow_failure=True)
    branch = (completed.stdout or "").strip()
    return branch or None


def _dirty_state(root: Path, deps: PreflightDeps) -> dict[str, Any]:
    porcelain = _git_stdout(root, ["status", "--porcelain"], deps)
    tracked = 0
    untracked = 0
    for line in porcelain.splitlines():
        if not line:
            continue
        if line.startswith("??"):
            untracked += 1
        else:
            tracked += 1
    return {
        "dirty": bool(porcelain.strip()),
        "tracked_changes": tracked,
        "untracked_files": untracked,
    }


def _upstream_state(root: Path, deps: PreflightDeps) -> dict[str, Any]:
    completed = _git(
        root,
        ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
        deps,
        allow_failure=True,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "no upstream").strip()
        return {"name": None, "ahead": None, "behind": None, "detail": detail or "no upstream"}
    name = completed.stdout.strip()
    counts = _git(
        root,
        ["rev-list", "--left-right", "--count", f"{name}...HEAD"],
        deps,
        allow_failure=True,
    )
    ahead: int | None = None
    behind: int | None = None
    if counts.returncode == 0:
        parts = counts.stdout.strip().split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            # left = upstream-only (behind), right = HEAD-only (ahead)
            behind = int(parts[0])
            ahead = int(parts[1])
    return {"name": name, "ahead": ahead, "behind": behind, "detail": None}


def _list_worktrees(root: Path, deps: PreflightDeps) -> list[dict[str, Any]]:
    porcelain = _git_stdout(root, ["worktree", "list", "--porcelain"], deps)
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for raw in porcelain.splitlines():
        line = raw.rstrip("\n")
        if not line:
            if current is not None:
                entries.append(current)
                current = None
            continue
        if line.startswith("worktree "):
            if current is not None:
                entries.append(current)
            current = {
                "path": line[len("worktree ") :],
                "head": "",
                "branch": None,
                "bare": False,
                "detached": False,
            }
            continue
        if current is None:
            continue
        if line.startswith("HEAD "):
            current["head"] = line[len("HEAD ") :]
        elif line.startswith("branch "):
            ref = line[len("branch ") :]
            current["branch"] = ref.removeprefix("refs/heads/")
            current["detached"] = False
        elif line == "detached":
            current["detached"] = True
            current["branch"] = None
        elif line == "bare":
            current["bare"] = True
    if current is not None:
        entries.append(current)
    return entries


def _open_pr_section(
    root: Path,
    *,
    branch: str | None,
    local_only: bool,
    deps: PreflightDeps,
) -> dict[str, Any]:
    if local_only:
        return {"status": "skipped", "detail": "--local-only; no gh calls made"}
    if branch is None:
        return {"status": "skipped", "detail": "detached HEAD has no branch PR mapping"}
    try:
        number = deps.find_open_pr(root, branch)
    except github.GitHubCliError as error:
        return {"status": "unavailable", "detail": str(error)}
    if number is None:
        return {"status": "none", "detail": "no open PR for current branch"}
    try:
        payload = deps.view_pr(root, number)
    except github.GitHubCliError as error:
        return {
            "status": "found",
            "number": number,
            "url": None,
            "state": None,
            "is_draft": None,
            "head_ref_oid": None,
            "detail": f"PR #{number} found; details unavailable: {error}",
        }
    return {
        "status": "found",
        "number": int(payload.get("number", number)),
        "url": payload.get("url"),
        "state": payload.get("state"),
        "is_draft": payload.get("isDraft"),
        "head_ref_oid": payload.get("headRefOid"),
        "detail": None,
    }


def _mutation_guidance(
    *,
    on_shared_base: bool,
    is_primary: bool,
    is_linked: bool,
    base_branch: str,
) -> str:
    if on_shared_base and is_primary:
        return (
            f"REFUSE mutations on shared {base_branch} in the primary worktree; "
            "use an exclusive linked worktree and feature branch"
        )
    if on_shared_base:
        return (
            f"REFUSE mutations on shared {base_branch}; "
            "check out or create an isolated feature branch first"
        )
    if is_primary and not is_linked:
        return (
            "Feature branch on primary worktree: prefer an exclusive linked worktree "
            "when parallel agents share this repository"
        )
    return "Isolated feature worktree/branch identity looks suitable for agent work"


def _slice_section(run_dir: Path, issue_number: int) -> dict[str, Any]:
    metadata_path = run_dir / "metadata.toml"
    if not metadata_path.is_file():
        return {
            "metadata_present": False,
            "run_dir": str(run_dir),
            "target_branch": None,
            "base_branch": None,
            "status": None,
        }
    try:
        metadata = read_metadata(run_dir)
    except MetadataError as error:
        return {
            "metadata_present": True,
            "run_dir": str(run_dir),
            "error": str(error),
            "target_branch": None,
            "base_branch": None,
            "status": None,
        }
    if metadata.issue_number != issue_number:
        return {
            "metadata_present": True,
            "run_dir": str(run_dir),
            "error": "metadata issue_number does not match requested issue",
            "target_branch": metadata.target_branch,
            "base_branch": metadata.base_branch,
            "status": metadata.status,
        }
    return {
        "metadata_present": True,
        "run_dir": str(run_dir),
        "target_branch": metadata.target_branch,
        "base_branch": metadata.base_branch,
        "status": metadata.status,
        "title": metadata.issue_title,
    }


def _validation_gates(run_dir: Path) -> dict[str, Any]:
    evidence_path = run_dir / "validation-evidence.json"
    closure_path = run_dir / "closure" / "request.json"
    gates: dict[str, Any] = {
        "evidence_present": evidence_path.is_file(),
        "evidence_path": str(evidence_path) if evidence_path.is_file() else None,
        "passed": None,
        "commands": [],
        "closure_request_present": closure_path.is_file(),
        "closure_state": None,
    }
    if evidence_path.is_file():
        try:
            payload = json.loads(evidence_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            gates["error"] = f"unable to read validation evidence: {error}"
        else:
            gates["passed"] = bool(payload.get("passed"))
            gates["recorded_head"] = payload.get("base_head")
            gates["commands"] = [
                {
                    "command": item.get("command"),
                    "exit_code": item.get("exit_code"),
                    "passed": item.get("passed"),
                }
                for item in payload.get("commands") or []
                if isinstance(item, dict)
            ]
    if closure_path.is_file():
        try:
            closure = json.loads(closure_path.read_text(encoding="utf-8"))
            gates["closure_state"] = closure.get("state")
        except (OSError, json.JSONDecodeError):
            gates["closure_state"] = "unreadable"
    return gates


def _git_stdout(cwd: Path, args: list[str], deps: PreflightDeps) -> str:
    completed = _git(cwd, args, deps, allow_failure=False)
    return completed.stdout.strip()


def _git(
    cwd: Path,
    args: list[str],
    deps: PreflightDeps,
    *,
    allow_failure: bool,
) -> Any:
    argv = ["git", *args]
    if deps.git_run is not None:
        return deps.git_run(argv, cwd=cwd, allow_failure=allow_failure)
    try:
        return github._run(argv, cwd=cwd, allow_failure=allow_failure)
    except github.GitHubCliError as error:
        raise PreflightError(str(error)) from error
