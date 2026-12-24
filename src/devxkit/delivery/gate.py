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
import tomllib
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit, urlunsplit

from devxkit.agent.github import (
    GitHubCliError,
    GitHubRunner,
    ReadState,
    find_open_pr_for_branch,
    git_root,
    read_github_api,
    read_github_pages,
    run_github_read,
)
from devxkit.ci.runner import CI_COMPOSITE_KIND, load_latest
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

GhRunner = GitHubRunner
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
    source: Literal["check_run", "commit_status"] = "check_run"
    source_id: int | None = None
    record_id: int | None = None


@dataclass(frozen=True, slots=True)
class RequiredCheck:
    context: str
    app_id: int | None
    source: Literal["classic", "ruleset", "declared"]
    ruleset_id: int | None = None
    ruleset_source_type: str | None = None
    ruleset_source: str | None = None
    strict: bool | None = None


@dataclass(frozen=True, slots=True)
class RequiredEvidence:
    base_branch: str
    authority: Literal["authoritative", "inferred", "unknown"]
    classic: ReadState
    rulesets: ReadState
    requirements: tuple[RequiredCheck, ...]
    detail: str | None = None
    classic_absent: bool = False

    @property
    def contexts(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(item.context for item in self.requirements))

    @property
    def apps(self) -> dict[str, int]:
        return {item.context: item.app_id for item in self.requirements if item.app_id is not None}


@dataclass(frozen=True, slots=True)
class SentinelEvidence:
    sha: str
    name: str
    app_id: int | None
    evidence: ReadState
    verdict: SectionVerdict
    detail: str
    runs: tuple[CheckRunSummary, ...]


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
    required_evidence: RequiredEvidence | None = None
    head_sources: dict[str, ReadState] = field(default_factory=dict)
    sentinel_evidence: SentinelEvidence | None = None


# --------------------------------------------------------------------- io


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return run_github_read(argv, cwd)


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
    except (GitHubCliError, OSError, subprocess.TimeoutExpired):
        return None, "unable to list open PRs for the selected branch"
    if found is None:
        return None, (
            f"no open PR found for branch {target!r}; pass --pr for a closed or merged PR"
        )
    return found, None


# ------------------------------------------------------------- remote reads


