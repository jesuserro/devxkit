"""Build factual PR status reports for prepared agent slices."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ..output import render_json
from . import github
from .config import load_agent_config
from .metadata import read_metadata
from .ops import PrCreateError, build_pr_create_plan
from .pr_body import PrBodyStatus, analyze_pr_body
from .usage import BackendUsageSummary, backend_usage_report_json, find_latest_backend_usage


@dataclass(frozen=True)
class PrCheckSummary:
    name: str
    state: str
    url: str | None


@dataclass(frozen=True)
class GitHubPrSummary:
    number: int
    url: str
    state: str
    merge_state_status: str
    is_draft: bool
    checks: tuple[PrCheckSummary, ...]
    merged: bool = False


ScorecardOverall = Literal[
    "ready",
    "waiting_for_checks",
    "not_ready",
    "already_merged",
    "closed",
    "missing_pr",
    "unknown_remote_state",
    "local_only",
]


@dataclass(frozen=True)
class MergeReadyVerdict:
    ready: bool
    reason: str | None = None


PrResolutionSource = Literal[
    "explicit_pr",
    "explicit_branch",
    "slice_metadata_branch",
    "current_branch_fallback",
    "missing",
]


@dataclass(frozen=True)
class PrResolution:
    pr_number: int | None
    branch: str | None
    source: PrResolutionSource


@dataclass(frozen=True)
class PrReport:
    issue_number: int
    title: str
    issue_url: str
    base_branch: str
    target_branch: str
    current_branch: str
    root: Path
    runs_dir: str
    run_dir: Path
    has_local_changes: bool
    body_file: Path
    body_status: PrBodyStatus | None
    can_create_pr: bool
    github_pr: GitHubPrSummary | None
    github_skipped: bool
    local_errors: tuple[str, ...]
    merge_ready: MergeReadyVerdict
    pr_resolution: PrResolution
    backend_usage: BackendUsageSummary | None = None


_CHECK_PASS_STATES = frozenset({"success", "neutral", "passed"})
_CHECK_FAIL_STATES = frozenset(
    {"failure", "failed", "error", "cancelled", "timed_out", "action_required"}
)
_CHECK_PENDING_STATES = frozenset(
    {"pending", "queued", "in_progress", "waiting", "expected", "stale"}
)


def build_pr_report(
    cwd: Path,
    issue_number: int,
    *,
    local_only: bool = False,
    pr_number: int | None = None,
    branch: str | None = None,
) -> PrReport:
    """Collect local and optional GitHub PR facts without mutating GitHub."""
    root = github.git_root(cwd)
    config = load_agent_config(root)
    run_dir = root / config.runs_dir / str(issue_number)
    metadata = read_metadata(run_dir)
    if metadata.issue_number != issue_number:
        raise PrCreateError("metadata issue_number does not match requested issue")

    local_errors: list[str] = []
    body_file = run_dir / "pr-body.md"
    current_branch = github.current_branch(root)
    has_changes = github.has_changes_against(root, metadata.base_branch)

    try:
        plan = build_pr_create_plan(root, issue_number)
        body_status = plan.body_status
        can_create_pr = plan.can_create_pr
    except PrCreateError as error:
        local_errors.append(str(error))
        if body_file.is_file():
            body_status = analyze_pr_body(
                body_file.read_text(encoding="utf-8"), issue_number, root=root
            )
            can_create_pr = (
                body_status.ready and has_changes and current_branch != metadata.base_branch
            )
        else:
            body_status = None
            can_create_pr = False
            local_errors.append(f"PR body not found: {body_file}")

    pr_resolution = resolve_pr_for_report(
        root,
        issue_number=issue_number,
        target_branch=metadata.target_branch,
        current_branch=current_branch,
        explicit_pr=pr_number,
        explicit_branch=branch.strip() if branch else None,
        query_github=not local_only,
    )

    github_pr: GitHubPrSummary | None = None
    github_skipped = local_only
    if not local_only and pr_resolution.pr_number is not None:
        github_pr = load_github_pr_summary(root, pr_resolution.pr_number)

    return PrReport(
        issue_number=issue_number,
        title=metadata.issue_title,
        issue_url=metadata.issue_url,
        base_branch=metadata.base_branch,
        target_branch=metadata.target_branch,
        current_branch=current_branch,
        root=root,
        runs_dir=config.runs_dir,
        run_dir=run_dir,
        has_local_changes=has_changes,
        body_file=body_file,
        body_status=body_status,
        can_create_pr=can_create_pr,
        github_pr=github_pr,
        github_skipped=github_skipped,
        local_errors=tuple(local_errors),
        merge_ready=_merge_ready_verdict_for_report(
            github_skipped=github_skipped,
            github_pr=github_pr,
            body_status=body_status,
            has_local_changes=has_changes,
            local_errors=tuple(local_errors),
            pr_resolution=pr_resolution,
        ),
        pr_resolution=pr_resolution,
        backend_usage=find_latest_backend_usage(run_dir),
    )


def resolve_pr_for_report(
    root: Path,
    *,
    issue_number: int,
    target_branch: str,
    current_branch: str,
    explicit_pr: int | None = None,
    explicit_branch: str | None = None,
    query_github: bool = True,
) -> PrResolution:
    """Resolve which PR to inspect for pr-report, preferring slice metadata over cwd branch."""
    _ = issue_number
    if explicit_pr is not None:
        return PrResolution(
            pr_number=explicit_pr,
            branch=explicit_branch or target_branch,
            source="explicit_pr",
        )

    if not query_github:
        if explicit_branch:
            return PrResolution(None, explicit_branch, "explicit_branch")
        if target_branch:
            return PrResolution(None, target_branch, "slice_metadata_branch")
        if current_branch:
            return PrResolution(None, current_branch, "current_branch_fallback")
        return PrResolution(None, None, "missing")

    candidates: list[tuple[str, PrResolutionSource]] = []
    if explicit_branch:
        candidates.append((explicit_branch, "explicit_branch"))
    if target_branch:
        candidates.append((target_branch, "slice_metadata_branch"))
    if current_branch and all(branch_name != current_branch for branch_name, _ in candidates):
        candidates.append((current_branch, "current_branch_fallback"))

    for branch_name, source in candidates:
        resolved = github.find_pr_for_branch(root, branch_name)
        if resolved is not None:
            return PrResolution(pr_number=resolved, branch=branch_name, source=source)

    fallback_branch = explicit_branch or target_branch or current_branch or None
    return PrResolution(pr_number=None, branch=fallback_branch, source="missing")


def load_github_pr_summary(root: Path, pr_number: int) -> GitHubPrSummary:
    """Load PR summary by number, surfacing a clear error when GitHub lookup fails."""
    from .github import GitHubCliError

    try:
        payload = github.view_pr_summary(root, pr_number)
    except GitHubCliError as error:
        raise PrCreateError(f"PR #{pr_number} not found or inaccessible: {error}") from error
    return _github_pr_summary_from_payload(payload)


def _merge_ready_verdict_for_report(
    *,
    github_skipped: bool,
    github_pr: GitHubPrSummary | None,
    body_status: PrBodyStatus | None,
    has_local_changes: bool,
    local_errors: tuple[str, ...],
    pr_resolution: PrResolution,
) -> MergeReadyVerdict:
    verdict = evaluate_merge_ready(
        github_skipped=github_skipped,
        github_pr=github_pr,
        body_status=body_status,
        has_local_changes=has_local_changes,
        local_errors=local_errors,
    )
    if (
        not github_skipped
        and github_pr is None
        and verdict.reason == "no PR found for current branch"
    ):
        return MergeReadyVerdict(False, format_missing_pr_reason(pr_resolution))
    return verdict


def format_missing_pr_reason(pr_resolution: PrResolution) -> str:
    branch = pr_resolution.branch
    if pr_resolution.source == "slice_metadata_branch" and branch:
        return f"no PR found for slice branch {branch}"
    if branch:
        return f"no PR found for branch {branch}"
    return "no PR found"


def _pr_resolution_to_dict(pr_resolution: PrResolution) -> dict[str, Any]:
    return {
        "source": pr_resolution.source,
        "pr_number": pr_resolution.pr_number,
        "branch": pr_resolution.branch,
    }


def evaluate_merge_ready(
    *,
    github_skipped: bool,
    github_pr: GitHubPrSummary | None,
    body_status: PrBodyStatus | None,
    has_local_changes: bool,
    local_errors: tuple[str, ...],
) -> MergeReadyVerdict:
    """Return a deterministic merge-ready verdict with a short reason when not ready."""
    if github_skipped:
        return MergeReadyVerdict(False, "GitHub queries skipped")

    if github_pr is None:
        return MergeReadyVerdict(False, "no PR found for current branch")

    pr = github_pr
    if pr.merged:
        return MergeReadyVerdict(False, f"PR #{pr.number} already merged")

    if pr.state.upper() == "CLOSED":
        return MergeReadyVerdict(False, f"PR #{pr.number} closed without merge")

    if pr.state.upper() != "OPEN":
        return MergeReadyVerdict(False, f"PR state {pr.state}")

    if pr.is_draft:
        return MergeReadyVerdict(False, "draft PR")

    if body_status is None or not body_status.ready:
        return MergeReadyVerdict(False, "PR body not ready")

    if not has_local_changes:
        return MergeReadyVerdict(False, "no local changes vs base")

    if local_errors:
        return MergeReadyVerdict(False, "local validation failed")

    check_verdict = _evaluate_checks(pr.checks)
    if not check_verdict.ready:
        return check_verdict

    if pr.merge_state_status.upper() != "CLEAN":
        return MergeReadyVerdict(False, f"merge state {pr.merge_state_status}")

    return MergeReadyVerdict(True)


def _evaluate_checks(checks: tuple[PrCheckSummary, ...]) -> MergeReadyVerdict:
    if not checks:
        return MergeReadyVerdict(False, "checks pending")

    for check in checks:
        state = check.state.lower()
        if state in _CHECK_FAIL_STATES:
            return MergeReadyVerdict(False, f"check {check.name} failed")
        if state in _CHECK_PENDING_STATES or state not in _CHECK_PASS_STATES:
            return MergeReadyVerdict(False, "checks pending")

    return MergeReadyVerdict(True)


def format_merge_ready_verdict(verdict: MergeReadyVerdict) -> str:
    if verdict.ready:
        return "Merge ready: yes"
    if verdict.reason:
        return f"Merge ready: no ({verdict.reason})"
    return "Merge ready: no"


def pr_report_to_dict(report: PrReport) -> dict[str, Any]:
    """Convert a PR report into a JSON-serializable dictionary."""
    return {
        "issue": {
            "number": report.issue_number,
            "title": report.title,
            "url": report.issue_url,
        },
        "local": {
            "root": str(report.root),
            "base_branch": report.base_branch,
            "target_branch": report.target_branch,
            "current_branch": report.current_branch,
            "runs_dir": report.runs_dir,
            "run_dir": _relative_path(report.root, report.run_dir),
            "metadata_exists": True,
            "pr_body_path": _relative_path(report.root, report.body_file),
            "pr_body_status": _pr_body_status_label(report.body_status),
            "has_local_changes_vs_base": report.has_local_changes,
            "can_create_pr": report.can_create_pr,
            "local_errors": list(report.local_errors),
        },
        "github": _github_section(report),
        "pr_resolution": _pr_resolution_to_dict(report.pr_resolution),
        "pr": _pr_summary_dict(report.github_pr),
        "merge_ready": {
            "ready": report.merge_ready.ready,
            "reason": _merge_ready_reason(report.merge_ready),
        },
        "backend_usage": backend_usage_report_json(report.backend_usage, root=report.root),
        "scorecard": build_scorecard(report),
    }


def render_pr_report_json(report: PrReport) -> str:
    """Render a PR report as indented JSON."""
    return render_json(pr_report_to_dict(report))


def build_scorecard(report: PrReport) -> dict[str, Any]:
    """Derive a post-slice scorecard from an existing PR report."""
    pr_body_ready = report.body_status is not None and report.body_status.ready
    github_queried = not report.github_skipped
    warnings: list[str] = []
    errors = list(report.local_errors)

    if not pr_body_ready:
        errors.append("PR body not ready")

    checks_passed: bool | None = None
    checks_pending: bool | None = None
    checks_failed: bool | None = None

    if github_queried:
        checks = report.github_pr.checks if report.github_pr is not None else ()
        if checks:
            states = [check.state.lower() for check in checks]
            checks_failed = any(state in _CHECK_FAIL_STATES for state in states)
            checks_pending = any(
                state in _CHECK_PENDING_STATES or state not in _CHECK_PASS_STATES
                for state in states
            )
            checks_passed = not checks_failed and not checks_pending
        elif report.github_pr is not None:
            checks_pending = True
            checks_passed = False
            checks_failed = False

    overall, reason, pr_state, merged = _derive_scorecard_state(
        report=report,
        pr_body_ready=pr_body_ready,
        github_queried=github_queried,
        checks_passed=checks_passed,
        checks_pending=checks_pending,
        checks_failed=checks_failed,
        errors=errors,
    )

    if not github_queried:
        warnings.append("GitHub queries skipped")

    return {
        "overall": overall,
        "merge_ready": overall == "ready",
        "reason": reason,
        "pr_body_ready": pr_body_ready,
        "github_queried": github_queried,
        "checks_passed": checks_passed,
        "checks_pending": checks_pending,
        "checks_failed": checks_failed,
        "local_changes_vs_base": report.has_local_changes,
        "can_create_pr": report.can_create_pr,
        "pr_state": pr_state,
        "merged": merged,
        "warnings": warnings,
        "errors": errors,
    }


def format_scorecard_section(scorecard: dict[str, Any]) -> str:
    """Render the scorecard block for human pr-report output."""
    lines = [
        "Scorecard",
        f"  Overall: {scorecard['overall']}",
        f"  Merge ready: {'true' if scorecard['merge_ready'] else 'false'}",
        f"  Reason: {scorecard['reason']}",
    ]
    if scorecard.get("checks_passed") is not None:
        lines.append(f"  Checks passed: {'true' if scorecard['checks_passed'] else 'false'}")
    if scorecard.get("pr_body_ready") is not None:
        lines.append(f"  PR body ready: {'true' if scorecard['pr_body_ready'] else 'false'}")
    return "\n".join(lines)


def _derive_scorecard_state(
    *,
    report: PrReport,
    pr_body_ready: bool,
    github_queried: bool,
    checks_passed: bool | None,
    checks_pending: bool | None,
    checks_failed: bool | None,
    errors: list[str],
) -> tuple[ScorecardOverall, str, str | None, bool | None]:
    if not github_queried:
        return (
            "local_only",
            "GitHub queries skipped (--local-only; no gh calls made)",
            None,
            None,
        )

    if report.github_pr is None:
        return (
            "missing_pr",
            format_missing_pr_reason(report.pr_resolution),
            None,
            None,
        )

    pr = report.github_pr
    pr_state = pr.state
    merged = pr.merged

    if merged:
        return (
            "already_merged",
            f"PR #{pr.number} is already merged into {report.base_branch}.",
            pr_state,
            True,
        )

    state_upper = pr.state.upper()
    if state_upper == "CLOSED":
        return (
            "closed",
            f"PR #{pr.number} is closed without merge.",
            pr_state,
            False,
        )

    if state_upper != "OPEN":
        return (
            "unknown_remote_state",
            f"PR state {pr.state} could not be classified.",
            pr_state,
            merged,
        )

    if not pr_body_ready or errors:
        reason = "PR body not ready" if not pr_body_ready else "; ".join(errors)
        return ("not_ready", reason, pr_state, False)

    if checks_failed:
        failed_reason = report.merge_ready.reason or "remote checks failed"
        return ("not_ready", failed_reason, pr_state, False)

    if checks_pending or checks_passed is False:
        return (
            "waiting_for_checks",
            "remote checks are pending or not yet reported.",
            pr_state,
            False,
        )

    if report.merge_ready.ready:
        return (
            "ready",
            "checks passed and PR body is ready.",
            pr_state,
            False,
        )

    reason = report.merge_ready.reason or "PR is not merge-ready."
    return ("not_ready", reason, pr_state, False)


def _pr_summary_dict(github_pr: GitHubPrSummary | None) -> dict[str, Any] | None:
    if github_pr is None:
        return None
    return {
        "number": github_pr.number,
        "url": github_pr.url,
        "state": github_pr.state,
        "merged": github_pr.merged,
    }


def _github_section(report: PrReport) -> dict[str, Any]:
    if report.github_skipped:
        return {"queried": False, "reason": "local_only"}

    section: dict[str, Any] = {"queried": True}
    if report.github_pr is None:
        section["pr_number"] = None
        section["pr_url"] = None
        section["pr_state"] = None
        section["merge_state"] = None
        section["is_draft"] = None
        section["checks"] = []
        return section

    pr = report.github_pr
    section.update(
        {
            "pr_number": pr.number,
            "pr_url": pr.url,
            "pr_state": pr.state,
            "merge_state": pr.merge_state_status,
            "is_draft": pr.is_draft,
            "merged": pr.merged,
            "checks": [
                {
                    "name": check.name,
                    "status": check.state.upper(),
                    "url": check.url,
                }
                for check in pr.checks
            ],
        }
    )
    return section


def _merge_ready_reason(verdict: MergeReadyVerdict) -> str:
    if verdict.ready:
        return "ready"
    return verdict.reason or "not ready"


def _pr_body_status_label(body_status: PrBodyStatus | None) -> str | None:
    if body_status is None:
        return None
    return "READY" if body_status.ready else "NOT READY"


def _relative_path(root: Path, path: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _github_pr_summary_from_payload(payload: dict[str, Any]) -> GitHubPrSummary:
    checks: list[PrCheckSummary] = []
    for item in payload.get("statusCheckRollup") or []:
        if not isinstance(item, dict):
            continue
        typename = str(item.get("__typename", ""))
        if typename == "CheckRun":
            name = str(item.get("name", "check"))
            conclusion = str(item.get("conclusion", "")).lower()
            status = str(item.get("status", "")).lower()
            state = conclusion or status or "unknown"
            checks.append(
                PrCheckSummary(
                    name=name,
                    state=state,
                    url=str(item.get("detailsUrl", "")) or None,
                )
            )
        elif typename == "StatusContext":
            checks.append(
                PrCheckSummary(
                    name=str(item.get("context", "status")),
                    state=str(item.get("state", "unknown")).lower(),
                    url=str(item.get("targetUrl", "")) or None,
                )
            )

    return GitHubPrSummary(
        number=int(payload["number"]),
        url=str(payload.get("url", "")),
        state=str(payload.get("state", "")),
        merge_state_status=str(payload.get("mergeStateStatus", "")),
        is_draft=bool(payload.get("isDraft", False)),
        checks=tuple(checks),
        merged=bool(payload.get("mergedAt")),
    )
