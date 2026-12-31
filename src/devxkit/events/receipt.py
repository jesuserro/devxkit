"""Native producer for owner-only worker completion receipts.

The producer writes one schema-1 ready/blocked receipt. It validates the
published file with the existing ledger parser before publication, never
infers result or HEAD from logs, and never talks to the event ledger or the
network.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from devxkit.tasks.models import REPO_RE

from . import sources
from .models import Event
from .runner import git_root

_NOTICE_RESULTS = ("ready", "blocked")
_POSITIVE_TASK = re.compile(r"[1-9][0-9]*")


class ReceiptRefusal(RuntimeError):
    """The receipt was not published; the destination was left unchanged."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def utc_now() -> str:
    """UTC timestamp in the compact ``...Z`` form used by receipts."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_receipt(
    cwd: Path,
    *,
    receipt: Path,
    repo: str,
    task: str,
    worker: str,
    run_id: str,
    base: str,
    head: str,
    result: str,
    summary: str,
    next_decision: str,
    now: str | None = None,
) -> dict[str, Any]:
    """Validate explicit fields, publish one owner-only receipt, return a report.

    ``task`` is the exact CLI text: only a canonical positive integer is
    accepted. HEAD and result are taken only from the caller. The destination
    must be a new path in an owner-only directory outside the worktree.
    """
    root = git_root(cwd)
    if root is None:
        raise ReceiptRefusal(["not_inside_worktree: write-receipt is worktree-scoped"])
    payload = _payload(
        repo=repo,
        task=task,
        worker=worker,
        run_id=run_id,
        base=base,
        head=head,
        result=result,
        summary=summary,
        next_decision=next_decision,
        completed_at=now or utc_now(),
    )
    data = (json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    if len(data) > sources.RECEIPT_MAX_BYTES:
        raise ReceiptRefusal(
            [f"receipt_too_large: serialized receipt exceeds {sources.RECEIPT_MAX_BYTES} bytes"]
        )
    destination = _absolute_destination(receipt)
    parent = _require_attempt_directory(destination, root)
    _refuse_existing(destination)
    published = _publish(parent, destination, data)
    return {
        "schema_version": 1,
        "kind": "write_receipt",
        "result": "written",
        "receipt": str(published),
        "repo": payload["repo"],
        "task": payload["task"],
        "worker": payload["worker"],
        "run_id": payload["run_id"],
        "base": payload["base"],
        "head": payload["head"],
        "outcome": payload["result"],
        "completed_at": payload["completed_at"],
        "bytes": len(data),
        "ledger": "untouched",
        "network": False,
    }


def _payload(
    *,
    repo: str,
    task: str,
    worker: str,
    run_id: str,
    base: str,
    head: str,
    result: str,
    summary: str,
    next_decision: str,
    completed_at: str,
) -> dict[str, Any]:
    reasons: list[str] = []
    if not REPO_RE.fullmatch(repo):
        reasons.append("invalid_repo: repository must be OWNER/REPO")
    if not _POSITIVE_TASK.fullmatch(task):
        reasons.append("invalid_task: task must be a positive integer")
        task_number = 0
    else:
        task_number = int(task)
    if not sources._WORKER_RE.fullmatch(worker):
        reasons.append("invalid_worker: worker identity is invalid")
    if not run_id or len(run_id) > 100:
        reasons.append("invalid_run_id: run_id must contain 1 to 100 characters")
    if not sources._FULL_SHA.fullmatch(base):
        reasons.append("invalid_base: base must be a full 40-hex SHA")
    if not sources._FULL_SHA.fullmatch(head):
        reasons.append("invalid_head: head must be a full 40-hex SHA")
    if result not in _NOTICE_RESULTS:
        reasons.append("invalid_result: result must be ready or blocked")
    if not summary.strip() or len(summary) > sources.STRING_CAP:
        reasons.append(
            "invalid_summary: summary must be a nonempty string of at most "
            f"{sources.STRING_CAP} characters"
        )
    if not next_decision.strip() or len(next_decision) > sources.STRING_CAP:
        reasons.append(
            "invalid_next_decision: next_decision must be a nonempty string of at most "
            f"{sources.STRING_CAP} characters"
        )
    if not completed_at or len(completed_at) > 40:
        reasons.append("invalid_completed_at: completed_at is invalid")
    if reasons:
        raise ReceiptRefusal(reasons)
    return {
        "schema_version": 1,
        "repo": repo,
        "task": task_number,
        "worker": worker,
        "run_id": run_id,
        "base": base,
        "head": head,
        "result": result,
        "completed_at": completed_at,
        "summary": summary,
        "next_decision": next_decision,
    }


def _absolute_destination(path: Path) -> Path:
    raw = path if path.is_absolute() else Path.cwd() / path
    if ".." in raw.parts:
        raise ReceiptRefusal(["unsafe_path: receipt path must not contain .."])
    destination = Path(os.path.normpath(raw))
    if destination.name in {"", ".", ".."}:
        raise ReceiptRefusal(["unsafe_path: receipt path must name a file"])
    return destination


def _require_attempt_directory(destination: Path, root: Path) -> Path:
    parent = destination.parent
    _refuse_symlink_components(parent)
    try:
        info = os.lstat(parent)
    except OSError as error:
        raise ReceiptRefusal(
            [f"attempt_dir_missing: cannot inspect attempt directory ({error.strerror or error})"]
        ) from None
    if not stat.S_ISDIR(info.st_mode):
        raise ReceiptRefusal(["attempt_dir_unsafe: attempt path is not a real directory"])
    if info.st_uid != os.getuid():
        raise ReceiptRefusal(
            ["attempt_dir_unsafe: attempt directory is not owned by the current user"]
        )
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise ReceiptRefusal(["attempt_dir_unsafe: attempt directory must be mode 0700"])
    resolved_parent = parent.resolve()
    resolved_root = root.resolve()
    if resolved_parent == resolved_root or resolved_root in resolved_parent.parents:
        raise ReceiptRefusal(["attempt_dir_unsafe: receipt must live outside the worktree"])
    return parent


def _refuse_symlink_components(path: Path) -> None:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            raise ReceiptRefusal([f"unsafe_path: missing path component {current.name}"]) from None
        except OSError as error:
            raise ReceiptRefusal(
                [f"unsafe_path: cannot inspect {current.name} ({error.strerror or error})"]
            ) from None
        if stat.S_ISLNK(info.st_mode):
            raise ReceiptRefusal(["unsafe_path: receipt path must not include a symlink"])


def _refuse_existing(destination: Path) -> None:
    try:
        info = os.lstat(destination)
    except FileNotFoundError:
        return
    except OSError as error:
        raise ReceiptRefusal(
            [f"unsafe_path: cannot inspect receipt path ({error.strerror or error})"]
        ) from None
    if stat.S_ISLNK(info.st_mode):
        raise ReceiptRefusal(["unsafe_path: receipt path is a symlink"])
    raise ReceiptRefusal(["receipt_exists: refusing to overwrite an existing receipt"])


def _publish(parent: Path, destination: Path, data: bytes) -> Path:
    temp = parent / f".{destination.name}.{os.getpid()}.{time.monotonic_ns()}.tmp"
    published = False
    old_umask = os.umask(0o077)
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        raise ReceiptRefusal(
            [f"temp_create_failed: cannot create temporary receipt ({error.strerror or error})"]
        ) from None
    finally:
        os.umask(old_umask)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        parsed = sources.parse_receipt(temp)
        if not isinstance(parsed, Event):
            raise ReceiptRefusal([f"malformed_receipt: {parsed}"])
        try:
            os.link(temp, destination, follow_symlinks=False)
        except FileExistsError:
            raise ReceiptRefusal(
                ["receipt_exists: refusing to overwrite an existing receipt"]
            ) from None
        except OSError as error:
            raise ReceiptRefusal(
                [f"publish_failed: cannot publish receipt ({error.strerror or error})"]
            ) from None
        published = True
        temp.unlink()
        dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        confirmed = sources.parse_receipt(destination)
        if not isinstance(confirmed, Event):
            destination.unlink(missing_ok=True)
            published = False
            raise ReceiptRefusal([f"malformed_receipt: {confirmed}"])
        return destination
    except BaseException:
        _cleanup(temp)
        if published:
            destination.unlink(missing_ok=True)
        raise


def _cleanup(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        return
