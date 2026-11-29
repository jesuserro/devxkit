"""Fixed read-only worker probes: transport health, checkout identity, HEAD.

The probe set is closed: every remote string DevXKit ever sends is a fixed
``git`` template whose only interpolated part is the policy-validated profile
path, so no option, alias or shell text from any caller reaches a transport.
Probes never write, never signal, never launch an agent, make no model call
and never touch a worktree reservation: observation is strictly non-owning,
and ownership stays with ``devxkit route`` on the host that owns the checkout.

Identity is verified against the *declared profile*, never the caller's cwd:
the execution host's own ``origin`` is normalized to a canonical GitHub
``owner/repo`` and compared with the profile's declared ``repo``; an unknown,
non-GitHub, credential-bearing or truncated answer is unverified (fail
closed). The raw origin URL and raw dirty file names are never reported.

Verdicts are kept distinct on purpose: a transport that answers only proves
the transport; a checkout verdict of ``verified`` proves root, HEAD and
cleanliness were actually read; neither is task PASS, quota health or
process evidence.
"""

from __future__ import annotations

import re
import time
from typing import Any

from . import transport
from .policy import WorkerProfile, normalize_repo

PROBE_SCHEMA_VERSION = 1
PROBE_GENERATOR = "devxkit workers status"
PROBE_EFFECTS = (
    "read-only fixed git probes over the declared transport: no write, no launch, "
    "no signal, no model call, no reservation claim"
)

_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
_STATUS_LINE = re.compile(r"^[ MTADRCU?!]{2} .+")
# Strict GitHub origin forms only. A URL with embedded credentials, another
# host, or any other shape does not match: identity stays unknown (fail closed).
_ORIGIN_FORMS = (
    re.compile(r"^https://github\.com/([^/\s@:]+/[^/\s@:]+?)(?:\.git)?/?$"),
    re.compile(r"^git@github\.com:([^/\s@:]+/[^/\s@:]+?)(?:\.git)?$"),
    re.compile(r"^ssh://git@github\.com/([^/\s@:]+/[^/\s@:]+?)(?:\.git)?/?$"),
)
# Each probe: (field, git argv suffix). The set is closed and read-only.
_PROBES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("root", ("rev-parse", "--show-toplevel")),
    ("common_dir", ("rev-parse", "--path-format=absolute", "--git-common-dir")),
    ("head", ("rev-parse", "HEAD")),
    ("tree", ("log", "-1", "--format=%T", "HEAD")),
    ("branch", ("symbolic-ref", "-q", "--short", "HEAD")),  # exit 1 = detached
    ("status", ("status", "--porcelain=v1", "--untracked-files=all")),
    ("origin", ("remote", "get-url", "origin")),
)


