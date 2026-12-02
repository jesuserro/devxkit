"""Read-only exact-identity hosted-gate report: PR HEAD, merged tree, release.

The gate answers one question truthfully: *which hosted evidence is green at
which exact revision?* Every verdict binds to an exact SHA — the PR's
``headRefOid`` for required checks, the ``mergeCommit`` for the integrated
tree's sentinel — and never rounds missing, pending, skipped or unreadable
evidence up to a PASS. Ambiguous evidence yields ``hold`` with the exact
missing proof, never a pass and never a crash.

Nothing is written anywhere: no comment, no PR change, no merge, no status, no
local state. Bounded polling (``--wait``) re-reads the same read-only
endpoints until pending checks conclude or the attempt budget ends; an
interrupted poll leaves nothing behind and re-running simply re-reads current
remote state (idempotent restart/recovery by construction).

Local CI receipts are surfaced as ``local_only`` context: a local full-gate
PASS is fast feedback about this checkout, a selective PASS is explicitly not
a full gate, and neither creates or satisfies a hosted check.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from devxkit.agent.github import GitHubCliError, find_open_pr_for_branch, git_root
from devxkit.ci.runner import load_latest
from devxkit.manifest_version import ManifestVersion, discover_manifest_version
from devxkit.release.core import ReleaseError, ReleaseState, build_release_plan, parse_version

DELIVERY_GATE_SCHEMA_VERSION = 1
DELIVERY_GATE_GENERATOR = "devxkit delivery gate"
DEFAULT_SENTINEL_CHECK = "main-sentinel"
DEFAULT_MAX_ATTEMPTS = 10
MIN_ATTEMPTS = 1
MAX_ATTEMPTS = 60
MIN_INTERVAL_SECONDS = 5.0
MAX_INTERVAL_SECONDS = 600.0

_FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_PASS_CONCLUSIONS = frozenset({"success", "neutral"})
_FAIL_CONCLUSIONS = frozenset(
    {"failure", "cancelled", "timed_out", "action_required", "startup_failure"}
)

GhRunner = Callable[[list[str], Path], subprocess.CompletedProcess[str]]
Sleep = Callable[[float], None]

Verdict = Literal["pass", "hold"]
SectionVerdict = Literal[
    "pass", "fail", "pending", "missing", "skipped", "unknown", "not_applicable"
]


@dataclass(frozen=True, slots=True)
class PrIdentity:
    """Exact PR identity as reported by GitHub at query time."""

    number: int
    url: str | None
    state: str | None
    merged: bool
    is_draft: bool
    base_branch: str | None
    base_oid: str | None
    head_branch: str | None
    head: str
    merged_at: str | None
    merge_commit: str | None


@dataclass(frozen=True, slots=True)
class CheckRunSummary:
    """One hosted check run at one exact revision."""

    name: str
    status: str | None
    conclusion: str | None
    started_at: str | None
    html_url: str | None
    app_id: int | None = None


@dataclass(frozen=True, slots=True)
class ContextVerdict:
    context: str
    verdict: SectionVerdict
    detail: str


@dataclass(frozen=True, slots=True)
class LocalEvidence:
    queried: bool
    run_id: str | None
    head: str | None
    head_matches: bool | None
    mode: str | None
    result: str | None
    state: str | None
    detail: str
    counts_toward: str = "local_only"


@dataclass(frozen=True, slots=True)
class DeliveryGateReport:
    root: Path
    pr_number: int | None
    pr: PrIdentity | None
    sentinel_name: str
    required_checks_known: bool | None
    required_contexts: tuple[str, ...]
    required_detail: str | None
    head_checks: tuple[ContextVerdict, ...]
    head_runs: tuple[CheckRunSummary, ...]
    head_verdict: SectionVerdict
    integrated_verdict: SectionVerdict
    integrated_detail: str
    sentinel_runs: tuple[CheckRunSummary, ...]
    release: dict[str, Any] | None
    local_evidence: LocalEvidence | None
    polling: dict[str, Any]
    verdict: Verdict
    reasons: tuple[str, ...] = field(default_factory=tuple)
    unverified: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)


# --------------------------------------------------------------------- io


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=cwd, check=False, capture_output=True, text=True)


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _json(text: str | None) -> Any:
    try:
        return json.loads(text or "")
    except json.JSONDecodeError:
        return None


def _sha(value: object) -> str | None:
    return value if isinstance(value, str) and _FULL_SHA_RE.fullmatch(value) else None


def _current_branch(root: Path) -> str | None:
    completed = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    branch = completed.stdout.strip() if completed.returncode == 0 else ""
    return branch or None


def _resolve_pr_number(
    root: Path, pr_number: int | None, branch: str | None
) -> tuple[int | None, str | None]:
    """Explicit ``--pr`` wins; else ``--branch`` or the current branch's open PR."""
    if pr_number is not None:
        if pr_number <= 0:
            return None, "--pr must be a positive PR number"
        return pr_number, None
    if branch is not None and not branch.strip():
        return None, "--branch must be a non-empty branch name"
    target = branch or _current_branch(root)
    if target is None:
        return None, "no PR selected: pass --pr or --branch (detached HEAD has no branch)"
    try:
        found = find_open_pr_for_branch(root, target)
    except GitHubCliError as error:
        return None, f"unable to list PRs for branch {target!r}: {error}"
    if found is None:
        return None, (
            f"no open PR found for branch {target!r}; pass --pr for a closed or merged PR"
        )
    return found, None


