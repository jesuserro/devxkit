"""Multi-repository GitNexus status and explicit refresh over an inventory.

Status is read-only. Refresh runs only when explicitly invoked, only for an
existing index whose metadata ``repoPath`` is the inventory path, on a clean
primary checkout of a named branch (optionally equal to a local upstream ref),
with real drift: commit/branch drift, or native ``gitnexus status`` reporting
a stale analyzer (RUNNER_DRIFT). The per-index preflight must find no holder,
writer, unverifiable evidence or stale recovery sidecar. Repositories are
processed sequentially in a deterministic order. Nothing here signals a
pre-existing process or removes a lock/index file; only a process group this
command started is signalled, and only on timeout.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from ..assets import gitnexus_scripts_root
from .freshness import GitNexusFreshnessReport, build_gitnexus_freshness
from .inventory import RepoEntry, RepoInventory

SCHEMA_VERSION = 1
PREFLIGHT_TIMEOUT_SECONDS = 60.0
DEFAULT_REFRESH_TIMEOUT_SECONDS = 180.0
MAX_REFRESH_TIMEOUT_SECONDS = 1800.0
NATIVE_STATUS_TIMEOUT_SECONDS = 60.0
LOCAL_GIT_TIMEOUT_SECONDS = 10.0
GROUP_GRACE_SECONDS = 5.0
OUTPUT_TAIL_BYTES = 64 * 1024
ANALYZE_ARGS = ("--force", "--skip-agents-md", "--skip-skills")
SAFETY_NOTE = "No process was signalled; no lock or index file was removed."

Outcome = Literal[
    "FRESH",
    "REFRESHED",
    "WOULD_REFRESH",
    "NO_INDEX",
    "MISSING_PATH",
    "NOT_A_REPO",
    "REFUSED_WORKTREE",
    "REFUSED_BRANCH",
    "REFUSED_DIRTY",
    "REFUSED_REPO_PATH",
    "REFUSED_UPSTREAM",
    "BUSY",
    "UNKNOWN",
    "STALE_LOCK",
    "REFRESH_FAILED",
    "REFRESH_UNVERIFIED",
]
OK_OUTCOMES = frozenset({"FRESH", "REFRESHED", "WOULD_REFRESH"})
FAILED_OUTCOMES = frozenset({"REFRESH_FAILED", "REFRESH_UNVERIFIED"})


@dataclass(frozen=True, slots=True)
class IndexPreflight:
    preflight: str  # ok | busy | unknown | sidecar
    index_state: str  # free | busy | unknown
    sidecars: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()

    def payload(self) -> dict[str, Any]:
        return {
            "preflight": self.preflight,
            "index_state": self.index_state,
            "sidecars": list(self.sidecars),
            "reasons": list(self.reasons),
        }


PreflightRunner = Callable[[Path], IndexPreflight]
FreshnessBuilder = Callable[[Path], GitNexusFreshnessReport]


@dataclass(slots=True)
class RepoResult:
    entry: RepoEntry
    outcome: str
    detail: str
    freshness: GitNexusFreshnessReport | None = None
    preflight: IndexPreflight | None = None
    duration_seconds: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def payload(self) -> dict[str, Any]:
        report = self.freshness
        return {
            "name": self.entry.name,
            "path": str(self.entry.path),
            "required_branch": self.entry.branch,
            "outcome": self.outcome,
            "detail": self.detail,
            "status": report.index_state if report else None,
            "reason": report.reason_code if report else None,
            "head": report.head if report else None,
            "indexed_head": report.last_commit if report else None,
            "branch": report.current_branch if report else None,
            "indexed_branch": report.meta_branch if report else None,
            "working_tree_dirty": report.working_tree_dirty if report else None,
            "linked_worktree": report.linked_worktree if report else None,
            "repo_path_matches": report.repo_path_matches if report else None,
            "evidence_scope": report.evidence_scope if report else None,
            "indexed_at": report.indexed_at if report else None,
            "index": self.preflight.payload() if self.preflight else None,
            "duration_seconds": self.duration_seconds,
        }


# ---------------------------------------------------------------- preflight


def parse_preflight(stdout: str) -> IndexPreflight:
    values: dict[str, list[str]] = {}
    for line in stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values.setdefault(key, []).append(value)
    preflight = (values.get("preflight") or ["unknown"])[0]
    if preflight not in {"ok", "busy", "unknown", "sidecar"}:
        preflight = "unknown"
    return IndexPreflight(
        preflight=preflight,
        index_state=(values.get("index_state") or ["unknown"])[0],
        sidecars=tuple(values.get("sidecar", [])),
        reasons=tuple(values.get("reason", [])),
    )


def run_preflight(repo: Path) -> IndexPreflight:
    """Packaged per-index inspection (read-only); failures fail closed."""
    script = gitnexus_scripts_root() / "gnx-index-preflight.sh"
    try:
        completed = subprocess.run(
            ["bash", str(script), str(repo)],
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=PREFLIGHT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return IndexPreflight("unknown", "unknown", (), (f"preflight unavailable: {error}",))
    if completed.returncode != 0:
        return IndexPreflight(
            "unknown", "unknown", (), (f"preflight failed (exit {completed.returncode})",)
        )
    return parse_preflight(completed.stdout)


# ------------------------------------------------------------------- status


def _is_linked_worktree(path: Path) -> bool:
    return (path / ".git").is_file()


def status_one(
    entry: RepoEntry,
    *,
    freshness: FreshnessBuilder = build_gitnexus_freshness,
    preflight: PreflightRunner = run_preflight,
) -> RepoResult:
    if not entry.path.is_dir():
        return RepoResult(entry, "MISSING_PATH", "inventory path does not exist")
    if not (entry.path / ".git").exists():
        return RepoResult(entry, "NOT_A_REPO", "inventory path is not a Git checkout")
    report = freshness(entry.path)
    index = preflight(entry.path) if report.meta_path else None
    return RepoResult(entry, report.index_state, report.reason_detail, report, index)


def build_status_all(
    inventory: RepoInventory,
    entries: Sequence[RepoEntry],
    *,
    generator: str,
    freshness: FreshnessBuilder = build_gitnexus_freshness,
    preflight: PreflightRunner = run_preflight,
) -> dict[str, Any]:
    results = [status_one(e, freshness=freshness, preflight=preflight) for e in entries]
    counts: dict[str, int] = {}
    for result in results:
        counts[result.outcome] = counts.get(result.outcome, 0) + 1
    return {
        "schema_version": SCHEMA_VERSION,
        "generator": generator,
        "inventory": str(inventory.source),
        "read_only": True,
        "repos": [result.payload() for result in results],
        "summary": dict(sorted(counts.items())),
        "refresh_policy": "explicit only: devxkit gitnexus refresh --repo NAME | --all",
        "note": "Freshness is not risk classification (NO EVIDENCE ≠ LOW RISK).",
    }


# ------------------------------------------------------------------ refresh

# Internal decision stages: never surfaced as outcomes.
_NEEDS_NATIVE = "_NEEDS_NATIVE_STATUS"
_NEEDS_PREFLIGHT = "_NEEDS_PREFLIGHT"


@dataclass(frozen=True, slots=True)
class BoundedRun:
    """Result of a command run in its own process group with a deadline.

    ``code`` is None when the leader did not exit before the deadline.
    ``signals`` lists signals sent to *this run's own* group (timeout only).
    ``group_exited`` is False when members of that group were still present
    after the grace period, None when it cannot be determined.
    """

    code: int | None
    output: str
    pgid: int | None = None
    timed_out: bool = False
    signals: tuple[str, ...] = ()
    group_exited: bool | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "pgid": self.pgid,
            "exit_code": self.code,
            "timed_out": self.timed_out,
            "signals_sent_to_own_group": list(self.signals),
            "group_exited": self.group_exited,
        }


@dataclass(frozen=True, slots=True)
class NativeStatus:
    state: str  # up-to-date | stale | unknown
    detail: str
    run: BoundedRun | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "detail": self.detail,
            "run": self.run.payload() if self.run else None,
        }


AnalyzeRunner = Callable[[Path, float], BoundedRun]
NativeStatusRunner = Callable[[Path], NativeStatus]


@dataclass(frozen=True, slots=True)
class RefreshFacts:
    path_exists: bool
    is_repo: bool
    linked_worktree: bool
    indexed_repo_path: str | None = None
    upstream_head: str | None = None
    upstream_error: str | None = None
    native: NativeStatus | None = None
    preflight: IndexPreflight | None = None


def _group_alive(pgid: int) -> bool | None:
    """Signal 0 probe of a process group (no signal is delivered)."""
    killpg = getattr(os, "killpg", None)
    if killpg is None:
        return None
    try:
        killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _wait_group_exit(pgid: int, grace: float) -> bool | None:
    deadline = time.monotonic() + grace
    while True:
        alive = _group_alive(pgid)
        if alive is not True or time.monotonic() >= deadline:
            return None if alive is None else not alive
        time.sleep(0.05)


def _read_tail(handle: Any) -> str:
    handle.flush()
    size = handle.seek(0, os.SEEK_END)
    handle.seek(max(size - OUTPUT_TAIL_BYTES, 0))
    return handle.read().decode("utf-8", "replace")


def _leader_exited_unreaped(pid: int) -> bool:
    """True once the leader exited, observed with WNOWAIT so it stays unreaped."""
    waitid = getattr(os, "waitid", None)
    if waitid is None:
        return False
    try:
        info = waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return True
    return info is not None


def _stop_own_group(process: subprocess.Popen[bytes], pgid: int, grace: float) -> tuple[str, ...]:
    """SIGTERM, grace, SIGKILL to this run's own group while its leader is unreaped.

    An unreaped leader keeps the group id allocated, so these signals can only
    reach processes of the group this command created.
    """
    killpg = getattr(os, "killpg", None)
    if killpg is None:
        with contextlib.suppress(OSError):
            process.kill()
            return ("KILL(leader)",)
        return ()
    sent: list[str] = []
    term = signal.SIGTERM
    kill = getattr(signal, "SIGKILL", signal.SIGTERM)
    with contextlib.suppress(OSError):
        killpg(pgid, term)
        sent.append(term.name)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and not _leader_exited_unreaped(process.pid):
        time.sleep(0.05)
    if kill != term:
        with contextlib.suppress(OSError):
            killpg(pgid, kill)  # no-op for an already exited group (zombie leader)
            sent.append(kill.name)
    return tuple(sent)


def run_bounded(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: float,
    env: dict[str, str] | None = None,
    grace: float | None = None,
) -> BoundedRun:
    """Run ``argv`` as a new session/group with output in a private temp file.

    A file (not a pipe) is used so a descendant that keeps stdout open cannot
    hang the caller. On timeout only this run's own group is signalled, while
    its leader is still unreaped (so the group id cannot have been reused):
    SIGTERM, a grace period, then SIGKILL. No other process is ever signalled.
    """
    grace = GROUP_GRACE_SECONDS if grace is None else grace
    with tempfile.TemporaryFile() as out:
        try:
            process = subprocess.Popen(
                list(argv),
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as error:
            return BoundedRun(127, f"cannot start: {error}")
        pgid = process.pid  # session leader: pgid == pid
        try:
            code: int | None = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            code = None
        if code is not None:
            # Leader exited normally; observe (never signal) remaining members.
            exited = _wait_group_exit(pgid, grace)
            return BoundedRun(code, _read_tail(out), pgid, False, (), exited)

        signals = _stop_own_group(process, pgid, grace)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=grace)  # reap the leader only after signalling
        exited = _wait_group_exit(pgid, grace) if process.returncode is not None else False
        return BoundedRun(None, _read_tail(out), pgid, True, tuple(signals), exited)


def _runtime_lib() -> Path:
    return gitnexus_scripts_root() / "lib" / "gitnexus_runtime.sh"


def run_analyze(repo: Path, timeout: float) -> BoundedRun:
    """Packaged staged full rebuild (``gitnexus_analyze_here --force …``) in ``repo``."""
    env = os.environ.copy()
    env["DEVXKIT_GITNEXUS_ANALYZE_QUIET"] = "1"
    argv = [
        "bash",
        "-c",
        'source "$1"; shift; gitnexus_analyze_here "$@"',
        "devxkit-gitnexus-refresh",
        str(_runtime_lib()),
        *ANALYZE_ARGS,
    ]
    return run_bounded(argv, cwd=repo, timeout=timeout, env=env)


def parse_native_status(output: str) -> tuple[str, str]:
    lines = [line for line in output.splitlines() if line.startswith("Status:")]
    if not lines:
        return "unknown", "native status inconclusive (no Status line)"
    line = lines[-1]
    if "up-to-date" in line:
        return "up-to-date", "native status up-to-date (commit and analyzer identity)"
    if "stale" in line:
        return "stale", "native status stale (analyzer/dependency identity drift)"
    return "unknown", "native status inconclusive"


def run_native_status(repo: Path) -> NativeStatus:
    """Bounded, read-only ``gitnexus status`` through the packaged runtime."""
    argv = [
        "bash",
        "-c",
        'source "$1"; _gnx_with_managed_node status',
        "devxkit-gitnexus-status",
        str(_runtime_lib()),
    ]
    run = run_bounded(argv, cwd=repo, timeout=NATIVE_STATUS_TIMEOUT_SECONDS)
    if run.timed_out:
        return NativeStatus(
            "unknown", f"native status timed out after {NATIVE_STATUS_TIMEOUT_SECONDS:g}s", run
        )
    if run.code != 0:
        return NativeStatus("unknown", f"native status unavailable (exit {run.code})", run)
    state, detail = parse_native_status(run.output)
    return NativeStatus(state, detail, run)


def read_indexed_repo_path(root: Path) -> str | None:
    """``repoPath`` from ``.gitnexus/meta.json``; None when absent or unreadable."""
    try:
        payload = json.loads((root / ".gitnexus" / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = payload.get("repoPath") if isinstance(payload, dict) else None
    return value if isinstance(value, str) and value.strip() else None


def resolve_local_ref(root: Path, ref: str) -> tuple[str | None, str | None]:
    """Resolve a *local* ref to a commit (no fetch). Returns (sha, error)."""
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=LOCAL_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"cannot resolve {ref}: {error}"
    if "ambiguous" in (completed.stderr or ""):
        return None, f"ref {ref} is ambiguous"
    sha = (completed.stdout or "").strip()
    if completed.returncode != 0 or not sha:
        return None, f"local ref {ref} not found (no fetch performed)"
    return sha, None


def _same_path(raw: str, target: Path) -> bool:
    try:
        return Path(raw).expanduser().resolve() == target
    except (OSError, RuntimeError):
        return False


def decide_refresh(
    entry: RepoEntry,
    report: GitNexusFreshnessReport | None,
    facts: RefreshFacts,
) -> tuple[str, str]:
    """Pure, staged refresh decision.

    Returns an internal ``_NEEDS_*`` stage when native status or the
    per-index preflight is required and not yet known; callers fill the fact
    and decide again, so each probe runs only when it can change the outcome.
    """
    if not facts.path_exists:
        return "MISSING_PATH", "inventory path does not exist"
    if not facts.is_repo or report is None:
        return "NOT_A_REPO", "inventory path is not a Git checkout"
    if facts.linked_worktree:
        return "REFUSED_WORKTREE", "linked worktree; refresh the primary checkout only"
    if report.index_state == "MISSING":
        return "NO_INDEX", "no existing index; initial indexing is `devxkit gitnexus analyze`"
    if facts.indexed_repo_path is None:
        return "REFUSED_REPO_PATH", "index metadata has no readable repoPath; fail closed"
    if not _same_path(facts.indexed_repo_path, entry.path):
        return (
            "REFUSED_REPO_PATH",
            f"index metadata repoPath {facts.indexed_repo_path} is not {entry.path}",
        )
    if not report.current_branch:
        return "REFUSED_BRANCH", "detached HEAD; exact branch verification is impossible"
    if entry.branch and report.current_branch != entry.branch:
        return (
            "REFUSED_BRANCH",
            f"inventory requires branch {entry.branch}, current is {report.current_branch}",
        )
    if report.working_tree_dirty is None or report.head is None:
        return "UNKNOWN", report.reason_detail
    if report.working_tree_dirty:
        return "REFUSED_DIRTY", "working tree is dirty; commit or stash before refresh"
    if entry.upstream:
        if facts.upstream_head is None:
            return "REFUSED_UPSTREAM", facts.upstream_error or f"{entry.upstream} unresolved"
        if facts.upstream_head != report.head:
            return (
                "REFUSED_UPSTREAM",
                f"HEAD differs from local {entry.upstream}; synchronize first (no fetch performed)",
            )

    if report.index_state == "CURRENT":
        if facts.native is None:
            return _NEEDS_NATIVE, ""
        if facts.native.state == "up-to-date":
            return "FRESH", "lastCommit matches HEAD and native status is up-to-date"
        if facts.native.state != "stale":
            return "UNKNOWN", f"{facts.native.detail}; no refresh attempted"
        drift = f"RUNNER_DRIFT: {facts.native.detail}"
    elif report.index_state in {"STALE_VS_HEAD", "BRANCH_MISMATCH"}:
        drift = f"{report.index_state}: {report.reason_detail}"
    else:
        return "UNKNOWN", report.reason_detail

    if facts.preflight is None:
        return _NEEDS_PREFLIGHT, ""
    if facts.preflight.preflight == "busy":
        return "BUSY", "index in use (exact holder or repo-scoped writer)"
    if facts.preflight.preflight == "sidecar":
        return (
            "STALE_LOCK",
            f"recovery sidecar without holder ({', '.join(facts.preflight.sidecars)}); "
            "quiesced manual recovery required",
        )
    if facts.preflight.preflight != "ok":
        return "UNKNOWN", "index inspection incomplete"
    return "WOULD_REFRESH", drift


def _tail(text: str, lines: int = 20) -> str:
    return "\n".join(text.rstrip().splitlines()[-lines:])


def _verify_after(
    entry: RepoEntry,
    before: GitNexusFreshnessReport,
    after: GitNexusFreshnessReport,
    run: BoundedRun,
) -> tuple[str, str]:
    """Exact post-refresh verification against the pre-refresh snapshot."""
    if after.head != before.head:
        return "REFRESH_UNVERIFIED", "HEAD changed during refresh"
    if after.current_branch != before.current_branch:
        return "REFRESH_UNVERIFIED", "branch changed during refresh"
    if after.working_tree_dirty is not False:
        return "REFRESH_UNVERIFIED", "checkout changed during refresh"
    if after.last_commit != before.head:
        return "REFRESH_UNVERIFIED", f"indexed commit {after.last_commit} is not HEAD {before.head}"
    if after.meta_branch != before.current_branch:
        return (
            "REFRESH_UNVERIFIED",
            f"indexed branch {after.meta_branch!r} is not {before.current_branch!r}",
        )
    indexed_path = read_indexed_repo_path(entry.path)
    if indexed_path is None or not _same_path(indexed_path, entry.path):
        return "REFRESH_UNVERIFIED", f"indexed repoPath {indexed_path!r} is not {entry.path}"
    if entry.upstream:
        sha, error = resolve_local_ref(entry.path, entry.upstream)
        if sha != before.head:
            return "REFRESH_UNVERIFIED", error or f"local {entry.upstream} moved during refresh"
    if run.group_exited is not True:
        return (
            "REFRESH_UNVERIFIED",
            f"analyzer process group {run.pgid} still present or unverifiable; not signalled",
        )
    return "REFRESHED", "metadata matches HEAD, branch and repoPath"


def refresh_one(
    entry: RepoEntry,
    *,
    dry_run: bool,
    timeout: float,
    freshness: FreshnessBuilder = build_gitnexus_freshness,
    preflight: PreflightRunner = run_preflight,
    native_status: NativeStatusRunner = run_native_status,
    analyze: AnalyzeRunner = run_analyze,
    clock: Callable[[], float] = time.monotonic,
) -> RepoResult:
    path_exists = entry.path.is_dir()
    is_repo = path_exists and (entry.path / ".git").exists()
    report = freshness(entry.path) if is_repo else None
    upstream_head, upstream_error = (
        resolve_local_ref(entry.path, entry.upstream)
        if is_repo and entry.upstream
        else (None, None)
    )
    facts = RefreshFacts(
        path_exists=path_exists,
        is_repo=is_repo,
        linked_worktree=is_repo and _is_linked_worktree(entry.path),
        indexed_repo_path=read_indexed_repo_path(entry.path) if is_repo else None,
        upstream_head=upstream_head,
        upstream_error=upstream_error,
    )
    while True:
        outcome, detail = decide_refresh(entry, report, facts)
        if outcome == _NEEDS_NATIVE:
            facts = replace(facts, native=native_status(entry.path))
        elif outcome == _NEEDS_PREFLIGHT:
            facts = replace(facts, preflight=preflight(entry.path))
        else:
            break

    result = RepoResult(entry, outcome, detail, report, facts.preflight)
    result.extra.update(
        {
            "required_upstream": entry.upstream,
            "indexed_repo_path": facts.indexed_repo_path,
            "native_status": facts.native.payload() if facts.native else None,
        }
    )
    if outcome == "WOULD_REFRESH":
        result.extra["drift"] = detail.split(":", 1)[0]
    if outcome != "WOULD_REFRESH" or dry_run or report is None:
        return result

    started = clock()
    run = analyze(entry.path, timeout)
    result.duration_seconds = round(clock() - started, 1)
    result.extra["analyzer"] = run.payload()
    if run.timed_out:
        result.outcome = "REFRESH_FAILED"
        exited = {True: "exited", False: "still present", None: "unverifiable"}[run.group_exited]
        result.detail = (
            f"analyzer timed out after {timeout:g}s; sent {'/'.join(run.signals) or 'no signal'} "
            f"to its own process group {run.pgid} only (group {exited}); "
            "index state must be re-inspected"
        )
        result.extra["output_tail"] = _tail(run.output)
        return result
    if run.code != 0:
        result.outcome = "REFRESH_FAILED"
        result.detail = f"analyzer exit {run.code}; no deletion or retry"
        result.extra["output_tail"] = _tail(run.output)
        return result

    after = freshness(entry.path)
    result.freshness = after
    result.outcome, result.detail = _verify_after(entry, report, after, run)
    return result


def refresh_exit_code(results: Sequence[RepoResult]) -> int:
    """0 all fresh/refreshed, 1 any refresh failure, 3 any refusal/blocked."""
    outcomes = {result.outcome for result in results}
    if outcomes & FAILED_OUTCOMES:
        return 1
    if outcomes - OK_OUTCOMES:
        return 3
    return 0


def safety_statement(results: Sequence[RepoResult]) -> str:
    signalled = [
        r.extra["analyzer"]["pgid"]
        for r in results
        if r.extra.get("analyzer", {}).get("signals_sent_to_own_group")
    ]
    if not signalled:
        return SAFETY_NOTE
    groups = ", ".join(str(pgid) for pgid in signalled)
    return (
        f"Timeout: only the analyzer process group(s) started by this command were signalled "
        f"({groups}); no pre-existing process was signalled; no lock or index file was removed."
    )


def build_refresh(
    inventory: RepoInventory,
    entries: Sequence[RepoEntry],
    *,
    generator: str,
    dry_run: bool,
    timeout: float,
    freshness: FreshnessBuilder = build_gitnexus_freshness,
    preflight: PreflightRunner = run_preflight,
    native_status: NativeStatusRunner = run_native_status,
    analyze: AnalyzeRunner = run_analyze,
) -> tuple[dict[str, Any], int]:
    results = [
        refresh_one(
            entry,
            dry_run=dry_run,
            timeout=timeout,
            freshness=freshness,
            preflight=preflight,
            native_status=native_status,
            analyze=analyze,
        )
        for entry in entries
    ]
    counts: dict[str, int] = {}
    repos: list[dict[str, Any]] = []
    for result in results:
        counts[result.outcome] = counts.get(result.outcome, 0) + 1
        repos.append({**result.payload(), **result.extra})
    code = refresh_exit_code(results)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generator": generator,
        "inventory": str(inventory.source),
        "dry_run": dry_run,
        "timeout_seconds": timeout,
        "repos": repos,
        "summary": dict(sorted(counts.items())),
        "exit_code": code,
        "safety": safety_statement(results),
    }
    return payload, code


# ---------------------------------------------------------------- rendering


def _short(value: object) -> str:
    text = value if isinstance(value, str) and value else "-"
    return text[:12]


def render_status_all(payload: dict[str, Any]) -> str:
    lines = [
        "GitNexus status (read-only, explicit inventory)",
        f"Inventory: {payload['inventory']}",
        "",
        f"{'NAME':<20} {'STATUS':<17} {'INDEX':<8} {'BRANCH':<16} {'HEAD':<12} {'INDEXED':<12}",
    ]
    for repo in payload["repos"]:
        index = repo["index"]["preflight"] if repo["index"] else "-"
        lines.append(
            f"{repo['name']:<20} {repo['outcome']:<17} {index:<8} "
            f"{_short(repo['branch']):<16} {_short(repo['head']):<12} "
            f"{_short(repo['indexed_head']):<12}"
        )
    lines.extend(
        [
            "",
            "Evidence scope: "
            + ", ".join(
                f"{repo['name']}={repo['evidence_scope'] or 'unverified'}"
                for repo in payload["repos"]
            ),
            "Summary: " + ", ".join(f"{k}={v}" for k, v in payload["summary"].items()),
            "Refresh: explicit only (devxkit gitnexus refresh --repo NAME | --all); "
            "status never analyzes.",
            "",
        ]
    )
    return "\n".join(line.rstrip() for line in lines)


def render_refresh(payload: dict[str, Any]) -> str:
    mode = "dry run" if payload["dry_run"] else "explicit"
    lines = [
        f"GitNexus refresh ({mode}, sequential, per-index preflight)",
        f"Inventory: {payload['inventory']}",
        "",
    ]
    for repo in payload["repos"]:
        took = f" ({repo['duration_seconds']}s)" if repo.get("duration_seconds") is not None else ""
        lines.append(f"{repo['name']:<20} {repo['outcome']:<18} {repo['detail']}{took}")
        if repo["outcome"] in {"BUSY", "UNKNOWN", "STALE_LOCK"} and repo["index"]:
            lines.extend(f"{'':<20}   - {reason}" for reason in repo["index"]["reasons"])
        if repo.get("output_tail"):
            lines.extend(f"{'':<20}   | {line}" for line in repo["output_tail"].splitlines())
    lines.extend(
        [
            "",
            "Summary: " + ", ".join(f"{k}={v}" for k, v in payload["summary"].items()),
            payload["safety"],
            "",
        ]
    )
    return "\n".join(line.rstrip() for line in lines)
