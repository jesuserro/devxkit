"""Shared GitNexus index freshness (read-only; not risk classification)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

GitRunner = Callable[..., Any]

GitNexusIndexState = Literal[
    "CURRENT",
    "POTENTIALLY_STALE",
    "STALE_VS_HEAD",
    "BRANCH_MISMATCH",
    "MISSING",
    "UNKNOWN",
]

ReasonCode = Literal[
    "missing_meta",
    "unable_to_compare",
    "invalid_meta",
    "unable_to_inspect_working_tree",
    "last_commit_differs",
    "branch_mismatch",
    "working_tree_dirty",
    "current",
]

STATUS_GENERATOR = "devxkit gitnexus status"
STATUS_SCHEMA_VERSION = 1
REFRESH_HINT = (
    "Human approval required for gnx-analyze-here / devxkit gitnexus analyze; "
    "status never refreshes."
)
STATUS_ENTRYPOINT = "devxkit gitnexus status"


@dataclass(frozen=True, slots=True)
class GitNexusFreshnessReport:
    """Canonical freshness snapshot for status and inventory consumers."""

    index_state: GitNexusIndexState
    reason_code: ReasonCode
    reason_detail: str
    meta_path: str | None
    last_commit: str | None
    head: str | None
    meta_branch: str | None
    current_branch: str | None
    working_tree_dirty: bool | None
    indexed_at: str | None
    root: str


def classify_gitnexus_freshness(
    *,
    meta_exists: bool,
    last_commit: str | None,
    head: str | None,
    meta_branch: str | None,
    current_branch: str | None,
    working_tree_dirty: bool | None,
) -> tuple[GitNexusIndexState, ReasonCode, str]:
    """Classify index freshness without risk inference.

    Precedence:
    MISSING → UNKNOWN → STALE_VS_HEAD → BRANCH_MISMATCH → POTENTIALLY_STALE → CURRENT
    """
    if not meta_exists:
        return "MISSING", "missing_meta", "no .gitnexus/meta.json"
    if not last_commit or not head:
        return "UNKNOWN", "unable_to_compare", "unable to compare lastCommit with HEAD"
    if last_commit != head:
        return "STALE_VS_HEAD", "last_commit_differs", "lastCommit differs from HEAD"

    meta_b = (meta_branch or "").strip()
    current_b = (current_branch or "").strip()
    if meta_b and not current_b:
        return (
            "BRANCH_MISMATCH",
            "branch_mismatch",
            f"meta.branch ({meta_b}) set but current branch is empty (detached HEAD?)",
        )
    if meta_b and current_b and meta_b != current_b:
        return (
            "BRANCH_MISMATCH",
            "branch_mismatch",
            f"meta.branch ({meta_b}) differs from current branch ({current_b})",
        )
    if working_tree_dirty is None:
        return (
            "UNKNOWN",
            "unable_to_inspect_working_tree",
            "unable to inspect working tree cleanliness",
        )
    if working_tree_dirty:
        return (
            "POTENTIALLY_STALE",
            "working_tree_dirty",
            "working tree differs from indexed HEAD (symbols may be incomplete)",
        )
    return (
        "CURRENT",
        "current",
        "lastCommit matches HEAD, branch compatible, working tree clean",
    )


def build_gitnexus_freshness(
    root: Path,
    *,
    git_run: GitRunner | None = None,
) -> GitNexusFreshnessReport:
    """Read local meta + Git state and build a freshness report (no network/analyze)."""
    resolved = root.expanduser().resolve()
    meta_path = resolved / ".gitnexus" / "meta.json"
    head = _git_stdout(["rev-parse", "HEAD"], resolved, git_run=git_run)
    current_branch = _git_stdout(["branch", "--show-current"], resolved, git_run=git_run)
    dirty = _git_working_tree_dirty(resolved, git_run=git_run)

    last_commit: str | None = None
    meta_branch: str | None = None
    indexed_at: str | None = None
    meta_exists = meta_path.is_file()
    meta_path_str: str | None = str(meta_path) if meta_exists else None

    if meta_exists:
        try:
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state, code, _detail = classify_gitnexus_freshness(
                meta_exists=True,
                last_commit=None,
                head=head,
                meta_branch=None,
                current_branch=current_branch,
                working_tree_dirty=dirty,
            )
            return GitNexusFreshnessReport(
                index_state=state if state != "UNKNOWN" else "UNKNOWN",
                reason_code="invalid_meta",
                reason_detail="meta.json unreadable or invalid JSON",
                meta_path=meta_path_str,
                last_commit=None,
                head=head,
                meta_branch=None,
                current_branch=current_branch,
                working_tree_dirty=dirty,
                indexed_at=None,
                root=str(resolved),
            )
        if not isinstance(payload, dict):
            return GitNexusFreshnessReport(
                index_state="UNKNOWN",
                reason_code="invalid_meta",
                reason_detail="meta.json root must be an object",
                meta_path=meta_path_str,
                last_commit=None,
                head=head,
                meta_branch=None,
                current_branch=current_branch,
                working_tree_dirty=dirty,
                indexed_at=None,
                root=str(resolved),
            )
        raw_commit = payload.get("lastCommit")
        last_commit = raw_commit if isinstance(raw_commit, str) else None
        raw_branch = payload.get("branch")
        meta_branch = raw_branch if isinstance(raw_branch, str) else None
        raw_indexed = payload.get("indexedAt")
        indexed_at = raw_indexed if isinstance(raw_indexed, str) else None

    state, code, detail = classify_gitnexus_freshness(
        meta_exists=meta_exists,
        last_commit=last_commit,
        head=head,
        meta_branch=meta_branch,
        current_branch=current_branch,
        working_tree_dirty=dirty,
    )
    return GitNexusFreshnessReport(
        index_state=state,
        reason_code=code,
        reason_detail=detail,
        meta_path=meta_path_str,
        last_commit=last_commit,
        head=head,
        meta_branch=meta_branch,
        current_branch=current_branch,
        working_tree_dirty=dirty,
        indexed_at=indexed_at,
        root=str(resolved),
    )


def freshness_for_inventory(report: GitNexusFreshnessReport) -> dict[str, Any]:
    """Shape consumed by ``devxkit agent inventory`` gitnexus section."""
    return {
        "index_state": report.index_state,
        "reason": report.reason_detail,
        "reason_code": report.reason_code,
        "meta_path": report.meta_path,
        "last_commit": report.last_commit,
        "head": report.head,
        "meta_branch": report.meta_branch,
        "current_branch": report.current_branch,
        "working_tree_dirty": report.working_tree_dirty,
        "indexed_at": report.indexed_at,
        "hint": STATUS_ENTRYPOINT,
        "refresh_policy": REFRESH_HINT,
        "note": "Freshness is not risk classification (NO EVIDENCE ≠ LOW RISK).",
    }


def freshness_status_payload(report: GitNexusFreshnessReport) -> dict[str, Any]:
    """Machine-readable payload for ``devxkit gitnexus status --json`` (ADR 0013)."""
    return {
        "schema_version": STATUS_SCHEMA_VERSION,
        "generator": STATUS_GENERATOR,
        "root": report.root,
        "status": report.index_state,
        "reason": report.reason_code,
        "reason_detail": report.reason_detail,
        "head": report.head,
        "indexed_head": report.last_commit,
        "branch": report.current_branch,
        "indexed_branch": report.meta_branch,
        "working_tree_dirty": report.working_tree_dirty,
        "indexed_at": report.indexed_at,
        "meta_path": report.meta_path,
        "hint": STATUS_ENTRYPOINT,
        "refresh_policy": REFRESH_HINT,
        "note": "Freshness is not risk classification (NO EVIDENCE ≠ LOW RISK).",
    }


def render_gitnexus_status(report: GitNexusFreshnessReport) -> str:
    """Compact human-readable status."""
    dirty = report.working_tree_dirty
    if dirty is True:
        wt = "dirty"
    elif dirty is False:
        wt = "clean"
    else:
        wt = "unknown"

    lines = [
        "GitNexus status (read-only)",
        f"Root: {report.root}",
        "",
        f"Index         {report.index_state}",
        f"Branch        {report.current_branch or '-'}",
        f"HEAD          {_short(report.head)}",
        f"Indexed HEAD  {_short(report.last_commit)}",
        f"Indexed branch {report.meta_branch or '-'}",
        f"Working tree  {wt}",
        "",
        "Reason:",
        f"  {report.reason_detail}",
        "",
        "Refresh:",
        "  requires explicit human authorization (status never analyzes)",
        f"  hint: {STATUS_ENTRYPOINT}; broader diagnostics: make gitnexus-status",
        "",
    ]
    return "\n".join(lines)


def _short(value: str | None) -> str:
    if not value:
        return "-"
    return value if len(value) <= 12 else value[:12]


def _git_stdout(
    args: Sequence[str],
    root: Path,
    *,
    git_run: GitRunner | None,
) -> str | None:
    run = git_run or subprocess.run
    try:
        completed = run(
            ["git", *args],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
    except (OSError, TypeError):
        return None
    if getattr(completed, "returncode", 1) != 0:
        return None
    stdout = getattr(completed, "stdout", "") or ""
    value = stdout.strip()
    return value or None


def _git_working_tree_dirty(root: Path, *, git_run: GitRunner | None) -> bool | None:
    run = git_run or subprocess.run
    try:
        completed = run(
            ["git", "status", "--porcelain"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
    except (OSError, TypeError):
        return None
    if getattr(completed, "returncode", 1) != 0:
        return None
    stdout = getattr(completed, "stdout", "") or ""
    return bool(stdout.strip())