def _read_pr_identity(
    run: GhRunner, root: Path, pr_number: int
) -> tuple[PrIdentity | None, str | None]:
    try:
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
    except (OSError, subprocess.TimeoutExpired):
        return None, "gh pr view failed: unavailable"
    if completed.returncode != 0:
        return None, "gh pr view failed: unavailable"
    payload = _json(completed.stdout)
    if not isinstance(payload, dict):
        return None, "gh pr view returned invalid JSON"
    head = _sha(payload.get("headRefOid"))
    if head is None:
        return None, "gh pr view returned no valid 40-character headRefOid"
    number = payload.get("number")
    if type(number) is not int or number != pr_number:
        return None, "gh pr view returned no valid PR number"
    state = payload.get("state")
    merged_at = payload.get("mergedAt")
    if type(payload.get("isDraft")) is not bool or (
        (state == "MERGED") != isinstance(merged_at, str)
    ):
        return None, "gh pr view returned inconsistent PR state"
    merge = payload.get("mergeCommit")
    merge_oid = _sha(merge.get("oid")) if isinstance(merge, dict) else None
    return (
        PrIdentity(
            number=number,
            url=_evidence_url(payload.get("url")),
            state=state if isinstance(state, str) else None,
            merged=state == "MERGED",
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


def _policy_entries(raw: object, app_key: str) -> dict[str, int | None]:
    if not isinstance(raw, list):
        raise ValueError
    entries: dict[str, int | None] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError
        context, app = item.get("context"), item.get(app_key)
        if not isinstance(context, str) or not context.strip():
            raise ValueError
        if app is not None and (type(app) is not int or (app != -1 and app <= 0)):
            raise ValueError
        app = app if app != -1 else None
        if context in entries and entries[context] != app:
            raise PolicyConflict
        entries[context] = app
    return entries


class PolicyConflict(ValueError):
    """The same context has conflicting source identities."""


def _classic_entries(payload: object) -> tuple[RequiredCheck, ...]:
    if not isinstance(payload, dict) or not {"contexts", "checks"}.intersection(payload):
        raise ValueError
    raw = payload.get("contexts", [])
    strict = payload.get("strict")
    if strict is not None and type(strict) is not bool:
        raise ValueError
    if not isinstance(raw, list) or not all(isinstance(item, str) and item.strip() for item in raw):
        raise ValueError
    entries = dict.fromkeys(raw) | _policy_entries(payload.get("checks", []), "app_id")
    return tuple(
        RequiredCheck(context, app, "classic", strict=strict) for context, app in entries.items()
    )


def _ruleset_entries(payload: list[Any]) -> tuple[RequiredCheck, ...]:
    entries: list[RequiredCheck] = []
    for rule in payload:
        if not isinstance(rule, dict) or not isinstance(rule.get("type"), str) or not rule["type"]:
            raise ValueError
        if rule["type"] in {"workflows", "merge_queue", "code_scanning", "required_deployments"}:
            raise PolicyConflict
        if rule["type"] != "required_status_checks":
            continue
        params = rule.get("parameters")
        rule_id = rule.get("ruleset_id")
        source_type, source = rule.get("ruleset_source_type"), rule.get("ruleset_source")
        if (
            not isinstance(params, dict)
            or type(rule_id) is not int
            or rule_id <= 0
            or not isinstance(source_type, str)
            or not source_type
            or not isinstance(source, str)
            or not source
        ):
            raise ValueError
        strict = params.get("strict_required_status_checks_policy")
        if type(strict) is not bool:
            raise ValueError
        entries.extend(
            RequiredCheck(context, app, "ruleset", rule_id, source_type, source, strict)
            for context, app in _policy_entries(
                params.get("required_status_checks"), "integration_id"
            ).items()
        )
    return tuple(dict.fromkeys(entries))


def _delivery_config(root: Path) -> dict[str, Any] | None:
    try:
        project = tomllib.loads((root / ".project.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return None
    devxkit = project.get("devxkit", {})
    delivery = devxkit.get("delivery", {}) if isinstance(devxkit, dict) else None
    return delivery if isinstance(delivery, dict) else None


def read_required_evidence(
    root: Path, base_branch: str, *, run: GhRunner = _run
) -> RequiredEvidence:
    """Combine classic protection and all active rules applicable to the exact branch."""
    branch = quote(base_branch, safe="")
    prefix = "repos/{owner}/{repo}"
    classic = read_github_api(
        root, f"{prefix}/branches/{branch}/protection/required_status_checks", run=run
    )
    rules = read_github_pages(root, f"{prefix}/rules/branches/{branch}", run=run)
    classic_state, rules_state = classic.state, rules.state
    classic_entries: tuple[RequiredCheck, ...] = ()
    rules_entries: tuple[RequiredCheck, ...] = ()
    classic_absent = (
        classic_state == "not_found"
        and isinstance(classic.payload, dict)
        and classic.payload.get("message")
        in ("Branch not protected", "Required status checks not enabled")
    )
    if classic_state == "not_found" and not classic_absent:
        ref = read_github_api(root, f"{prefix}/branches/{branch}", run=run)
        classic_absent = (
            ref.state == "ok"
            and isinstance(ref.payload, dict)
            and ref.payload.get("name") == base_branch
            and ref.payload.get("protected") is False
        )
    if classic_state == "ok":
        try:
            classic_entries = _classic_entries(classic.payload)
        except PolicyConflict:
            classic_state = "ambiguous"
        except ValueError:
            classic_state = "malformed"
    if rules_state == "ok":
        try:
            rules_entries = _ruleset_entries(rules.payload)
        except PolicyConflict:
            rules_state = "ambiguous"
        except ValueError:
            rules_state = "malformed"

    entries = classic_entries + rules_entries
    pinned: dict[str, int] = {}
    conflict = False
    for item in entries:
        if item.app_id is not None:
            conflict |= pinned.setdefault(item.context, item.app_id) != item.app_id
    if (classic_state == "ok" or classic_absent) and rules_state == "ok" and not conflict:
        return RequiredEvidence(
            base_branch,
            "authoritative",
            classic_state,
            rules_state,
            entries,
            classic_absent=classic_absent,
        )
    detail = (
        "required-check contexts unavailable: conflicting required source apps"
        if conflict
        else f"required-check contexts unavailable: classic={classic_state}, rulesets={rules_state}"
    )
    fallback = (_delivery_config(root) or {}).get("fallback")
    if isinstance(fallback, dict) and fallback.get("base_branch") == base_branch:
        contexts = fallback.get("required_contexts")
        if (
            isinstance(contexts, list)
            and contexts
            and all(isinstance(item, str) and item.strip() for item in contexts)
        ):
            inferred = tuple(
                RequiredCheck(item, None, "declared") for item in dict.fromkeys(contexts)
            )
            return RequiredEvidence(
                base_branch,
                "inferred",
                classic_state,
                rules_state,
                entries + inferred,
                detail,
                classic_absent,
            )
    return RequiredEvidence(
        base_branch, "unknown", classic_state, rules_state, entries, detail, classic_absent
    )


def _evidence_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None:
            return None
        return urlunsplit(parts._replace(query="", fragment=""))
    except ValueError:
        return None


def _read_check_runs(
    run: GhRunner, root: Path, sha: str
) -> tuple[tuple[CheckRunSummary, ...], ReadState]:
    result = read_github_pages(
        root,
        f"repos/{{owner}}/{{repo}}/commits/{sha}/check-runs?filter=latest",
        items_key="check_runs",
        run=run,
    )
    if result.state != "ok":
        return (), result.state
    runs: list[CheckRunSummary] = []
    seen: set[int] = set()
    for item in result.payload:
        if not isinstance(item, dict):
            return (), "malformed"
        name, record_id = item.get("name"), item.get("id")
        if (
            not isinstance(name, str)
            or not name.strip()
            or type(record_id) is not int
            or record_id <= 0
            or not isinstance(item.get("status"), str)
            or (item.get("conclusion") is not None and not isinstance(item["conclusion"], str))
        ):
            return (), "malformed"
        if record_id in seen:
            return (), "incomplete"
        seen.add(record_id)
        if item.get("head_sha") != sha:
            return (), "ambiguous"
        app = item.get("app")
        app_id = app.get("id") if isinstance(app, dict) else None
        if app_id is not None and (type(app_id) is not int or app_id <= 0):
            return (), "malformed"
        runs.append(
            CheckRunSummary(
                name=name,
                status=item["status"],
                conclusion=item.get("conclusion"),
                started_at=item.get("started_at")
                if isinstance(item.get("started_at"), str)
                else None,
                html_url=_evidence_url(item.get("html_url")),
                app_id=app_id,
                source_id=app_id,
                record_id=record_id,
            )
        )
    return tuple(runs), "ok"


def _read_commit_statuses(
    run: GhRunner, root: Path, sha: str
) -> tuple[tuple[CheckRunSummary, ...], ReadState]:
    result = read_github_pages(
        root,
        f"repos/{{owner}}/{{repo}}/commits/{sha}/status",
        items_key="statuses",
        expected_sha=sha,
        run=run,
    )
    if result.state != "ok":
        return (), result.state
    statuses: list[CheckRunSummary] = []
    seen: set[int] = set()
    for item in result.payload:
        if not isinstance(item, dict):
            return (), "malformed"
        context, state, record_id = item.get("context"), item.get("state"), item.get("id")
        if (
            not isinstance(context, str)
            or not context.strip()
            or state not in ("success", "failure", "error", "pending")
            or type(record_id) is not int
            or record_id <= 0
        ):
            return (), "malformed"
        if record_id in seen:
            return (), "incomplete"
        seen.add(record_id)
        creator = item.get("creator")
        creator_id = creator.get("id") if isinstance(creator, dict) else None
        statuses.append(
            CheckRunSummary(
                context,
                "in_progress" if state == "pending" else "completed",
                "failure" if state == "error" else state,
                None,
                None,
                source="commit_status",
                source_id=creator_id if type(creator_id) is int else None,
                record_id=record_id,
            )
        )
    return tuple(statuses), "ok"


# ------------------------------------------------------------- evaluation


def _classify(run: CheckRunSummary | None) -> tuple[SectionVerdict, str]:
    """One check run at one exact revision; missing is never a pass."""
    if run is None:
        return "missing", "no matching check run or status at this exact revision"
    if run.status == "completed" and run.conclusion in _PASS_CONCLUSIONS:
        return "pass", f"conclusion {run.conclusion} at this exact revision"
    if run.conclusion in _FAIL_CONCLUSIONS:
        return "fail", f"conclusion {run.conclusion}"
    if run.conclusion == "skipped":
        return "skipped", "conclusion skipped: a skipped check is not a pass"
    if run.status == "completed":
        return "unknown", f"conclusion {run.conclusion!r} is not a recognized verdict"
    if run.status in {"queued", "in_progress", "waiting", "requested", "pending"}:
        return "pending", f"status {run.status}"
    return "unknown", f"unrecognized status {run.status!r}"


def _evaluate_contexts(
    contexts: tuple[str, ...], runs: tuple[CheckRunSummary, ...], apps: dict[str, int]
) -> tuple[tuple[ContextVerdict, ...], SectionVerdict]:
    if not contexts:
        return (), "unknown"
    by_name: dict[str, list[CheckRunSummary]] = {}
    for run in runs:
        by_name.setdefault(run.name, []).append(run)
    verdicts = []
    for context in contexts:
        candidates = by_name.get(context, [])
        checks = [item for item in candidates if item.source == "check_run"]
        statuses = [item for item in candidates if item.source == "commit_status"]
        app_id = apps.get(context)
        if app_id is not None:
            checks = [item for item in checks if item.app_id == app_id]
        if len(checks) > 1 or len(statuses) > 1:
            verdict, detail = "unknown", "multiple candidates for the same required context"
        elif statuses and app_id is not None:
            verdict, detail = "unknown", "legacy status cannot establish the required app identity"
        elif checks and statuses:
            check_verdict, check_detail = _classify(checks[0])
            status_verdict, status_detail = _classify(statuses[0])
            verdict = (
                check_verdict
                if check_verdict != "pass" and status_verdict != "fail"
                else status_verdict
            )
            detail = f"check run: {check_detail}; commit status: {status_detail}"
        else:
            verdict, detail = _classify(next(iter(checks + statuses), None))
        if app_id is not None:
            detail += f"; required source app {app_id}"
        verdicts.append(ContextVerdict(context=context, verdict=verdict, detail=detail))
    overall: SectionVerdict = "pass"
    for item in verdicts:
        if item.verdict == "fail":
            overall = "fail"
            break
        if overall == "pass" and item.verdict != "pass":
            overall = item.verdict
    return tuple(verdicts), overall


def _sentinel_settings(root: Path, name: str | None) -> tuple[str, int | None, str | None]:
    delivery = _delivery_config(root)
    config = delivery.get("sentinel", {}) if delivery is not None else None
    if not isinstance(config, dict):
        return name or DEFAULT_SENTINEL_CHECK, None, "invalid sentinel configuration"
    configured_name = config.get("name", DEFAULT_SENTINEL_CHECK)
    selected = name if name is not None else configured_name
    if not isinstance(selected, str) or not selected.strip():
        return DEFAULT_SENTINEL_CHECK, None, "invalid sentinel name"
    app = config.get("app_id") if selected == configured_name else None
    if app is not None and (type(app) is not int or app <= 0):
        return selected, None, "invalid sentinel app ID"
    return selected, app, None


def read_sentinel_evidence(
    root: Path, sha: str, *, name: str | None = None, run: GhRunner = _run
) -> SentinelEvidence:
    """Evaluate one check-run canary at an exact integrated SHA."""
    selected, app, problem = _sentinel_settings(root, name)
    if problem:
        return SentinelEvidence(sha, selected, None, "malformed", "unknown", problem, ())
    if _sha(sha) is None:
        return SentinelEvidence(
            sha, selected, app, "malformed", "unknown", "invalid integrated SHA", ()
        )
    runs, state = _read_check_runs(run, root, sha)
    if state != "ok":
        return SentinelEvidence(sha, selected, app, state, "unknown", f"check-runs: {state}", ())
    candidates = tuple(
        item for item in runs if item.name == selected and (app is None or item.app_id == app)
    )
    if len(candidates) > 1:
        return SentinelEvidence(
            sha,
            selected,
            app,
            "ambiguous",
            "unknown",
            "multiple sentinel check runs at this revision",
            runs,
        )
    verdict, detail = _classify(next(iter(candidates), None))
    return SentinelEvidence(sha, selected, app, state, verdict, detail, runs)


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
    elif mode == "composite" and payload.get("kind") == CI_COMPOSITE_KIND:
        detail = "recovery receipt records local composite coverage only"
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
    sentinel: str | None = None,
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
    checks or the exact merged sentinel are pending, bounded by
    ``max_attempts`` and ``interval_seconds``.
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

    sentinel_name, _, sentinel_problem = _sentinel_settings(root, sentinel)
    reasons = [sentinel_problem] if sentinel_problem else []
    resolved, problem = _resolve_pr_number(root, pr_number, branch)
    if resolved is None:
        return _hold_report(root, pr_number, sentinel_name, (*reasons, problem or "no PR selected"))
    pr, problem = _read_pr_identity(run, root, resolved)
    if pr is None:
        return _hold_report(
            root, resolved, sentinel_name, (*reasons, problem or "PR identity unavailable")
        )

    unverified: list[str] = []
    warnings: list[str] = []

    attempts = 1
    required_evidence: RequiredEvidence | None = None
    head_sources: dict[str, ReadState] = {}
    head_runs: tuple[CheckRunSummary, ...] = ()
    required: tuple[str, ...] = ()
    required_apps: dict[str, int] = {}
    identity_stable = False
    initial_policy: RequiredEvidence | None = None
    sentinel_evidence: SentinelEvidence | None = None
    sentinel_identity: tuple[str, int | None, int | None, int | None] | None = None
    integrated_verdict: SectionVerdict = "not_applicable"
    integrated_detail = "not merged: the integrated tree does not exist yet"
    while True:
        if pr.base_branch and pr.base_oid:
            required_evidence = read_required_evidence(root, pr.base_branch, run=run)
            required = required_evidence.contexts
            required_apps = required_evidence.apps
        checks, checks_state = _read_check_runs(run, root, pr.head)
        statuses, statuses_state = _read_commit_statuses(run, root, pr.head)
        head_runs = checks + statuses
        head_sources = {"check_runs": checks_state, "commit_statuses": statuses_state}
        context_verdicts, head_overall = _evaluate_contexts(required, head_runs, required_apps)
        identity_stable = False
        fresh, fresh_problem = _read_pr_identity(run, root, resolved)
        if fresh is None:
            reasons.append(fresh_problem or "PR identity became unavailable during polling")
            break
        if fresh.head != pr.head:
            reasons.append(
                f"PR head changed during polling ({pr.head[:12]} -> {fresh.head[:12]}); "
                "re-run the gate to bind the new head"
            )
            break
        if fresh.base_branch != pr.base_branch or fresh.base_oid != pr.base_oid:
            reasons.append("PR base changed during polling; re-run the gate to bind the new base")
            break
        if fresh != pr:
            reasons.append(
                "PR state or integration identity changed during polling; re-run the gate"
            )
            break
        identity_stable = True
        if pr.merged:
            if initial_policy is None:
                initial_policy = required_evidence
            elif required_evidence != initial_policy:
                reasons.append(
                    "Native required-check policy changed during polling; re-run the gate"
                )
                identity_stable = False
                break
            if pr.merge_commit is None:
                integrated_verdict = "unknown"
                integrated_detail = "PR is merged but gh reported no valid merge commit SHA"
            else:
                sentinel_evidence = read_sentinel_evidence(
                    root, pr.merge_commit, name=sentinel, run=run
                )
                sentinel_name = sentinel_evidence.name
                integrated_verdict = sentinel_evidence.verdict
                integrated_detail = sentinel_evidence.detail
                candidate = next(
                    (
                        item
                        for item in sentinel_evidence.runs
                        if item.name == sentinel_name
                        and (
                            sentinel_evidence.app_id is None
                            or item.app_id == sentinel_evidence.app_id
                        )
                    ),
                    None,
                )
                current_identity = (
                    sentinel_name,
                    sentinel_evidence.app_id,
                    candidate.app_id if candidate else None,
                    candidate.record_id if candidate else None,
                )
                if (
                    integrated_verdict in {"pass", "pending"}
                    and sentinel_identity is not None
                    and current_identity != sentinel_identity
                ):
                    integrated_verdict = "unknown"
                    integrated_detail = (
                        "Sentinel check identity changed during polling; re-run the gate"
                    )
                sentinel_identity = current_identity
                fresh, _ = _read_pr_identity(run, root, resolved)
                if fresh != pr:
                    identity_stable = False
                    integrated_verdict = "unknown"
                    integrated_detail = (
                        "PR identity changed or became unavailable during sentinel read"
                    )
                    reasons.append(integrated_detail)
        if (
            not wait
            or not identity_stable
            or attempts >= max_attempts
            or required_evidence is None
            or required_evidence.authority != "authoritative"
            or any(state != "ok" for state in head_sources.values())
            or not required
            or any(item.verdict not in {"pass", "pending"} for item in context_verdicts)
            or (pr.merged and integrated_verdict not in {"pass", "pending"})
            or (head_overall != "pending" and integrated_verdict != "pending")
        ):
            break
        pause(interval_seconds)
        attempts += 1

    context_verdicts, head_verdict = _evaluate_contexts(required, head_runs, required_apps)
    required_known = (
        required_evidence is not None and required_evidence.authority == "authoritative"
    )
    required_detail = required_evidence.detail if required_evidence else None
    if (
        not identity_stable
        or not required_known
        or any(state != "ok" for state in head_sources.values())
    ):
        head_verdict = "unknown"
    if not pr.base_branch or pr.base_oid is None:
        unverified.append("PR base identity unavailable")
    if required_known is not True:
        unverified.append(required_detail or "required-check contexts are unknown")
    elif not required:
        reasons.append(f"native policy requires no checks on {pr.base_branch or 'main'}")
    for item in context_verdicts:
        if item.verdict == "fail":
            reasons.append(f"required check {item.context!r} failed: {item.detail}")
        elif item.verdict in {"missing", "skipped", "unknown"}:
            reasons.append(f"required check {item.context!r}: {item.verdict} — {item.detail}")
        elif item.verdict == "pending":
            unverified.append(f"required check {item.context!r} is pending: {item.detail}")
    for source, state in head_sources.items():
        if state != "ok":
            unverified.append(f"{source}: {state}")
    if pr.state not in {"OPEN", "MERGED"}:
        reasons.append(f"PR state is {pr.state!r}: closed without merge")
    elif pr.is_draft and not pr.merged:
        reasons.append("PR is a draft")

    if pr.merged:
        if not identity_stable:
            integrated_verdict = "unknown"
            integrated_detail = "PR or native policy identity is unverified during polling"
        if integrated_verdict != "pass":
            reasons.append(
                f"integrated tree {(pr.merge_commit or 'unknown')[:12]} "
                f"sentinel {sentinel_name!r}: "
                f"{integrated_verdict} — {integrated_detail}"
            )
    sentinel_runs = sentinel_evidence.runs if sentinel_evidence else ()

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
        sentinel_name=sentinel_name,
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
            "head_stable": identity_stable,
        },
        verdict=verdict,
        reasons=tuple(reasons),
        unverified=tuple(unverified),
        warnings=tuple(warnings),
        required_evidence=required_evidence,
        head_sources=head_sources,
        sentinel_evidence=sentinel_evidence,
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
            "evidence": asdict(report.required_evidence) if report.required_evidence else None,
        },
        "head_checks": {
            "binding": "exact headRefOid",
            "head": None if pr is None else pr.head,
            "verdict": report.head_verdict,
            "sources": report.head_sources,
            "runs": [
                {
                    "name": item.name,
                    "status": item.status,
                    "conclusion": item.conclusion,
                    "started_at": item.started_at,
                    "url": item.html_url,
                    "app_id": item.app_id,
                    "source": item.source,
                    "source_id": item.source_id,
                    "record_id": item.record_id,
                }
                for item in report.head_runs
                if item.source == "check_run"
            ],
            "statuses": [
                asdict(item) for item in report.head_runs if item.source == "commit_status"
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
                "evidence": asdict(report.sentinel_evidence) if report.sentinel_evidence else None,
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
    authority = report.required_evidence.authority if report.required_evidence else "unknown"
    lines.append(
        f"Required contexts ({authority}): {', '.join(report.required_contexts) or 'unknown'}"
    )
    for item in report.head_checks:
        lines.append(f"  head check {item.context}: {item.verdict} — {item.detail}")
    lines.append(f"Head verdict: {report.head_verdict}")
    integrated = report.integrated_verdict
    if integrated == "not_applicable":
        lines.append(f"Integrated tree ({report.sentinel_name}): n/a — {report.integrated_detail}")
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
