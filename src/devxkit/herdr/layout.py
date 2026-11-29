"""Canonical Git repository-family identity for the native Herdr layout.

A repository family is every checkout sharing one canonical Git common dir
(real path): the main checkout, its linked worktrees and detached worktrees.
Grouping never uses checkout names, branch names or guessed remotes. A
directory without Git metadata keeps deterministic per-directory grouping so
explicit log-only observation still has a stable, readable space.

Only ``git rev-parse --path-format=absolute --git-common-dir`` is used, read
only, bounded by :data:`GIT_TIMEOUT` seconds, with no other Git surface.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .distribution import HerdrDeps, HerdrDistributionError, _run, default_herdr_deps

GIT_TIMEOUT = 10
NAME_MAX_CHARS = 24
IDENTITY_CHARS = 8
SESSION_SHORT_CHARS = 8
TAB_KEY_CHARS = 6
ISSUE_RE = re.compile(r"^[0-9]{1,8}$")
_UNSAFE_NAME_RE = re.compile(r"[\s/\\:\u0000-\u001f]+")

FAMILY_TOKEN = "devxkit_family"
PANE_TOKEN = "devxkit_observer"
FAMILY_LABEL_KINDS = {"git-family": "repo", "standalone-dir": "dir"}


@dataclass(frozen=True, slots=True)
class RepoFamily:
    """Stable grouping identity for one canonical repository family."""

    family_key: str
    canonical_checkout: str
    name: str
    identity: str
    source: str


def resolve_repo_family(cwd: str, *, deps: HerdrDeps | None = None) -> RepoFamily | None:
    """Resolve the repository family of ``cwd``; ``None`` when it is not a directory.

    Git failures (missing binary, timeout, damaged metadata) fall back to a
    deterministic standalone family instead of failing the whole sync.
    """
    effective = deps or default_herdr_deps()
    real = os.path.realpath(cwd)
    if not Path(real).is_dir():
        return None
    family: RepoFamily | None = None
    git_bin = effective.which("git")
    if git_bin is not None:
        try:
            completed = _run(
                effective.run,
                [git_bin, "-C", real, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                timeout=GIT_TIMEOUT,
            )
        except HerdrDistributionError:
            completed = None
        if completed is not None and completed.returncode == 0:
            common = completed.stdout.strip().splitlines()[0] if completed.stdout.strip() else ""
            if Path(common).is_absolute():
                family = _family_from_common_dir(common)
    return family or _standalone_family(real)


def family_label(family: RepoFamily) -> str:
    """Readable, collision-resistant workspace label for one family."""
    kind = FAMILY_LABEL_KINDS.get(family.source, "dir")
    return f"DXK {kind} {family.name} {family.identity}"


def tab_label(agent: str, session_ref: str, observer_key: str, issue: str | None) -> str:
    """Short deterministic per-session tab label.

    The label is a display string only; reuse never trusts it alone. The
    trailing key fragment is the deterministic session key.
    """
    issue_part = f" #{issue}" if issue else ""
    session_short = session_ref[:SESSION_SHORT_CHARS] or "session"
    key_short = observer_key[:TAB_KEY_CHARS]
    return f"DXK {agent}{issue_part} {session_short} {key_short}"


def family_from_workspace_token(raw: object) -> str | None:
    """Read the DevXKit family token Herdr reports for a workspace."""
    if not isinstance(raw, dict):
        return None
    value = raw.get(FAMILY_TOKEN)
    return value if isinstance(value, str) and value else None


def _family_from_common_dir(common: str) -> RepoFamily:
    common_real = os.path.realpath(common)
    if Path(common_real).name == ".git":
        checkout = str(Path(common_real).parent)
        name = _clean_name(Path(checkout).name)
    else:
        checkout = common_real
        name = _clean_name(Path(common_real).name.removesuffix(".git"))
    return RepoFamily(
        family_key=common_real,
        canonical_checkout=checkout,
        name=name or "repo",
        identity=_identity(common_real),
        source="git-family",
    )


def _standalone_family(real: str) -> RepoFamily:
    name = _clean_name(Path(real).name) or "dir"
    return RepoFamily(
        family_key=f"standalone:{real}",
        canonical_checkout=real,
        name=name,
        identity=_identity(f"standalone:{real}"),
        source="standalone-dir",
    )


def _clean_name(raw: str) -> str:
    cleaned = _UNSAFE_NAME_RE.sub("-", raw.strip()).strip("-")
    return cleaned[:NAME_MAX_CHARS].strip("-")


def _identity(material: str) -> str:
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:IDENTITY_CHARS]