def run_probe(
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


def origin_slug(url: str) -> str | None:
    """Normalize a git origin URL to a canonical GitHub ``owner/repo``, or None."""
    for form in _ORIGIN_FORMS:
        match = form.fullmatch(url.strip())
        if match:
            return normalize_repo(match.group(1))
    return None


def _single_line(raw: transport.TransportResult) -> str | None:
    """One exact non-empty printable line, else None (never a partial parse)."""
    try:
        text = raw.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None
    line = text[:-1] if text.endswith("\n") else text
    if not line or "\n" in line or "\r" in line or any(ord(c) < 32 for c in line):
        return None
    return line


def probe(profile: WorkerProfile, timeout: float) -> dict[str, Any]:
    """Probe one declared profile. Read-only; launches nothing.

    ``timeout`` is one overall budget for the whole probe set, enforced as
    declared: each probe gets only what remains, never a fresh allowance.
    """
    raw: dict[str, transport.TransportResult] = {}
    reasons: list[str] = []
    transport_verdict = "reachable"
    deadline = time.monotonic() + timeout
    for field, git_args in _PROBES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            transport_verdict = "timeout"
            reasons.append(f"{field}: exceeded the bounded probe timeout")
            break
        result = run_probe(profile, list(git_args), remaining)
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
    payload["checkout"] = _checkout(profile, raw)
    return payload


def _checkout(profile: WorkerProfile, raw: dict[str, transport.TransportResult]) -> dict[str, Any]:
    """Judge the probe outputs. Anything incomplete or ambiguous is unverified."""
    unreadable: list[str] = []
    mismatch: list[str] = []
    for field, result in raw.items():
        if result.truncated:
            unreadable.append(f"output_exceeded_cap: {field} is incomplete, identity unverified")

    def required(field: str) -> str | None:
        result = raw[field]
        if result.truncated:
            return None
        if result.exit_code != 0:
            unreadable.append(f"{field}_unreadable: git failed or the path is not a checkout")
            return None
        value = _single_line(result)
        if value is None:
            unreadable.append(f"{field}_malformed: expected exactly one printable line")
        return value

    root = required("root")
    common = required("common_dir")
    head = required("head")
    tree = required("tree")
    if root is not None and root != profile.path:
        mismatch.append("checkout_root_mismatch: git root differs from the declared path")
    if common is not None and not (common.startswith("/") and len(common) <= 4096):
        unreadable.append("common_dir_malformed: not an absolute path")
        common = None
    if head is not None and not _FULL_SHA.fullmatch(head):
        unreadable.append("head_malformed: no exact full SHA at this checkout")
        head = None
    if tree is not None and not _FULL_SHA.fullmatch(tree):
        unreadable.append("tree_malformed: no exact tree id at this checkout")
        tree = None

    branch: str | None = None
    detached = False
    branch_result = raw["branch"]
    if branch_result.truncated:
        pass
    elif branch_result.exit_code == 0:
        text = _single_line(branch_result)
        branch = text if text is not None and _BRANCH_RE.fullmatch(text) else None
    elif branch_result.exit_code == 1:
        detached = True  # symbolic-ref -q exits 1 for a detached HEAD
    else:
        unreadable.append("branch_unreadable: git failed")

    dirty_count = 0
    status_result = raw["status"]
    if not status_result.truncated:
        if status_result.exit_code != 0:
            unreadable.append("status_unreadable: git status failed")
        else:
            lines = status_result.stdout.decode("utf-8", "replace").splitlines()
            lines = [line for line in lines if line]
            if not all(_STATUS_LINE.fullmatch(line) for line in lines):
                unreadable.append("status_malformed: unexpected porcelain output")
            dirty_count = len(lines)

    found_repo: str | None = None
    origin_result = raw["origin"]
    if not origin_result.truncated:
        if origin_result.exit_code != 0:
            unreadable.append("origin_unknown: no origin remote; repository identity unverified")
        else:
            url = _single_line(origin_result)
            found_repo = origin_slug(url) if url is not None else None
            if found_repo is None:
                unreadable.append(
                    "origin_unsupported: origin is not a plain GitHub owner/repo URL; "
                    "repository identity unverified"
                )
    repo_matches: bool | None = None
    if found_repo is not None:
        repo_matches = found_repo == profile.repo
        if not repo_matches:
            mismatch.append("repo_identity_mismatch: origin differs from the declared profile repo")

    verdict = "unreadable" if unreadable else ("mismatch" if mismatch else "verified")
    checkout: dict[str, Any] = {
        "declared_path": profile.path,
        "expected_repo": profile.repo,
        "verdict": verdict,
        "reasons": [*unreadable, *mismatch],
        "head": head,
        "tree": tree,
        "origin_repo": found_repo,
        "repo_matches": repo_matches,
    }
    if verdict == "verified":
        checkout |= {
            "root": root,
            "common_dir": common,
            "branch": branch,
            "detached": detached,
            "dirty": dirty_count > 0,
            "dirty_count": dirty_count,
        }
    return checkout


def reachable(payload: dict[str, Any]) -> bool:
    return payload["probe"]["verdict"] == "reachable"


def verified(payload: dict[str, Any]) -> bool:
    checkout = payload.get("checkout") or {}
    return bool(checkout.get("verdict") == "verified")
