"""Private owner-only worktree reservation: claim, handoff and status.

One reservation file per ``(canonical worktree, repository)`` is the single
writer lock. It is written atomically (temp file + fsync + rename) under an
exclusive ``flock`` so concurrent attempts serialize and exactly one wins.
Claim and handoff default to dry-run; ``confirm=True`` is the only write path.
Nothing here launches, signals or stops a process, and a self-reported
receipt is recorded as evidence only — never as authority to transfer.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import time
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from devxkit.agent.observability import ProcFS
from devxkit.ci.runner import _git_env
from devxkit.events.runner import origin_repo
from devxkit.events.sources import _parse_receipt

from . import procs
from .policy import RoutingPolicy

RESERVATION_SCHEMA_VERSION = 1
MAX_HISTORY = 50
MAX_RECORD_BYTES = 256 * 1024
LOCK_WAIT_SECONDS = 5.0
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_WORKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
EFFECTS = (
    "records an owner-only reservation only; launches, signals and stops no process, "
    "makes no model call and never resets, stashes or edits the worktree"
)


class Refusal(Exception):
    """Operation refused with explicit reason codes. ``hold`` means unknown, not refused."""

    def __init__(self, reasons: list[str], *, hold: bool = False, detail: dict | None = None):
        super().__init__("; ".join(reasons))
        self.reasons = reasons
        self.hold = hold
        self.detail = detail or {}


def default_state_base() -> Path:
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state and Path(state).is_absolute() else Path.home() / ".local" / "state"
    return base / "devxkit" / "routing"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ----------------------------------------------------------------------- git


def _git(root: Path, *args: str) -> tuple[int, str]:
    try:
        done = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            check=False,
            capture_output=True,
            text=True,
            env=_git_env(),
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""
    return done.returncode, done.stdout


def worktree_identity(path: Path) -> dict[str, Any]:
    """Exact checkout identity; refuses anything that is not a worktree root."""
    try:
        real = path.resolve(strict=True)
    except OSError:
        raise Refusal(["worktree_not_found"]) from None
    code, top = _git(real, "rev-parse", "--show-toplevel")
    if code != 0 or Path(top.strip()).resolve() != real:
        raise Refusal(["not_a_worktree_root"])
    code, common = _git(real, "rev-parse", "--path-format=absolute", "--git-common-dir")
    code_head, head = _git(real, "rev-parse", "HEAD")
    if code != 0 or code_head != 0 or not _FULL_SHA.fullmatch(head.strip()):
        raise Refusal(["head_unreadable"])
    _code, branch = _git(real, "symbolic-ref", "-q", "--short", "HEAD")
    code_status, status = _git(real, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if code_status != 0:
        raise Refusal(["status_unreadable"])
    _code, numstat = _git(real, "diff", "HEAD", "--numstat")
    entries = [entry for entry in status.split("\0") if entry]
    common_dir = str(Path(common.strip()).resolve())
    return {
        "path": str(real),
        "common_dir": common_dir,
        "repo": origin_repo(real),
        "head": head.strip(),
        "branch": branch.strip() or None,
        "dirty": bool(entries),
        "dirty_count": len(entries),
        "dirty_entries": entries[:50],
        "status_digest": hashlib.sha256(status.encode()).hexdigest(),
        "diff_digest": hashlib.sha256(numstat.encode()).hexdigest(),
        "key": hashlib.sha256(f"{real}\0{common_dir}".encode()).hexdigest()[:32],
    }


# --------------------------------------------------------------------- store


def _require_private_dir(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Refusal(["state_dir_unsafe"])


def _private_dirs(base: Path, key: str) -> Path:
    base = base.expanduser().absolute()
    for path in (base, base / key):
        with contextlib.suppress(FileExistsError):
            if not path.parent.exists():
                path.parent.mkdir(mode=0o700, parents=True)
            path.mkdir(mode=0o700)
        _require_private_dir(path)
    return base / key


def refuse_state_in_worktree(base: Path, worktree: str) -> None:
    resolved = base.expanduser().absolute().resolve()
    root = Path(worktree)
    if resolved == root or root in resolved.parents:
        raise Refusal(["state_dir_inside_worktree"])


def read_reservation(base: Path, key: str) -> dict[str, Any] | None:
    """Read-only load; creates nothing. Unsafe or unreadable state is a refusal."""
    path = base.expanduser().absolute() / key / "reservation.json"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        raise Refusal(["reservation_unreadable"], hold=True) from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Refusal(["reservation_file_unsafe"], hold=True)
        if info.st_size > MAX_RECORD_BYTES:
            raise Refusal(["reservation_oversize"], hold=True)
        try:
            record = json.loads(handle.read())
        except ValueError:
            raise Refusal(["reservation_malformed"], hold=True) from None
    if not isinstance(record, dict) or record.get("schema_version") != RESERVATION_SCHEMA_VERSION:
        raise Refusal(["reservation_schema_unsupported"], hold=True)
    return record


@contextlib.contextmanager
def locked(base: Path, key: str) -> Generator[Path, None, None]:
    """Exclusive transaction on one worktree key; bounded wait, no stale-lock removal."""
    directory = _private_dirs(base, key)
    old = os.umask(0o077)
    try:
        fd = os.open(directory / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    finally:
        os.umask(old)
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise Refusal(["reservation_locked_by_another_attempt"]) from None
                time.sleep(0.02)
        yield directory
    finally:
        os.close(fd)


def _write_atomic(directory: Path, record: dict[str, Any]) -> None:
    temp = directory / f".reservation.{os.getpid()}.tmp"
    old = os.umask(0o077)
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    finally:
        os.umask(old)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(record, indent=2, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(directory / "reservation.json")
    dir_fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


# ------------------------------------------------------------------ requests


def _validate_worker(worker: str, task: int, expected_head: str | None) -> list[str]:
    reasons = []
    if not _WORKER_RE.fullmatch(worker):
        reasons.append("invalid_worker_identity")
    if task < 1:
        reasons.append("invalid_task")
    if expected_head is None or not _FULL_SHA.fullmatch(expected_head):
        reasons.append("expected_head_must_be_full_sha")
    return reasons


def _owner(
    worker: str, provider: str, model: str, identity: dict[str, Any], dirty: dict[str, Any]
) -> dict[str, Any]:
    return {
        "worker": worker,
        "provider": provider,
        "model": model,
        "process": identity,
        "since": _now(),
        "worktree_at_start": dirty,
    }


def _dirty_summary(wt: dict[str, Any]) -> dict[str, Any]:
    return {
        "head": wt["head"],
        "branch": wt["branch"],
        "dirty": wt["dirty"],
        "dirty_count": wt["dirty_count"],
        "dirty_entries": wt["dirty_entries"],
        "status_digest": wt["status_digest"],
        "diff_digest": wt["diff_digest"],
    }


def _allowed(policy: RoutingPolicy, provider: str, model: str) -> list[str]:
    declared = [c for c in policy.candidates if c.provider == provider and c.model == model]
    return [] if declared else ["provider_model_not_in_policy"]


def _common_checks(
    procfs: ProcFS,
    wt: dict[str, Any],
    policy: RoutingPolicy,
    *,
    worker: str,
    provider: str,
    model: str,
    pid: int,
    task: int,
    expected_head: str | None,
) -> tuple[dict[str, Any] | None, list[str]]:
    reasons = _validate_worker(worker, task, expected_head)
    reasons += _allowed(policy, provider, model)
    if expected_head and wt["head"] != expected_head:
        reasons.append("head_mismatch")
    identity, why = procs.verify_claimant(procfs, pid, wt["path"], provider)
    reasons += why
    if identity is not None:
        others = procs.agent_processes_in(procfs, wt["path"], exempt_pid=pid)
        if others:
            reasons.append("other_agent_process_in_worktree")
    return identity, reasons


def _result(outcome: str, action: str, confirm: bool, wrote: bool, **extra: Any) -> dict[str, Any]:
    return {
        "schema_version": RESERVATION_SCHEMA_VERSION,
        "action": action,
        "outcome": outcome,
        "dry_run": not confirm,
        "wrote": wrote,
        "effects": EFFECTS,
        **extra,
    }


def claim(
    worktree: Path,
    base: Path,
    policy: RoutingPolicy,
    procfs: ProcFS,
    *,
    task: int,
    worker: str,
    provider: str,
    model: str,
    pid: int,
    expected_head: str | None,
    confirm: bool,
) -> dict[str, Any]:
    wt = worktree_identity(worktree)
    refuse_state_in_worktree(base, wt["path"])
    existing = read_reservation(base, wt["key"])
    if existing is not None:
        return _claim_against_existing(existing, wt, procfs, confirm, task, worker, provider, pid)
    identity, reasons = _common_checks(
        procfs,
        wt,
        policy,
        worker=worker,
        provider=provider,
        model=model,
        pid=pid,
        task=task,
        expected_head=expected_head,
    )
    if reasons or identity is None:
        raise Refusal(reasons, detail={"worktree": _dirty_summary(wt)})
    reservation_id = _reservation_id(wt, task, worker)

    def build() -> dict[str, Any]:
        return {
            "schema_version": RESERVATION_SCHEMA_VERSION,
            "kind": "devxkit-route-reservation",
            "reservation_id": reservation_id,
            "revision": 1,
            "worktree": wt["path"],
            "repo": {"common_dir": wt["common_dir"], "slug": wt["repo"]},
            "task": task,
            "claimed_head": wt["head"],
            "branch": wt["branch"],
            "owner": _owner(worker, provider, model, identity, _dirty_summary(wt)),
            "history": [{"type": "claim", "at": _now(), "worker": worker, "head": wt["head"]}],
            "note": "self-managed reservation; not task PASS and not proof of completion",
        }

    if not confirm:
        return _result("ok", "claim", False, False, would_record=build(), replay=False)
    with locked(base, wt["key"]) as directory:
        existing = read_reservation(base, wt["key"])
        if existing is not None:
            return _claim_against_existing(
                existing, wt, procfs, confirm, task, worker, provider, pid
            )
        record = build()
        _write_atomic(directory, record)
    return _result("ok", "claim", True, True, reservation=_summary(record), replay=False)


def _reservation_id(wt: dict[str, Any], task: int, worker: str) -> str:
    raw = f"{wt['path']}\0{wt['common_dir']}\0{task}\0{wt['head']}\0{worker}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def _claim_against_existing(
    existing: dict[str, Any],
    wt: dict[str, Any],
    procfs: ProcFS,
    confirm: bool,
    task: int,
    worker: str,
    provider: str,
    pid: int,
) -> dict[str, Any]:
    """An existing reservation never yields a second writer; an exact replay is a no-op."""
    owner = existing["owner"]
    same = (
        existing["task"] == task
        and owner["worker"] == worker
        and owner["provider"] == provider
        and owner["process"]["pid"] == pid
    )
    if same:
        verdict = procs.verify_recorded(procfs, owner["process"], wt["path"])
        if verdict["verdict"] == "present" and verdict["kind"] == "match":
            return _result(
                "ok",
                "claim",
                confirm,
                False,
                replay=True,
                reservation=_summary(existing),
            )
    raise Refusal(["worktree_already_reserved"], detail={"reservation": _summary(existing)})


def _summary(record: dict[str, Any]) -> dict[str, Any]:
    owner = record["owner"]
    return {
        "reservation_id": record["reservation_id"],
        "revision": record["revision"],
        "task": record["task"],
        "claimed_head": record["claimed_head"],
        "worker": owner["worker"],
        "provider": owner["provider"],
        "model": owner["model"],
        "process": {k: owner["process"][k] for k in ("pid", "starttime", "provider")},
        "handoffs": sum(1 for h in record["history"] if h["type"] == "handoff"),
    }


def _receipt_evidence(path: Path | None, record: dict[str, Any]) -> dict[str, Any] | None:
    """Parse a previous-owner receipt (events semantics); evidence only, never authority."""
    if path is None:
        return None
    parsed = _parse_receipt(path)
    if isinstance(parsed, str):
        return {"accepted": False, "problem": parsed}
    evidence = parsed.evidence
    matches = (
        evidence["worker"] == record["owner"]["worker"]
        and evidence["task"] == record["task"]
        and (not record["repo"]["slug"] or evidence["repo"] == str(record["repo"]["slug"]).lower())
    )
    return {
        "accepted": True,
        "matches_reservation": matches,
        "result": evidence["result"],
        "head": evidence["head"],
        "authority": "none: a receipt is a self-report and never permits a transfer",
    }


def handoff(
    worktree: Path,
    base: Path,
    policy: RoutingPolicy,
    procfs: ProcFS,
    *,
    to_worker: str,
    to_provider: str,
    to_model: str,
    to_pid: int,
    expected_head: str | None,
    allow_dirty: bool,
    previous_receipt: Path | None,
    confirm: bool,
) -> dict[str, Any]:
    wt = worktree_identity(worktree)
    refuse_state_in_worktree(base, wt["path"])
    current = read_reservation(base, wt["key"])
    if current is None:
        raise Refusal(["no_reservation_to_hand_off"], detail={"worktree": _dirty_summary(wt)})
    previous = verify_previous(procfs, current, wt)
    if previous["verdict"] == "unknown":
        raise Refusal(["previous_process_unknown"], hold=True, detail={"previous": previous})
    if previous["verdict"] == "present":
        raise Refusal(["previous_writer_present"], detail={"previous": previous})
    identity, reasons = _common_checks(
        procfs,
        wt,
        policy,
        worker=to_worker,
        provider=to_provider,
        model=to_model,
        pid=to_pid,
        task=current["task"],
        expected_head=expected_head,
    )
    if identity is not None and identity == current["owner"]["process"]:
        reasons.append("handoff_to_same_process")
    if wt["dirty"] and not allow_dirty:
        reasons.append("dirty_worktree_requires_explicit_allow")
    if reasons or identity is None:
        raise Refusal(reasons, detail={"previous": previous, "worktree": _dirty_summary(wt)})
    receipt = _receipt_evidence(previous_receipt, current)
    entry = {
        "type": "handoff",
        "at": _now(),
        "from_worker": current["owner"]["worker"],
        "to_worker": to_worker,
        "head": wt["head"],
        "previous_process_verdict": previous["kind"],
        "worktree": _dirty_summary(wt),
        "previous_receipt": receipt,
    }
    updated = {
        **current,
        "revision": current["revision"] + 1,
        "owner": _owner(to_worker, to_provider, to_model, identity, _dirty_summary(wt)),
        "history": [*current["history"], entry][-MAX_HISTORY:],
    }
    if not confirm:
        return _result("ok", "handoff", False, False, previous=previous, would_record=entry)
    with locked(base, wt["key"]) as directory:
        again = read_reservation(base, wt["key"])
        if again is None or again["revision"] != current["revision"]:
            raise Refusal(["reservation_changed_during_handoff"])
        _write_atomic(directory, updated)
    return _result(
        "ok", "handoff", True, True, previous=previous, reservation=_summary(updated), handoff=entry
    )


def verify_previous(procfs: ProcFS, record: dict[str, Any], wt: dict[str, Any]) -> dict[str, Any]:
    return procs.verify_recorded(procfs, record["owner"]["process"], wt["path"])


def status(worktree: Path, base: Path, procfs: ProcFS) -> dict[str, Any]:
    """Read-only: durable reservation plus current process evidence (creates nothing)."""
    wt = worktree_identity(worktree)
    try:
        record = read_reservation(base, wt["key"])
        problem = None
    except Refusal as refusal:
        record, problem = None, refusal.reasons
    out: dict[str, Any] = {
        "schema_version": RESERVATION_SCHEMA_VERSION,
        "worktree": _dirty_summary(wt) | {"path": wt["path"], "repo": wt["repo"]},
        "reservation": None,
        "problem": problem,
        "agent_processes_in_worktree": procs.agent_processes_in(procfs, wt["path"]),
        "effects": "read-only: no writes, no launch, no signal",
    }
    if record is not None:
        out["reservation"] = _summary(record)
        out["owner_process"] = procs.verify_recorded(procfs, record["owner"]["process"], wt["path"])
        out["head_drift"] = record["history"][-1].get("head") != wt["head"]
        out["history"] = record["history"][-10:]
        out["note"] = record["note"]
    return out
