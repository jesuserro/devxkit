"""Verified Director-ready wakeup signal (repository-owned half of #187).

Emitted only after ``devxkit agent callback verify`` returns DIRECTOR_READY.
Never carries the Implementer Delivery Pack marker (loop prevention).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from . import github

DIRECTOR_READY_MARKER_V1 = "<!-- dil-director-ready:v1 -->"
_REPOSITORY_RE = re.compile(r"(?m)^REPOSITORY:\s*(\S+)\s*$")
_PR_RE = re.compile(r"(?m)^PR:\s*(\d+)\s*$")
_HEAD_RE = re.compile(r"(?m)^HEAD:\s*([0-9a-f]{40})\s*$")
_DELIVERY_PACK_COMMENT_ID_RE = re.compile(r"(?m)^DELIVERY_PACK_COMMENT_ID:\s*(\d+)\s*$")


class DirectorReadyError(RuntimeError):
    """Raised when a director-ready signal cannot be rendered or published."""


class _DirectorReadyDecision(Protocol):
    """Minimal DIRECTOR_READY decision fields required to publish the signal."""

    @property
    def decision(self) -> str: ...

    @property
    def repository(self) -> str | None: ...

    @property
    def pr_number(self) -> int | None: ...

    @property
    def head(self) -> str | None: ...

    @property
    def comment_id(self) -> int | None: ...


@dataclass(frozen=True, slots=True)
class DirectorReadySignalV1:
    """Parsed identity from a canonical director-ready v1 comment body."""

    repository: str
    pr_number: int
    head: str
    delivery_pack_comment_id: int
    comment_id: int | None = None
    body: str = ""


@dataclass(frozen=True, slots=True)
class DirectorReadyPublishResult:
    """Outcome of creating or updating the one director-ready signal."""

    pr_number: int
    comment_id: int
    action: str
    repository: str
    head: str
    delivery_pack_comment_id: int


def has_director_ready_marker_v1(body: str) -> bool:
    """Return True when the body carries the director-ready v1 marker."""
    return DIRECTOR_READY_MARKER_V1 in body


def render_director_ready_signal_v1(
    *,
    repository: str,
    pr_number: int,
    head: str,
    delivery_pack_comment_id: int,
) -> str:
    """Render the durable machine-readable director-ready comment body."""
    if not repository or "/" not in repository:
        raise DirectorReadyError("repository must be owner/repo")
    if pr_number <= 0:
        raise DirectorReadyError("pr_number must be a positive integer")
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise DirectorReadyError("head must be an exact 40-character lowercase hex SHA")
    if delivery_pack_comment_id <= 0:
        raise DirectorReadyError("delivery_pack_comment_id must be a positive integer")
    return (
        f"{DIRECTOR_READY_MARKER_V1}\n"
        "# DIL DIRECTOR READY v1\n\n"
        f"REPOSITORY: {repository}\n"
        f"PR: {pr_number}\n"
        f"HEAD: {head}\n"
        f"DELIVERY_PACK_COMMENT_ID: {delivery_pack_comment_id}\n\n"
        "This comment is the verified durable wakeup signal for ChatGPT Work.\n"
        "It is emitted only after `devxkit agent callback verify` returns DIRECTOR_READY.\n"
        "Do not merge, mark Ready for Review, release, or deploy from this signal alone.\n"
        "Re-check repository, PR, HEAD, and Delivery Pack identity before Director Audit.\n"
    )


def parse_director_ready_signal_v1(
    body: str, *, comment_id: int | None = None
) -> DirectorReadySignalV1 | None:
    """Parse a director-ready v1 body.

    Returns None when the marker is absent. Raises ValueError when the marker is
    present but mandatory identity fields are missing or malformed.
    """
    if not has_director_ready_marker_v1(body):
        return None
    repository_match = _REPOSITORY_RE.search(body)
    pr_match = _PR_RE.search(body)
    head_match = _HEAD_RE.search(body)
    pack_id_match = _DELIVERY_PACK_COMMENT_ID_RE.search(body)
    problems: list[str] = []
    if repository_match is None:
        problems.append("REPOSITORY line missing or invalid")
    if pr_match is None:
        problems.append("PR line missing or invalid")
    if head_match is None:
        problems.append("HEAD must be an exact 40-character lowercase hex SHA")
    if pack_id_match is None:
        problems.append("DELIVERY_PACK_COMMENT_ID line missing or invalid")
    if problems:
        raise ValueError("director-ready v1 identity incomplete: " + "; ".join(problems))
    assert repository_match is not None
    assert pr_match is not None
    assert head_match is not None
    assert pack_id_match is not None
    return DirectorReadySignalV1(
        repository=repository_match.group(1),
        pr_number=int(pr_match.group(1)),
        head=head_match.group(1),
        delivery_pack_comment_id=int(pack_id_match.group(1)),
        comment_id=comment_id,
        body=body,
    )


def select_director_ready_signals(
    comments: list[dict[str, Any]] | tuple[dict[str, Any], ...],
) -> tuple[DirectorReadySignalV1, ...]:
    """Return every comment body that carries the director-ready v1 marker."""
    signals: list[DirectorReadySignalV1] = []
    for comment in comments:
        body = comment.get("body")
        if not isinstance(body, str) or not has_director_ready_marker_v1(body):
            continue
        raw_id = comment.get("id")
        comment_id = int(raw_id) if isinstance(raw_id, int) else None
        signal = parse_director_ready_signal_v1(body, comment_id=comment_id)
        if signal is not None:
            signals.append(signal)
    return tuple(signals)


def publish_director_ready_signal(
    cwd: Path,
    decision: _DirectorReadyDecision,
) -> DirectorReadyPublishResult:
    """Create or update the one director-ready signal for a DIRECTOR_READY decision.

    Idempotent: exactly one marker-bearing comment per PR; duplicates refuse.
    Never writes Delivery Pack markers and never merges or changes draft state.
    """
    if decision.decision != "DIRECTOR_READY":
        raise DirectorReadyError(
            f"refusing to publish director-ready signal for decision {decision.decision!r}"
        )
    if (
        decision.repository is None
        or decision.pr_number is None
        or decision.head is None
        or decision.comment_id is None
    ):
        raise DirectorReadyError(
            "DIRECTOR_READY decision is missing repository, pr_number, head, or comment_id"
        )

    body = render_director_ready_signal_v1(
        repository=decision.repository,
        pr_number=decision.pr_number,
        head=decision.head,
        delivery_pack_comment_id=decision.comment_id,
    )
    if body.count(DIRECTOR_READY_MARKER_V1) != 1:
        raise DirectorReadyError("rendered director-ready body must contain exactly one marker")
    from .delivery_pack import DELIVERY_PACK_MARKER_V1

    if DELIVERY_PACK_MARKER_V1 in body:
        raise DirectorReadyError("director-ready body must not include Delivery Pack marker")

    root = github.git_root(cwd)
    comments = github.list_all_pr_issue_comments(root, decision.pr_number)
    existing = select_director_ready_signals(comments)
    if len(existing) > 1:
        ids = ", ".join(str(item.comment_id) for item in existing if item.comment_id is not None)
        raise DirectorReadyError(
            f"PR #{decision.pr_number} has {len(existing)} director-ready comments; "
            f"comment IDs: {ids}; remove duplicates explicitly before publishing"
        )
    if len(existing) == 1:
        existing_id = existing[0].comment_id
        if existing_id is None:
            raise DirectorReadyError("existing director-ready comment has no valid ID")
        if existing[0].body == body:
            return DirectorReadyPublishResult(
                pr_number=decision.pr_number,
                comment_id=existing_id,
                action="unchanged",
                repository=decision.repository,
                head=decision.head,
                delivery_pack_comment_id=decision.comment_id,
            )
        comment_id = github.update_issue_comment(root, comment_id=existing_id, body=body)
        action = "updated"
    else:
        comment_id = github.create_pr_issue_comment(root, pr_number=decision.pr_number, body=body)
        action = "created"

    verified = select_director_ready_signals(
        github.list_all_pr_issue_comments(root, decision.pr_number)
    )
    if len(verified) != 1 or verified[0].comment_id != comment_id:
        ids = (
            ", ".join(str(item.comment_id) for item in verified if item.comment_id is not None)
            or "none"
        )
        raise DirectorReadyError(
            f"director-ready verification failed for PR #{decision.pr_number}; "
            f"observed comment IDs: {ids}"
        )
    return DirectorReadyPublishResult(
        pr_number=decision.pr_number,
        comment_id=comment_id,
        action=action,
        repository=decision.repository,
        head=decision.head,
        delivery_pack_comment_id=decision.comment_id,
    )
