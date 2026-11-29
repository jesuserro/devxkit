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
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .distribution import HerdrDeps, HerdrDistributionError, _run, default_herdr_deps

GIT_TIMEOUT = 10
NAME_MAX_CHARS = 24
IDENTITY_CHARS = 8
TAB_KEY_CHARS = 6
ISSUE_RE = re.compile(r"^[0-9]{1,8}$")
_UNSAFE_NAME_RE = re.compile(r"[\s/\\:\u0000-\u001f]+")
_ISSUE_TOKEN_RE = re.compile(r"^#[0-9]{1,8}$")
_KEY_FRAGMENT_RE = re.compile(r"^[0-9a-f]{6}$")
_AGENT_KIND_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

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


def family_label(family: RepoFamily, *, aliases: Mapping[str, str] | None = None) -> str:
    """Readable, collision-resistant workspace label for one family.

    A configured display alias (bound to the exact canonical checkout real
    path) is the whole label, so the sidebar leads with it; the configuration
    guarantees one label per family and a collision with a foreign workspace is
    refused at claim time. Without an alias the generic, historically stable
    shape stays, whose identity suffix keeps equal names separable.
    """
    if aliases:
        alias = aliases.get(family.canonical_checkout)
        if alias:
            return alias
    kind = FAMILY_LABEL_KINDS.get(family.source, "dir")
    return f"DXK {kind} {family.name} {family.identity}"


def tab_label(agent: str, observer_key: str, issue: str | None) -> str:
    """Concise deterministic per-session tab label.

    The label is display only: ``<agent>[ #issue] <key6>``, where the trailing
    fragment is the deterministic session key. It carries no ``DXK`` prefix (the
    owning space is DXK-marked; the tab belongs to the observed project), and
    reuse never trusts it alone: matching recognizes both this format and the
    historical ``DXK <agent> [#issue] <session8> <key6>`` shape through
    :func:`tab_identity_from_label`.
    """
    issue_part = f" #{issue}" if issue else ""
    key_short = observer_key[:TAB_KEY_CHARS]
    return f"{agent}{issue_part} {key_short}"


def tab_identity_from_label(label: object) -> tuple[str, str] | None:
    """Best-effort ``(agent, key6)`` identity parsed from any observer label.

    Accepts the current concise format and the historical DXK-prefixed format
    with or without an issue part, so tabs created before a DevXKit upgrade are
    still recognized (and never duplicated) after label formats change. The
    issue part is display metadata and is ignored. Anything unparseable is
    ``None``, never a guess.
    """
    if not isinstance(label, str):
        return None
    tokens = label.split()
    if tokens and tokens[0] == "DXK":
        tokens = tokens[1:]
    if len(tokens) >= 3 and _ISSUE_TOKEN_RE.match(tokens[1]):
        tokens = [tokens[0], *tokens[2:]]
    if len(tokens) == 3:  # historical format: agent, session8, key6
        agent, _session_short, key = tokens
    elif len(tokens) == 2:  # concise format: agent, key6
        agent, key = tokens
    else:
        return None
    if not _AGENT_KIND_RE.match(agent) or not _KEY_FRAGMENT_RE.match(key):
        return None
    return agent, key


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
