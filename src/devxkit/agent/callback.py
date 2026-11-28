"""Director wakeup callback verifier for Delivery Pack issue_comment events.

Read-only and event-source neutral: accepts a versioned GitHub issue_comment
payload from file/stdin without requiring a live webhook server. Never mutates
GitHub (no comment create/update, merge, Ready-for-Review, release, or deploy).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from . import github
from .config import DEFAULT_BASE_BRANCH, load_agent_config
from .delivery_pack import (
    DELIVERY_PACK_MARKER_V1,
    has_delivery_pack_marker_v1,
    parse_delivery_pack_v1,
    select_canonical_delivery_packs,
)
from .director_ready import DIRECTOR_READY_MARKER_V1, has_director_ready_marker_v1

SCHEMA_VERSION = 1
SUPPORTED_CALLBACK_ACTIONS = frozenset({"created", "edited"})
Decision = Literal["DIRECTOR_READY", "IGNORE", "BLOCKED"]

EXIT_DIRECTOR_READY = 0
EXIT_ERROR = 1
EXIT_IGNORE = 2
EXIT_BLOCKED = 3


class CallbackError(RuntimeError):
    """Raised when the event payload cannot be read or parsed as JSON."""


@dataclass(frozen=True, slots=True)
class CallbackDecision:
    """Versioned machine-readable callback verification result."""

    schema_version: int
    decision: Decision
    reason: str
    repository: str | None = None
    pr_number: int | None = None
    comment_id: int | None = None
    head: str | None = None
    branch: str | None = None
    delivery_pack_status: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def exit_code(self) -> int:
        if self.decision == "DIRECTOR_READY":
            return EXIT_DIRECTOR_READY
        if self.decision == "IGNORE":
            return EXIT_IGNORE
        return EXIT_BLOCKED


@dataclass(frozen=True, slots=True)
class IssueCommentEvent:
    """Deterministic subset of a GitHub issue_comment webhook payload."""

    action: str
    repository: str
    comment_id: int
    comment_body: str
    issue_number: int
    is_pull_request: bool


@dataclass(frozen=True, slots=True)
class _GithubSnapshot:
    """Injectable read-only GitHub views used by the verifier."""

    current_repository: Callable[[Path], str]
    view_pr_publication: Callable[[Path, int], dict]
    list_all_pr_issue_comments: Callable[[Path, int], list[dict]]


def _live_github() -> _GithubSnapshot:
    return _GithubSnapshot(
        current_repository=github.current_repository,
        view_pr_publication=github.view_pr_publication,
        list_all_pr_issue_comments=github.list_all_pr_issue_comments,
    )


def load_event_payload(raw: str) -> dict[str, Any]:
    """Parse a JSON issue_comment event payload; fail closed on invalid JSON."""
    text = raw.strip()
    if not text:
        raise CallbackError("event payload is empty")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise CallbackError(f"event payload is not valid JSON: {error}") from error
    if not isinstance(payload, dict):
        raise CallbackError("event payload must be a JSON object")
    return payload


def read_event_file(path: Path | str) -> str:
    """Read event JSON from a path, or stdin when path is ``-``."""
    if str(path) == "-":
        import sys

        return sys.stdin.read()
    event_path = Path(path)
    try:
        return event_path.read_text(encoding="utf-8")
    except OSError as error:
        raise CallbackError(f"unable to read event file {event_path}: {error}") from error


def parse_issue_comment_event(payload: dict[str, Any]) -> IssueCommentEvent | CallbackDecision:
    """Extract durable identity from a GitHub issue_comment event.

    Returns IGNORE when the payload is not a usable PR issue_comment candidate
    shape (missing required identity without a Delivery Pack marker). Returns
    BLOCKED when a Delivery Pack marker is present but durable identity fields
    cannot be recovered without fuzzy inference.
    """
    action = payload.get("action")
    repository = _repository_full_name(payload.get("repository"))
    comment = payload.get("comment")
    issue = payload.get("issue")

    comment_body = ""
    comment_id: int | None = None
    if isinstance(comment, dict):
        body = comment.get("body")
        if isinstance(body, str):
            comment_body = body
        raw_id = comment.get("id")
        if isinstance(raw_id, int):
            comment_id = raw_id
        elif isinstance(raw_id, str) and raw_id.isdigit():
            comment_id = int(raw_id)

    marker_count = comment_body.count(DELIVERY_PACK_MARKER_V1) if comment_body else 0
    is_candidate_shape = marker_count > 0

    if not isinstance(action, str) or not action:
        if is_candidate_shape:
            return _blocked("issue_comment action missing", repository=repository)
        return _ignore("not an issue_comment event (missing action)", repository=repository)

    if repository is None:
        if is_candidate_shape:
            return _blocked(
                "repository identity missing from event",
                comment_id=comment_id,
            )
        return _ignore("repository identity missing from event")

    if not isinstance(comment, dict) or comment_id is None:
        if is_candidate_shape:
            return _blocked(
                "comment id missing from event",
                repository=repository,
            )
        return _ignore("comment identity missing from event", repository=repository)

    if not isinstance(issue, dict):
        if is_candidate_shape:
            return _blocked(
                "issue identity missing from event",
                repository=repository,
                comment_id=comment_id,
            )
        return _ignore("issue identity missing from event", repository=repository)

    issue_number = _as_positive_int(issue.get("number"))
    if issue_number is None:
        if is_candidate_shape:
            return _blocked(
                "PR/issue number missing from event",
                repository=repository,
                comment_id=comment_id,
            )
        return _ignore(
            "PR/issue number missing from event",
            repository=repository,
            comment_id=comment_id,
        )

    pull_request = issue.get("pull_request")
    is_pull_request = isinstance(pull_request, dict) or (
        isinstance(pull_request, str) and bool(pull_request.strip())
    )

    return IssueCommentEvent(
        action=action,
        repository=repository,
        comment_id=comment_id,
        comment_body=comment_body,
        issue_number=issue_number,
        is_pull_request=is_pull_request,
    )


def verify_delivery_pack_callback(
    cwd: Path,
    payload: dict[str, Any] | str,
    *,
    github_snapshot: _GithubSnapshot | None = None,
    base_branch: str | None = None,
) -> CallbackDecision:
    """Verify a Delivery Pack issue_comment event against durable GitHub state.

    Fail-closed: candidate markers that fail identity/safety checks return
    BLOCKED. Non-candidate events return IGNORE. Never mutates GitHub.
    """
    raw_payload = load_event_payload(payload) if isinstance(payload, str) else payload
    if not isinstance(raw_payload, dict):
        raise CallbackError("event payload must be a JSON object")

    parsed = parse_issue_comment_event(raw_payload)
    if isinstance(parsed, CallbackDecision):
        return parsed

    # 0. Own director-ready signal must never re-enter verification (loop safety).
    # Mentions of the marker inside a Delivery Pack body are allowed; only pure
    # director-ready comments (no Delivery Pack marker) are ignored here.
    if has_director_ready_marker_v1(parsed.comment_body) and not has_delivery_pack_marker_v1(
        parsed.comment_body
    ):
        return _ignore(
            "comment is a director-ready signal (ignored to prevent wakeup loops)",
            repository=parsed.repository,
            pr_number=parsed.issue_number if parsed.is_pull_request else None,
            comment_id=parsed.comment_id,
        )

    snapshot = github_snapshot or _live_github()
    root = github.git_root(cwd)
    expected_repo = snapshot.current_repository(root)
    configured_base = base_branch
    if configured_base is None:
        configured_base = load_agent_config(root).base_branch or DEFAULT_BASE_BRANCH

    # 1. Repository identity — wrong subscription is a cheap IGNORE.
    if parsed.repository != expected_repo:
        return _ignore(
            f"repository mismatch: event={parsed.repository!r} current={expected_repo!r}",
            repository=parsed.repository,
            pr_number=parsed.issue_number if parsed.is_pull_request else None,
            comment_id=parsed.comment_id,
        )

    # 2. Must be a PR issue_comment event.
    if not parsed.is_pull_request:
        return _ignore(
            "event is not a pull_request issue_comment",
            repository=parsed.repository,
            comment_id=parsed.comment_id,
        )

    # 3. Supported callback actions only.
    if parsed.action not in SUPPORTED_CALLBACK_ACTIONS:
        return _ignore(
            f"unsupported issue_comment action {parsed.action!r}",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
        )

    # 4. Exactly one Delivery Pack v1 marker — zero is IGNORE; more is BLOCKED.
    marker_count = parsed.comment_body.count(DELIVERY_PACK_MARKER_V1)
    if marker_count == 0:
        return _ignore(
            "comment is not a Delivery Pack v1 candidate",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
        )
    if marker_count != 1:
        return _blocked(
            f"comment contains {marker_count} Delivery Pack v1 markers; expected exactly one",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
        )

    # 5. Parse Delivery Pack; malformed marker-bearing body is BLOCKED.
    try:
        pack = parse_delivery_pack_v1(parsed.comment_body, comment_id=parsed.comment_id)
    except ValueError as error:
        return _blocked(
            f"Delivery Pack malformed: {error}",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
        )
    if pack is None:
        return _blocked(
            "Delivery Pack marker present but parser returned no pack",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
        )
    if not pack.is_implementer_stop:
        return _blocked(
            f"Delivery Pack status is {pack.status!r}; expected IMPLEMENTER_STOP",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )

    # 6-10. Live durable PR identity.
    try:
        identity = snapshot.view_pr_publication(root, parsed.issue_number)
    except github.GitHubCliError as error:
        return _blocked(
            f"unable to read PR #{parsed.issue_number}: {error}",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )

    state = str(identity.get("state", "")).upper()
    if state != "OPEN":
        return _blocked(
            f"PR #{parsed.issue_number} is not OPEN (state={state or 'unknown'})",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )
    if identity.get("isDraft") is not True:
        return _blocked(
            f"PR #{parsed.issue_number} is not Draft",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )

    base_ref = identity.get("baseRefName")
    if base_ref != configured_base:
        return _blocked(
            f"PR #{parsed.issue_number} base is {base_ref!r}; expected {configured_base!r}",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )

    head_ref = identity.get("headRefName")
    if pack.branch != head_ref:
        return _blocked(
            f"branch mismatch: pack={pack.branch!r} pr_head={head_ref!r}",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )

    head_oid = identity.get("headRefOid")
    if pack.head != head_oid:
        return _blocked(
            f"HEAD mismatch: pack={pack.head!r} pr_head={head_oid!r}",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )

    # 11-12. Exactly one canonical pack; event comment ID must equal it.
    try:
        comments = snapshot.list_all_pr_issue_comments(root, parsed.issue_number)
        packs = select_canonical_delivery_packs(comments)
    except (github.GitHubCliError, ValueError) as error:
        return _blocked(
            f"canonical Delivery Pack scan failed: {error}",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )

    if len(packs) == 0:
        return _blocked(
            f"PR #{parsed.issue_number} has no canonical Delivery Pack comment",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )
    if len(packs) > 1:
        ids = ", ".join(str(item.comment_id) for item in packs)
        return _blocked(
            f"PR #{parsed.issue_number} has {len(packs)} canonical Delivery Pack comments; "
            f"comment IDs: {ids}",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )

    canonical = packs[0]
    if canonical.comment_id is None:
        return _blocked(
            "canonical Delivery Pack comment has no valid ID",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )
    if parsed.comment_id != canonical.comment_id:
        return _blocked(
            f"event comment ID {parsed.comment_id} != canonical Delivery Pack "
            f"comment ID {canonical.comment_id}",
            repository=parsed.repository,
            pr_number=parsed.issue_number,
            comment_id=parsed.comment_id,
            head=pack.head,
            branch=pack.branch,
            delivery_pack_status=pack.status,
        )

    # 13. Read-only by construction — no mutation helpers are called.
    return CallbackDecision(
        schema_version=SCHEMA_VERSION,
        decision="DIRECTOR_READY",
        reason="exact canonical Delivery Pack callback verified",
        repository=parsed.repository,
        pr_number=parsed.issue_number,
        comment_id=parsed.comment_id,
        head=pack.head,
        branch=pack.branch,
        delivery_pack_status=pack.status,
    )


def render_callback_decision(decision: CallbackDecision, *, json_output: bool = False) -> str:
    """Render human or machine-readable callback decision output."""
    if json_output:
        from ..output import render_json

        return render_json(decision.to_dict(), sort_keys=True)
    lines = [
        f"decision: {decision.decision}",
        f"reason: {decision.reason}",
        f"schema_version: {decision.schema_version}",
    ]
    if decision.repository is not None:
        lines.append(f"repository: {decision.repository}")
    if decision.pr_number is not None:
        lines.append(f"pr_number: {decision.pr_number}")
    if decision.comment_id is not None:
        lines.append(f"comment_id: {decision.comment_id}")
    if decision.head is not None:
        lines.append(f"head: {decision.head}")
    if decision.branch is not None:
        lines.append(f"branch: {decision.branch}")
    if decision.delivery_pack_status is not None:
        lines.append(f"delivery_pack_status: {decision.delivery_pack_status}")
    return "\n".join(lines) + "\n"


def _repository_full_name(repository: Any) -> str | None:
    if not isinstance(repository, dict):
        return None
    full_name = repository.get("full_name")
    if isinstance(full_name, str) and full_name.strip():
        return full_name.strip()
    owner = repository.get("owner")
    name = repository.get("name")
    owner_login = None
    if isinstance(owner, dict):
        login = owner.get("login")
        if isinstance(login, str):
            owner_login = login
    elif isinstance(owner, str):
        owner_login = owner
    if isinstance(owner_login, str) and isinstance(name, str) and owner_login and name:
        return f"{owner_login}/{name}"
    return None


def _as_positive_int(value: Any) -> int | None:
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.isdigit():
        number = int(value)
        return number if number > 0 else None
    return None


def _ignore(
    reason: str,
    *,
    repository: str | None = None,
    pr_number: int | None = None,
    comment_id: int | None = None,
    head: str | None = None,
    branch: str | None = None,
    delivery_pack_status: str | None = None,
) -> CallbackDecision:
    return CallbackDecision(
        schema_version=SCHEMA_VERSION,
        decision="IGNORE",
        reason=reason,
        repository=repository,
        pr_number=pr_number,
        comment_id=comment_id,
        head=head,
        branch=branch,
        delivery_pack_status=delivery_pack_status,
    )


def _blocked(
    reason: str,
    *,
    repository: str | None = None,
    pr_number: int | None = None,
    comment_id: int | None = None,
    head: str | None = None,
    branch: str | None = None,
    delivery_pack_status: str | None = None,
) -> CallbackDecision:
    return CallbackDecision(
        schema_version=SCHEMA_VERSION,
        decision="BLOCKED",
        reason=reason,
        repository=repository,
        pr_number=pr_number,
        comment_id=comment_id,
        head=head,
        branch=branch,
        delivery_pack_status=delivery_pack_status,
    )


# Re-export marker helper for tests/docs that check candidate detection cheaply.
__all__ = [
    "CALLBACK_MARKER_V1",
    "DIRECTOR_READY_MARKER_V1",
    "EXIT_BLOCKED",
    "EXIT_DIRECTOR_READY",
    "EXIT_ERROR",
    "EXIT_IGNORE",
    "SCHEMA_VERSION",
    "SUPPORTED_CALLBACK_ACTIONS",
    "CallbackDecision",
    "CallbackError",
    "IssueCommentEvent",
    "has_delivery_pack_marker_v1",
    "has_director_ready_marker_v1",
    "load_event_payload",
    "parse_issue_comment_event",
    "read_event_file",
    "render_callback_decision",
    "verify_delivery_pack_callback",
]

CALLBACK_MARKER_V1 = DELIVERY_PACK_MARKER_V1