# ------------------------------------------------------------- remote reads


def _read_pr_identity(
    run: GhRunner, root: Path, pr_number: int
) -> tuple[PrIdentity | None, str | None]:
    completed = run(
        [
            "gh",
            "pr",
            "view",
            str(pr_number),
            "--json",
            "number,url,state,isDraft,mergedAt,mergeCommit,baseRefName,baseRefOid,"
            "headRefName,headRefOid",
        ],
        root,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        return None, "gh pr view failed: " + (detail[0] if detail else "unknown error")
    payload = _json(completed.stdout)
    if not isinstance(payload, dict):
        return None, "gh pr view returned invalid JSON"
    head = _sha(payload.get("headRefOid"))
    if head is None:
        return None, "gh pr view returned no valid 40-character headRefOid"
    number = payload.get("number")
    if not isinstance(number, int):
        return None, "gh pr view returned no valid PR number"
    state = payload.get("state")
    merged_at = payload.get("mergedAt")
    merge = payload.get("mergeCommit")
    merge_oid = _sha(merge.get("oid")) if isinstance(merge, dict) else None
    return (
        PrIdentity(
            number=number,
            url=payload.get("url") if isinstance(payload.get("url"), str) else None,
            state=state if isinstance(state, str) else None,
            merged=state == "MERGED" or isinstance(merged_at, str),
            is_draft=bool(payload.get("isDraft")),
            base_branch=(
                payload["baseRefName"] if isinstance(payload.get("baseRefName"), str) else None
            ),
            base_oid=_sha(payload.get("baseRefOid")),
            head_branch=(
                payload["headRefName"] if isinstance(payload.get("headRefName"), str) else None
            ),
            head=head,
            merged_at=merged_at if isinstance(merged_at, str) else None,
            merge_commit=merge_oid,
        ),
        None,
    )


def _read_required_contexts(
    run: GhRunner, root: Path, base_branch: str
) -> tuple[tuple[str, ...], dict[str, int], bool, str | None]:
    """Read required contexts and their explicit source-app restrictions."""
    completed = run(
        [
            "gh",
            "api",
            f"repos/{{owner}}/{{repo}}/branches/{base_branch}/protection/required_status_checks",
        ],
        root,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        return (
            (),
            {},
            False,
            (
                f"required-check contexts unavailable for branch {base_branch!r}: "
                + (detail[0] if detail else "unknown error")
            ),
        )
    payload = _json(completed.stdout)
    if not isinstance(payload, dict):
        return (), {}, False, "required_status_checks returned invalid JSON"
    raw = payload.get("contexts")
    checks = payload.get("checks")
    contexts: list[str] = []
    apps: dict[str, int] = {}
    if raw is not None:
        if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
            return (), {}, False, "malformed required contexts"
        contexts.extend(raw)
    if checks is not None:
        if not isinstance(checks, list):
            return (), {}, False, "malformed required check sources"
        for item in checks:
            if not isinstance(item, dict):
                return (), {}, False, "malformed required check source"
            context, app_id = item.get("context"), item.get("app_id")
            if not isinstance(context, str) or not context:
                return (), {}, False, "malformed required check context"
            if app_id is not None and (type(app_id) is not int or (app_id != -1 and app_id <= 0)):
                return (), {}, False, "malformed required check app identity"
            if context in apps and app_id != apps[context]:
                return (), {}, False, "conflicting required check app identities"
            if type(app_id) is int and app_id > 0:
                apps[context] = app_id
            contexts.append(context)
    if raw is None and checks is None:
        return (), {}, False, "required_status_checks returned no context list"
    return tuple(dict.fromkeys(contexts)), apps, True, None


def _read_check_runs(
    run: GhRunner, root: Path, sha: str
) -> tuple[tuple[CheckRunSummary, ...], str | None]:
    completed = run(
        ["gh", "api", f"repos/{{owner}}/{{repo}}/commits/{sha}/check-runs"],
        root,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        return (), f"check-runs unavailable for {sha[:12]}: {detail[:200]}"
    payload = _json(completed.stdout)
    raw = payload.get("check_runs") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return (), f"check-runs returned invalid JSON for {sha[:12]}"
    total = payload.get("total_count")
    if type(total) is not int or total != len(raw):
        return (), f"incomplete check-runs response for {sha[:12]}"
    runs: list[CheckRunSummary] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        if item.get("head_sha") != sha:
            return (), f"check-run revision mismatch for {sha[:12]}"
        app = item.get("app")
        app_id = app.get("id") if isinstance(app, dict) else None
        runs.append(
            CheckRunSummary(
                name=name,
                status=item.get("status") if isinstance(item.get("status"), str) else None,
                conclusion=(
                    item.get("conclusion") if isinstance(item.get("conclusion"), str) else None
                ),
                started_at=(
                    item.get("started_at") if isinstance(item.get("started_at"), str) else None
                ),
                html_url=item.get("html_url") if isinstance(item.get("html_url"), str) else None,
                app_id=app_id if type(app_id) is int else None,
            )
        )
    return tuple(runs), None


# ------------------------------------------------------------- evaluation


def _latest_run(runs: tuple[CheckRunSummary, ...]) -> CheckRunSummary | None:
    if not runs:
        return None
    return max(runs, key=lambda item: (item.started_at or "", item.name))


def _classify(run: CheckRunSummary | None) -> tuple[SectionVerdict, str]:
    """One check run at one exact revision; missing is never a pass."""
    if run is None:
        return "missing", "no check run at this exact revision"
    if run.status == "completed" and run.conclusion in _PASS_CONCLUSIONS:
        return "pass", f"conclusion {run.conclusion} at this exact revision"
    if run.conclusion in _FAIL_CONCLUSIONS:
        return "fail", f"conclusion {run.conclusion}"
    if run.conclusion == "skipped":
        return "skipped", "conclusion skipped: a skipped check is not a pass"
    if run.status == "completed":
        return "unknown", f"conclusion {run.conclusion!r} is not a recognized verdict"
    return "pending", f"status {run.status or 'unknown'}"


def _evaluate_contexts(
    contexts: tuple[str, ...], runs: tuple[CheckRunSummary, ...], apps: dict[str, int]
) -> tuple[tuple[ContextVerdict, ...], SectionVerdict]:
    if not contexts:
        return (), "unknown"
    by_name: dict[str, tuple[CheckRunSummary, ...]] = {}
    for run in runs:
        by_name.setdefault(run.name, ())
        by_name[run.name] += (run,)
    verdicts = []
    for context in contexts:
        candidates = by_name.get(context, ())
        if context in apps:
            candidates = tuple(item for item in candidates if item.app_id == apps[context])
        verdict, detail = _classify(_latest_run(candidates))
        if context in apps:
            detail += f"; required source app {apps[context]}"
        verdicts.append(ContextVerdict(context=context, verdict=verdict, detail=detail))
    overall: SectionVerdict = "pass"
    for item in verdicts:
        if item.verdict == "fail":
            overall = "fail"
            break
        if overall == "pass" and item.verdict != "pass":
            overall = item.verdict
    return tuple(verdicts), overall


def _build_release_section(root: Path) -> dict[str, Any]:
    """Read-only release readiness for the declared version (never a plan to act)."""
    declared: ManifestVersion = discover_manifest_version(root)
    section: dict[str, Any] = {
        "queried": True,
        "version": declared.version,
        "version_status": declared.status,
        "version_detail": declared.detail,
    }
    if declared.status != "found" or declared.version is None:
        section["status"] = "unknown"
        section["detail"] = declared.detail or "no declared release version"
        return section
    try:
        parse_version(declared.version)
    except ReleaseError as error:
        section["status"] = "unknown"
        section["detail"] = str(error)
        return section
    try:
        plan = build_release_plan(root, declared.version)
    except ReleaseError as error:
        section["status"] = "error"
        section["detail"] = str(error)
        return section
    section |= {
        "status": "published"
        if plan.state is ReleaseState.ALREADY_RELEASED
        else ("ready_to_publish" if plan.can_create else "blocked"),
        "state": plan.state.value,
        "tag": plan.version.tag,
        "can_create": plan.can_create,
        "already_published": plan.state is ReleaseState.ALREADY_RELEASED,
        "notes_present": plan.release_notes_present,
        "blockers": list(plan.blockers),
        "warnings": list(plan.warnings),
        "note": (
            "publication is a separate explicit human decision; this is read-only. "
            "When already published, blockers describe checkout hygiene only, never "
            "a pending operation"
        ),
    }
    return section


def _build_local_evidence(root: Path, head: str) -> LocalEvidence | None:
    """Surface the latest local CI receipt as context only; never hosted proof."""
    payload, _problem = load_latest(root, None, None)
    if payload is None:
        return None
    receipt_head = payload.get("head")
    receipt_head = receipt_head if isinstance(receipt_head, str) else None
    mode = payload.get("mode")
    mode = mode if isinstance(mode, str) else None
    result = payload.get("result")
    result = result if isinstance(result, str) else None
    state = payload.get("state")
    state = state if isinstance(state, str) else None
    run_id = payload.get("run_id")
    run_id = run_id if isinstance(run_id, str) else None
    head_matches = receipt_head == head if receipt_head is not None else None
    detail = "local receipt surfaced as context only"
    if head_matches is False:
        detail = "local receipt is for another revision; not evidence for this head"
    elif mode == "selective":
        detail = "selective receipt is not a full gate; never counts as full or hosted evidence"
    elif mode != "full":
        detail = "local receipt mode is unrecognized; treated as unknown"
    return LocalEvidence(
        queried=True,
        run_id=run_id,
        head=receipt_head,
        head_matches=head_matches,
        mode=mode,
        result=result,
        state=state,
        detail=detail,
    )


# ----------------------------------------------------------------- report


def _hold_report(
    root: Path,
    pr_number: int | None,
    sentinel_name: str,
    reasons: tuple[str, ...],
) -> DeliveryGateReport:
    return DeliveryGateReport(
        root=root,
        pr_number=pr_number,
        pr=None,
        sentinel_name=sentinel_name,
        required_checks_known=None,
        required_contexts=(),
        required_detail=None,
        head_checks=(),
        head_runs=(),
        head_verdict="unknown",
        integrated_verdict="not_applicable",
        integrated_detail="PR identity unavailable",
        sentinel_runs=(),
        release=None,
        local_evidence=None,
        polling={"wait": False, "attempts_used": 1, "max_attempts": 1, "interval_seconds": 0.0},
        verdict="hold",
        reasons=reasons,
        unverified=("gate evidence is incomplete",),
    )


def build_delivery_gate_report(
    cwd: Path,
    *,
    pr_number: int | None = None,
    branch: str | None = None,
    sentinel: str = DEFAULT_SENTINEL_CHECK,
    query_release: bool = False,
    wait: bool = False,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    interval_seconds: float = 30.0,
    runner: GhRunner | None = None,
    sleep: Sleep | None = None,
) -> DeliveryGateReport:
    """Build the read-only exact-identity gate report; verdict is ``pass`` or ``hold``.

    Every fact is re-read on each invocation and nothing is persisted, so
    repeated or interrupted runs are safe and converge to the same verdict for
    the same remote state. ``wait`` polls read-only endpoints while required
    checks are pending, bounded by ``max_attempts`` and ``interval_seconds``.
    """
    root = git_root(cwd)
    run = runner or _run
    pause = sleep or _sleep
    if not MIN_ATTEMPTS <= max_attempts <= MAX_ATTEMPTS:
        raise ValueError(f"--max-attempts must be between {MIN_ATTEMPTS} and {MAX_ATTEMPTS}")
    if not MIN_INTERVAL_SECONDS <= interval_seconds <= MAX_INTERVAL_SECONDS:
        raise ValueError(
            f"--interval must be between {MIN_INTERVAL_SECONDS:.0f} and "
            f"{MAX_INTERVAL_SECONDS:.0f} seconds"
        )

    resolved, problem = _resolve_pr_number(root, pr_number, branch)
    if resolved is None:
        return _hold_report(root, pr_number, sentinel, (problem or "no PR selected",))
    pr, problem = _read_pr_identity(run, root, resolved)
    if pr is None:
        return _hold_report(root, resolved, sentinel, (problem or "PR identity unavailable",))

    reasons: list[str] = []
    unverified: list[str] = []
    warnings: list[str] = []

    attempts = 1
    required: tuple[str, ...] = ()
    required_known: bool | None = None
    required_apps: dict[str, int] = {}
    required_detail: str | None = None
    head_runs: tuple[CheckRunSummary, ...] = ()
    head_problem: str | None = None
    head_overall: SectionVerdict = "unknown"
    while True:
        required, required_apps, required_known, required_detail = _read_required_contexts(
            run, root, pr.base_branch or "main"
        )
        head_runs, head_problem = _read_check_runs(run, root, pr.head)
        _, head_overall = _evaluate_contexts(required, head_runs, required_apps)
        fresh, fresh_problem = _read_pr_identity(run, root, resolved)
        if fresh is None:
            reasons.append(fresh_problem or "PR identity became unavailable during polling")
            break
        if fresh.head != pr.head:
            reasons.append(
                f"PR head changed during polling ({pr.head[:12]} -> {fresh.head[:12]}); "
                "re-run the gate to bind the new head"
            )
            pr = fresh
            break
        if fresh.base_branch != pr.base_branch or fresh.base_oid != pr.base_oid:
            reasons.append("PR base changed during polling; re-run the gate to bind the new base")
            pr = fresh
            break
        pr = fresh
        if not wait or head_overall != "pending" or attempts >= max_attempts:
            break
        pause(interval_seconds)
        attempts += 1

    context_verdicts, head_verdict = _evaluate_contexts(required, head_runs, required_apps)
    if pr.base_branch is None or pr.base_oid is None:
        unverified.append("PR base identity unavailable")
    if required_known is not True:
        unverified.append(required_detail or "required-check contexts are unknown")
    elif not required:
        reasons.append(
            "branch protection requires no checks: no hosted gate is enforced on "
            f"{pr.base_branch or 'main'}"
        )
    for item in context_verdicts:
        if item.verdict == "fail":
            reasons.append(f"required check {item.context!r} failed: {item.detail}")
        elif item.verdict in {"missing", "skipped", "unknown"}:
            reasons.append(f"required check {item.context!r}: {item.verdict} — {item.detail}")
        elif item.verdict == "pending":
            unverified.append(f"required check {item.context!r} is pending: {item.detail}")
    if head_problem is not None:
        unverified.append(head_problem)
    if pr.state not in {"OPEN", "MERGED"}:
        reasons.append(f"PR state is {pr.state!r}: closed without merge")
    elif pr.is_draft and not pr.merged:
        reasons.append("PR is a draft")

    integrated_verdict: SectionVerdict = "not_applicable"
    integrated_detail = "not merged: the integrated tree does not exist yet"
    sentinel_runs: tuple[CheckRunSummary, ...] = ()
    if pr.merged:
        if pr.merge_commit is None:
            integrated_verdict = "unknown"
            integrated_detail = "PR is merged but gh reported no valid merge commit SHA"
            unverified.append(integrated_detail)
        else:
            sentinel_runs, sentinel_problem = _read_check_runs(run, root, pr.merge_commit)
            if sentinel_problem is not None:
                integrated_verdict = "unknown"
                integrated_detail = sentinel_problem
                unverified.append(sentinel_problem)
            else:
                matching = tuple(item for item in sentinel_runs if item.name == sentinel)
                verdict, detail = _classify(_latest_run(matching))
                integrated_verdict = verdict
                integrated_detail = detail
                if verdict != "pass":
                    reasons.append(
                        f"integrated tree {pr.merge_commit[:12]} sentinel {sentinel!r}: "
                        f"{verdict} — {detail}"
                    )

    release: dict[str, Any] | None = None
    if query_release:
        release = _build_release_section(root)
        status = release.get("status")
        if status in {"unknown", "error"}:
            unverified.append(f"release readiness: {release.get('detail')}")
        elif status == "blocked":
            reasons.extend(f"release: {item}" for item in release.get("blockers", []))

    local = _build_local_evidence(root, pr.head)
    if local is not None:
        if local.mode == "selective":
            warnings.append(
                "latest local receipt is a selective run: not a full gate, never hosted evidence"
            )
        if local.result == "pass" and local.mode == "full" and local.head_matches:
            warnings.append(
                "local full-gate PASS is feedback about this checkout only; hosted checks "
                "are evaluated independently above"
            )

    verdict: Verdict = "pass" if not reasons and not unverified else "hold"

    return DeliveryGateReport(
        root=root,
        pr_number=pr.number,
        pr=pr,
        sentinel_name=sentinel,
        required_checks_known=required_known,
        required_contexts=required,
        required_detail=required_detail,
        head_checks=context_verdicts,
        head_runs=head_runs,
        head_verdict=head_verdict,
        integrated_verdict=integrated_verdict,
        integrated_detail=integrated_detail,
        sentinel_runs=sentinel_runs,
        release=release,
        local_evidence=local,
        polling={
            "wait": wait,
            "attempts_used": attempts,
            "max_attempts": max_attempts,
            "interval_seconds": interval_seconds,
            "head_stable": not any("PR head changed" in reason for reason in reasons),
        },
        verdict=verdict,
        reasons=tuple(reasons),
        unverified=tuple(unverified),
        warnings=tuple(warnings),
    )


def build_delivery_gate_json(report: DeliveryGateReport) -> dict[str, Any]:
    pr = report.pr
    payload: dict[str, Any] = {
        "schema_version": DELIVERY_GATE_SCHEMA_VERSION,
        "generator": DELIVERY_GATE_GENERATOR,
        "kind": "delivery_gate_report",
        "scope": "read_only",
        "root": str(report.root),
        "pr_number": report.pr_number,
        "verdict": report.verdict,
        "reasons": list(report.reasons),
        "unverified": list(report.unverified),
        "warnings": list(report.warnings),
        "note": (
            "read-only evidence report; this command never merges, comments, writes "
            "status, or mutates anything"
        ),
        "pr": None
        if pr is None
        else {
            "number": pr.number,
            "url": pr.url,
            "state": pr.state,
            "merged": pr.merged,
            "is_draft": pr.is_draft,
            "base_branch": pr.base_branch,
            "base_oid": pr.base_oid,
            "head_branch": pr.head_branch,
            "head": pr.head,
            "merged_at": pr.merged_at,
            "merge_commit": pr.merge_commit,
        },
        "required_checks": {
            "known": report.required_checks_known,
            "contexts": list(report.required_contexts),
            "detail": report.required_detail,
        },
        "head_checks": {
            "binding": "exact headRefOid",
            "head": None if pr is None else pr.head,
            "verdict": report.head_verdict,
            "runs": [
                {
                    "name": item.name,
                    "status": item.status,
                    "conclusion": item.conclusion,
                    "started_at": item.started_at,
                    "url": item.html_url,
                    "app_id": item.app_id,
                }
                for item in report.head_runs
            ],
            "required_verdicts": [
                {"context": item.context, "verdict": item.verdict, "detail": item.detail}
                for item in report.head_checks
            ],
        },
        "integrated_tree": {
            "applicable": report.integrated_verdict != "not_applicable",
            "merge_commit": None if pr is None else pr.merge_commit,
            "sentinel": {
                "name": report.sentinel_name,
                "verdict": report.integrated_verdict,
                "detail": report.integrated_detail,
                "runs": [
                    {"name": item.name, "status": item.status, "conclusion": item.conclusion}
                    for item in report.sentinel_runs
                ],
            },
            "note": (
                "a merge creates a new tree no PR check evaluated; the sentinel at the "
                "exact merged SHA is a canary, never a second exhaustive gate"
            ),
        },
        "release": report.release,
        "local_evidence": None
        if report.local_evidence is None
        else {
            "queried": report.local_evidence.queried,
            "run_id": report.local_evidence.run_id,
            "head": report.local_evidence.head,
            "head_matches": report.local_evidence.head_matches,
            "mode": report.local_evidence.mode,
            "result": report.local_evidence.result,
            "state": report.local_evidence.state,
            "detail": report.local_evidence.detail,
            "counts_toward": report.local_evidence.counts_toward,
        },
        "polling": report.polling,
    }
    return payload


def render_delivery_gate(report: DeliveryGateReport) -> str:
    pr = report.pr
    lines = [
        "devxkit delivery gate (read-only)",
        f"Root: {report.root}",
        f"Verdict: {report.verdict.upper()}",
    ]
    if pr is None:
        lines.append(f"PR: #{report.pr_number} (identity unavailable)")
    else:
        lines.append(
            f"PR: #{pr.number} {pr.state or '?'} head={pr.head[:12]} "
            f"base={pr.base_branch or '?'}@{(pr.base_oid or '?')[:12]}"
        )
        if pr.merged:
            merged = pr.merge_commit[:12] if pr.merge_commit else "unknown"
            lines.append(f"Merged: {merged}")
    lines.append(f"Required contexts: {', '.join(report.required_contexts) or 'unknown'}")
    for item in report.head_checks:
        lines.append(f"  head check {item.context}: {item.verdict} — {item.detail}")
    lines.append(f"Head verdict: {report.head_verdict}")
    integrated = report.integrated_verdict
    if integrated == "not_applicable":
        lines.append("Integrated tree: n/a (PR not merged)")
    else:
        lines.append(
            f"Integrated tree ({report.sentinel_name}): {integrated} — {report.integrated_detail}"
        )
    if report.release is not None:
        lines.append(
            f"Release: {report.release.get('status')} ({report.release.get('detail') or ''})"
        )
    if report.local_evidence is not None:
        lines.append(
            f"Local receipt: mode={report.local_evidence.mode} "
            f"result={report.local_evidence.result} ({report.local_evidence.detail})"
        )
    polling = report.polling
    lines.append(
        f"Polling: attempts={polling.get('attempts_used')}/{polling.get('max_attempts')} "
        f"wait={polling.get('wait')}"
    )
    if report.reasons:
        lines.append("Hold reasons:")
        lines.extend(f"  - {item}" for item in report.reasons)
    if report.unverified:
        lines.append("Unverified:")
        lines.extend(f"  - {item}" for item in report.unverified)
    if report.warnings:
        lines.append("Warnings:")
        lines.extend(f"  - {item}" for item in report.warnings)
    lines.append("")
    return "\n".join(lines)
