"""Safe Implementer Delivery Pack publication."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import github
from .config import load_agent_config
from .delivery_pack import DELIVERY_PACK_MARKER_V1, parse_delivery_pack_v1
from .metadata import read_metadata


class PublicationError(RuntimeError):
    """Raised when publication invariants are not satisfied."""


@dataclass(frozen=True, slots=True)
class DeliveryPackPublishResult:
    pr_number: int
    comment_id: int
    action: str
    status: str
    head: str
    branch: str


def publish_delivery_pack(
    cwd: Path, issue_number: int, body_file: Path
) -> DeliveryPackPublishResult:
    """Create or update the one canonical pack for the exact remote Draft PR HEAD."""
    body = body_file.read_text(encoding="utf-8")
    if body.count(DELIVERY_PACK_MARKER_V1) != 1:
        raise PublicationError("Delivery Pack must contain exactly one canonical marker")
    try:
        pack = parse_delivery_pack_v1(body)
    except ValueError as error:
        raise PublicationError(str(error)) from error
    if pack is None or not pack.is_implementer_stop:
        raise PublicationError("Delivery Pack must declare STATUS: IMPLEMENTER_STOP")

    root = github.git_root(cwd)
    config = load_agent_config(root)
    metadata = read_metadata(root / config.runs_dir / str(issue_number))
    if metadata.issue_number != issue_number:
        raise PublicationError("metadata issue_number does not match requested issue")
    branch = github.current_branch(root)
    if branch != metadata.target_branch:
        raise PublicationError(
            f"current branch {branch!r} does not match slice branch {metadata.target_branch!r}"
        )
    local_head = github.current_head(root)
    pr_number = github.find_open_pr_for_branch(root, branch)
    if pr_number is None:
        raise PublicationError(f"no open Draft PR found for branch {branch!r}")
    identity = github.view_pr_publication(root, pr_number)
    _verify_publication_identity(
        identity=identity,
        pr_number=pr_number,
        branch=branch,
        base_branch=metadata.base_branch,
        local_head=local_head,
        pack_head=pack.head,
        pack_branch=pack.branch,
    )

    comments = github.list_all_pr_issue_comments(root, pr_number)
    canonical = _canonical_comment_ids(comments)
    if len(canonical) > 1:
        ids = ", ".join(str(comment_id) for comment_id in canonical)
        raise PublicationError(
            f"PR #{pr_number} has {len(canonical)} canonical Delivery Pack comments; "
            f"comment IDs: {ids}; remove duplicates explicitly before publishing"
        )
    if canonical:
        comment_id = github.update_issue_comment(root, comment_id=canonical[0], body=body)
        action = "updated"
    else:
        comment_id = github.create_pr_issue_comment(root, pr_number=pr_number, body=body)
        action = "created"

    verified = _canonical_comment_ids(github.list_all_pr_issue_comments(root, pr_number))
    if verified != (comment_id,):
        ids = ", ".join(str(item) for item in verified) or "none"
        raise PublicationError(
            f"canonical Delivery Pack verification failed for PR #{pr_number}; "
            f"observed comment IDs: {ids}"
        )
    return DeliveryPackPublishResult(
        pr_number=pr_number,
        comment_id=comment_id,
        action=action,
        status=pack.status,
        head=pack.head,
        branch=pack.branch,
    )


def _canonical_comment_ids(comments: list[dict]) -> tuple[int, ...]:
    ids: list[int] = []
    for comment in comments:
        body = comment.get("body")
        if not isinstance(body, str) or DELIVERY_PACK_MARKER_V1 not in body:
            continue
        try:
            ids.append(int(comment["id"]))
        except (KeyError, TypeError, ValueError) as error:
            raise PublicationError("canonical Delivery Pack comment has no valid ID") from error
    return tuple(sorted(ids))


def _verify_publication_identity(
    *,
    identity: dict,
    pr_number: int,
    branch: str,
    base_branch: str,
    local_head: str,
    pack_head: str,
    pack_branch: str,
) -> None:
    if identity.get("state") != "OPEN":
        raise PublicationError(f"PR #{pr_number} is not open")
    if identity.get("isDraft") is not True:
        raise PublicationError(
            f"PR #{pr_number} is already non-draft; refusing Implementer publication"
        )
    if identity.get("headRefName") != branch or pack_branch != branch:
        raise PublicationError(
            f"branch identity mismatch: current={branch!r}, "
            f"remote={identity.get('headRefName')!r}, pack={pack_branch!r}"
        )
    if identity.get("baseRefName") != base_branch:
        raise PublicationError(
            f"PR #{pr_number} base {identity.get('baseRefName')!r} does not match {base_branch!r}"
        )
    remote_head = identity.get("headRefOid")
    if remote_head != local_head or pack_head != local_head:
        raise PublicationError(
            f"remote PR HEAD {remote_head!r}, local HEAD {local_head!r}, and "
            f"Delivery Pack HEAD {pack_head!r} must match exactly"
        )
