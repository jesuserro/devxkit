"""Fixed read-only worker probes: transport health, checkout identity, HEAD.

The probe set is closed: every remote string DevXKit ever sends is a fixed
``git`` template whose only interpolated part is the policy-validated profile
path, so no option, alias or shell text from any caller reaches a transport.
Probes never write, never signal, never launch an agent, make no model call
and never touch a worktree reservation: observation is strictly non-owning,
and ownership stays with ``devxkit route`` on the host that owns the checkout.

Verdicts are kept distinct on purpose: a transport that answers only proves
the transport; a checkout verdict of ``verified`` proves root, HEAD and
cleanliness were actually read; neither is task PASS, quota health or
process evidence.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from devxkit.events.runner import _ORIGIN_RE, origin_repo

from . import transport
from .policy import WorkerProfile

PROBE_SCHEMA_VERSION = 1
PROBE_GENERATOR = "devxkit workers status"
MAX_DIRTY_ENTRIES = 50
PROBE_EFFECTS = (
    "read-only fixed git probes over the declared transport: no write, no launch, "
    "no signal, no model call, no reservation claim"
)

_FULL_SHA = re.compile(r"[0-9a-f]{40}")
# Each probe: (field, git argv suffix, exit-code-0 required)
_PROBES: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("root", ("rev-parse", "--show-toplevel"), True),
    ("common_dir", ("rev-parse", "--path-format=absolute", "--git-common-dir"), True),
    ("head", ("rev-parse", "HEAD"), True),
    ("branch", ("symbolic-ref", "-q", "--short", "HEAD"), False),  # exit 1 = detached
    ("status", ("status", "--porcelain=v1", "--untracked-files=all"), True),
    ("origin", ("remote", "get-url", "origin"), False),  # exit 1 = no origin remote
)


def _run_probe(
    profile: WorkerProfile, git_args: list[str], timeout: float
) -> transport.TransportResult:
    path = transport.validate_template_path(profile.path)
    if profile.is_ssh:
        if profile.host is None:  # unreachable via validated policy; fail closed
            raise transport.TransportStartError("ssh profile without a declared alias")
        return transport.run_ssh(
            profile.host, transport.ssh_remote_command(path, git_args), timeout=timeout
        )
    return transport.run_local(transport.local_command(path, git_args), cwd=None, timeout=timeout)


def _origin_slug(url: str) -> str | None:
    """Normalize a git URL to a GitHub ``owner/repo`` slug, or None."""
    match = _ORIGIN_RE.search(url.strip())
    return match.group(1) if match else None


def probe(
    profile: WorkerProfile, timeout: float, *, caller_root: Path | None = None
) -> dict[str, Any]:
    """Probe one declared profile. Read-only; launches nothing."""
    raw: dict[str, transport.TransportResult] = {}
    reasons: list[str] = []
    transport_verdict = "reachable"
    for field, git_args, _required in _PROBES:
        result = _run_probe(profile, list(git_args), timeout)
        raw[field] = result
        if result.start_error is not None:
            transport_verdict = "start_error"
            reasons.append(f"{field}: transport failed to start ({result.start_error})")
            break
        if result.timed_out:
            transport_verdict = "timeout"
            reasons.append(f"{field}: exceeded the bounded probe timeout")
            break
        if profile.is_ssh and result.exit_code == transport.SSH_TRANSPORT_EXIT:
            transport_verdict = "transport_error"
            reasons.append(f"{field}: ssh connection failed (BatchMode, strict host keys)")
            break
    duration = round(sum(r.duration_seconds for r in raw.values()), 3)
    truncated = any(r.truncated for r in raw.values())
    payload: dict[str, Any] = {
        "schema_version": PROBE_SCHEMA_VERSION,
        "generator": PROBE_GENERATOR,
        "profile": profile.name,
        "transport": profile.transport,
        "read_only": True,
        "effects": PROBE_EFFECTS,
        "probe": {
            "verdict": transport_verdict,
            "reasons": reasons,
            "duration_seconds": duration,
            "output_truncated": truncated,
            "note": ("transport reachability is not process evidence, quota health or task PASS"),
        },
        "checkout": None,
    }
    if transport_verdict != "reachable":
        return payload

    def text(field: str) -> str:
        return raw[field].stdout.decode("utf-8", "replace").strip()

    checkout: dict[str, Any] = {
        "declared_path": profile.path,
        "verdict": "verified",
        "reasons": [],
    }
    root, head, common = text("root"), text("head"), text("common_dir")
    if raw["root"].exit_code != 0:
        checkout["verdict"], _ = (
            "unreadable",
            checkout["reasons"].append(
                "git_root_unreadable: path is not a git checkout or git failed"
            ),
        )
    elif root != profile.path:
        checkout["verdict"], _ = (
            "mismatch",
            checkout["reasons"].append(
                "checkout_root_mismatch: git root differs from the declared path"
            ),
        )
    if raw["head"].exit_code != 0 or not _FULL_SHA.fullmatch(head):
        checkout["verdict"] = "unreadable"
        checkout["reasons"].append("head_unreadable: no exact full SHA at this checkout")
    if raw["status"].truncated:
        # Fail closed: a status stream bigger than the cap cannot prove
        # cleanliness, so the checkout is explicitly unverifiable.
        checkout["verdict"] = "unreadable"
        checkout["reasons"].append("status_output_exceeded_cap: cleanliness unverified")
    elif raw["status"].exit_code != 0:
        checkout["verdict"] = "unreadable"
        checkout["reasons"].append("status_unreadable: git status failed")
    if checkout["verdict"] == "verified":
        branch = text("branch") if raw["branch"].exit_code == 0 else None
        origin_url = text("origin") if raw["origin"].exit_code == 0 else None
        status_out = raw["status"].stdout.decode("utf-8", "replace")
        entries = [e for e in status_out.splitlines() if e]
        origin_slug = _origin_slug(origin_url) if origin_url else None
        caller_slug = origin_repo(caller_root) if caller_root else None
        origin_matches = (
            None
            if not origin_slug or not caller_slug
            else origin_slug.lower() == caller_slug.lower()
        )
        checkout |= {
            "root": root,
            "common_dir": common,
            "head": head,
            "branch": branch or None,
            "detached": not branch,
            "dirty": bool(entries),
            "dirty_count": len(entries),
            "dirty_entries": entries[:MAX_DIRTY_ENTRIES],
            "status_truncated": raw["status"].truncated,
            "origin_url": origin_url,
            "origin_matches_caller": origin_matches,
        }
    else:
        checkout["head"] = head if _FULL_SHA.fullmatch(head) else None
    payload["checkout"] = checkout
    return payload


def reachable(payload: dict[str, Any]) -> bool:
    return payload["probe"]["verdict"] == "reachable"


def verified(payload: dict[str, Any]) -> bool:
    checkout = payload.get("checkout") or {}
    return bool(checkout.get("verdict") == "verified")
