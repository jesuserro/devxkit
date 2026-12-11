"""Source envelope, status vocabulary and redaction for the ecosystem snapshot.

Every fact in the snapshot sits in a *source envelope* with its own status and
collection timestamp, so one failing source never erases the others and an
unknown fact is never silently replaced by a guess.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

ECOSYSTEM_SCHEMA_VERSION = 1
ECOSYSTEM_GENERATOR = "devxkit ecosystem status"
CLAIM = (
    "Point-in-time observation from bounded local sources; offline unless the caller "
    "opted in. Not a lock, a reservation, an availability promise or a hosted check result."
)
MAX_DETAIL = 200

# ok: observed; unknown: source reachable but gives no answer; stale: evidence exists but
# does not describe the current state; error: collection failed; skipped: not requested.
SourceStatus = Literal["ok", "unknown", "stale", "error", "skipped"]
STATUSES: tuple[SourceStatus, ...] = ("ok", "unknown", "stale", "error", "skipped")


def iso_now(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")


_CRED_URL = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)[^/@\s]+@", re.IGNORECASE)
_SECRET_ASSIGN = re.compile(
    r"(?P<key>[A-Za-z0-9_.-]*(?:token|secret|password|passwd|credential|api[_-]?key|auth)"
    r"[A-Za-z0-9_.-]*)\s*[=:]\s*\S+",
    re.IGNORECASE,
)
_BEARER = re.compile(r"\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
# Bare, well-known credential shapes that appear without any ``key=`` prefix.
_KNOWN_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"ghs_[A-Za-z0-9.\-_]{36,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}"
    r"|sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|npm_[A-Za-z0-9]{30,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r")(?![A-Za-z0-9])"
)
_PRIVATE_PATH = re.compile(r"(?:/home|/Users)/[^/\s:;,'\"]+|/root(?=[/\s:;,'\"]|$)")


@dataclass(slots=True)
class Scrubber:
    """Strips credentials always, and local paths unless paths were requested."""

    include_paths: bool = False
    home: str | None = None
    repo_paths: dict[str, str] = field(default_factory=dict)

    def text(self, value: object, limit: int = MAX_DETAIL) -> str:
        raw = str(value).replace("\n", " ").replace("\r", " ")
        raw = _CRED_URL.sub(r"\g<scheme>***@", raw)
        raw = _BEARER.sub("***", raw)
        raw = _KNOWN_TOKEN.sub("***", raw)
        raw = _SECRET_ASSIGN.sub(lambda m: f"{m.group('key')}=***", raw)
        if not self.include_paths:
            for path, name in sorted(self.repo_paths.items(), key=lambda kv: -len(kv[0])):
                raw = raw.replace(path, f"<repo:{name}>")
            if self.home:
                raw = raw.replace(self.home, "~")
            raw = _PRIVATE_PATH.sub("~", raw)
        return raw if len(raw) <= limit else raw[: limit - 1] + "…"

    def opt(self, value: object, limit: int = MAX_DETAIL) -> str | None:
        """Scrub an optional untrusted field; ``None`` stays ``None``."""
        return None if value is None else self.text(value, limit)

    def many(self, values: Iterable[object], count: int = 10) -> list[str]:
        return [self.text(v) for v in list(values)[:count]]


def source(
    status: SourceStatus,
    data: dict[str, Any] | None = None,
    *,
    detail: str | None = None,
    collected_at: str | None = None,
) -> dict[str, Any]:
    """Build one envelope. ``data`` is only meaningful for ok/stale/unknown."""
    return {
        "status": status,
        "collected_at": collected_at or iso_now(),
        "detail": detail,
        "data": data,
    }


def guarded(
    scrub: Scrubber,
    collect: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Run one collector; any failure becomes an ``error`` envelope for that source only."""
    stamp = iso_now()
    try:
        result = collect()
    except Exception as error:  # isolation boundary: one source must not erase others
        return source(
            "error",
            detail=scrub.text(f"{type(error).__name__}: {error}"),
            collected_at=stamp,
        )
    result.setdefault("collected_at", stamp)
    return result


def display_path(path: Path, include: bool) -> str | None:
    return str(path) if include else None
