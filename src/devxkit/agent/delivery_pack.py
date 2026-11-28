"""Canonical Implementer Delivery Pack v1 parser (single source of truth)."""

from __future__ import annotations

import re
from dataclasses import dataclass

DELIVERY_PACK_MARKER_V1 = "<!-- dil-implementer-delivery:v1 -->"
_HEAD_RE = re.compile(r"(?m)^HEAD:\s*([0-9a-f]{40})\s*$")
_BRANCH_RE = re.compile(r"(?m)^BRANCH:\s*(\S+)\s*$")
_STATUS_RE = re.compile(r"(?m)^STATUS:\s*(\S+)\s*$")


@dataclass(frozen=True, slots=True)
class DeliveryPackV1:
    """Parsed identity from a canonical Delivery Pack v1 comment body."""

    status: str
    head: str
    branch: str
    comment_id: int | None = None
    body: str = ""

    @property
    def is_implementer_stop(self) -> bool:
        return self.status == "IMPLEMENTER_STOP"


def has_delivery_pack_marker_v1(body: str) -> bool:
    """Return True when the body carries the canonical v1 marker."""
    return DELIVERY_PACK_MARKER_V1 in body


def parse_delivery_pack_v1(body: str, *, comment_id: int | None = None) -> DeliveryPackV1 | None:
    """Parse a Delivery Pack v1 body.

    Returns None when the canonical marker is absent. Raises ValueError when the
    marker is present but mandatory identity fields are missing or malformed.
    """
    if not has_delivery_pack_marker_v1(body):
        return None
    status_match = _STATUS_RE.search(body)
    head_match = _HEAD_RE.search(body)
    branch_match = _BRANCH_RE.search(body)
    problems: list[str] = []
    if status_match is None:
        problems.append("STATUS line missing or invalid")
    if head_match is None:
        problems.append("HEAD must be an exact 40-character lowercase hex SHA")
    if branch_match is None:
        problems.append("BRANCH line missing or invalid")
    if problems:
        raise ValueError("Delivery Pack v1 identity incomplete: " + "; ".join(problems))
    assert status_match is not None
    assert head_match is not None
    assert branch_match is not None
    return DeliveryPackV1(
        status=status_match.group(1),
        head=head_match.group(1),
        branch=branch_match.group(1),
        comment_id=comment_id,
        body=body,
    )


def select_canonical_delivery_packs(
    comments: list[dict[str, object]] | tuple[dict[str, object], ...],
) -> tuple[DeliveryPackV1, ...]:
    """Return every comment body that carries the canonical Delivery Pack v1 marker.

    Malformed marker-bearing bodies raise ValueError (unsafe to reconcile).
    """
    packs: list[DeliveryPackV1] = []
    for comment in comments:
        body = comment.get("body")
        if not isinstance(body, str) or not has_delivery_pack_marker_v1(body):
            continue
        raw_id = comment.get("id")
        comment_id = int(raw_id) if isinstance(raw_id, int) else None
        pack = parse_delivery_pack_v1(body, comment_id=comment_id)
        if pack is not None:
            packs.append(pack)
    return tuple(packs)
