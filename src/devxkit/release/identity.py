"""Read-only tagger identity evidence for annotated release tags.

An annotated tag carries its own tagger identity. GitHub rejects a push that
would publish a private address (GH007), so the release contract verifies the
identity that would sign the tag instead of trusting commit configuration.

Every value here is typed and redacted. Reports carry verdicts, reason codes and
the names of configuration or environment sources; never an address, a name or
a subprocess diagnostic.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

Probe = Callable[[list[str], Path], subprocess.CompletedProcess[str]]

ACCOUNT_PROBE = ["gh", "api", "--hostname", "github.com", "--method", "GET", "user"]
TAGGER_PROBE = ["git", "var", "GIT_COMMITTER_IDENT"]
_TAG_FORMAT = "--format=%(objecttype)%00%(objectname)%00%(taggeremail)"
_CONFIG_KEYS = ("committer.email", "user.email")
_ENVIRONMENT_KEYS = ("GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL")
_SCOPES = frozenset({"system", "global", "local", "worktree", "command"})
_SHA = re.compile(r"[0-9a-f]{40}")
_LOGIN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*", re.ASCII | re.IGNORECASE)
_NOREPLY = re.compile(
    r"(?:(?P<user_id>[1-9][0-9]*)\+)?(?P<login>[a-z0-9]+(?:-[a-z0-9]+)*)"
    r"@users\.noreply\.github\.com",
    re.ASCII | re.IGNORECASE,
)
_IDENT = re.compile(r"[^<>\n]+ <(?P<email>[^<>\n]*)> [0-9]+ [+-][0-9]{4}\n?")


class Verdict(StrEnum):
    PASS = "PASS"
    HOLD = "HOLD"


class Reason(StrEnum):
    """Typed explanation of a tagger identity verdict."""

    ACCOUNT_NOREPLY = "tagger_is_account_noreply"
    SCOPED_NOREPLY = "tagger_is_scoped_account_noreply"
    LOCAL_TAG_NOREPLY = "local_tag_tagger_is_account_noreply"
    LOCAL_TAG_LIGHTWEIGHT = "local_tag_has_no_tagger"
    TAGGER_UNAVAILABLE = "effective_tagger_unavailable"
    TAGGER_NOT_NOREPLY = "tagger_email_is_not_github_noreply"
    ACCOUNT_MISMATCH = "tagger_is_another_github_account"
    ACCOUNT_UNVERIFIED = "github_account_unverified"


@dataclass(frozen=True)
class GitHubAccount:
    """Authenticated GitHub.com account. Profile addresses are never read."""

    login: str
    user_id: int | None

    @property
    def noreply_address(self) -> str | None:
        """The documented ``ID+login`` noreply address, when the ID is known."""
        if self.user_id is None:
            return None
        return f"{self.user_id}+{self.login}@users.noreply.github.com"


@dataclass(frozen=True)
class ScopedTagger:
    """Tagger identity applied to one ``git tag`` command through its environment."""

    name: str
    email: str

    def environment(self) -> dict[str, str]:
        return {"GIT_COMMITTER_NAME": self.name, "GIT_COMMITTER_EMAIL": self.email}


@dataclass(frozen=True)
class TaggerIdentity:
    """Redacted verdict for the identity that signs, or would sign, a tag."""

    verdict: Verdict
    reason: Reason
    config_scopes: dict[str, str] = field(default_factory=dict)
    environment_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class LocalTag:
    """An existing local tag ref: its exact object and a redacted tagger verdict."""

    object: str
    tagger: TaggerIdentity


def read_github_account(run: Probe, root: Path) -> GitHubAccount | None:
    """Read the authenticated GitHub.com login; ``None`` when it is not verifiable."""
    result = run(ACCOUNT_PROBE, root)
    if result.returncode != 0:
        return None
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    login = payload.get("login") if isinstance(payload, dict) else None
    user_id = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(login, str) or not _LOGIN.fullmatch(login):
        return None
    # A usable ID is a positive integer; ``bool`` is an ``int`` subclass, so
    # compare the exact type. Anything else leaves the ID unknown.
    valid_id = type(user_id) is int and user_id > 0
    return GitHubAccount(login=login, user_id=user_id if valid_id else None)


def read_effective_tagger(run: Probe, root: Path, account: GitHubAccount | None) -> TaggerIdentity:
    """Inspect the identity Git would use to sign an annotated tag right now.

    ``git var`` resolves configuration, command scope and environment overrides.
    Only the names of influencing sources are reported.
    """
    scopes: dict[str, str] = {}
    for key in _CONFIG_KEYS:
        result = run(["git", "config", "--null", "--show-scope", "--get", key], root)
        if result.returncode == 1:
            continue
        scope = result.stdout.partition("\0")[0] if result.returncode == 0 else ""
        scopes[key] = scope if scope in _SCOPES else "unknown"
    keys = tuple(key for key in _ENVIRONMENT_KEYS if key in os.environ)
    ident = run(TAGGER_PROBE, root)
    match = _IDENT.fullmatch(ident.stdout) if ident.returncode == 0 else None
    if match is None:
        return TaggerIdentity(Verdict.HOLD, Reason.TAGGER_UNAVAILABLE, scopes, keys)
    verdict, reason = _classify(match["email"], account)
    return TaggerIdentity(verdict, reason, scopes, keys)


def read_local_tag(
    run: Probe, root: Path, tag: str, account: GitHubAccount | None
) -> LocalTag | None:
    """Read a local tag ref and classify its tagger; ``None`` when it is unreadable."""
    kind, object_name, email = _read_tag_ref(run, root, tag)
    if not kind:
        return None
    if kind == "commit":
        identity = TaggerIdentity(Verdict.PASS, Reason.LOCAL_TAG_LIGHTWEIGHT)
    else:
        verdict, reason = _classify(email, account)
        identity = TaggerIdentity(verdict, reason)
    return LocalTag(object=object_name, tagger=identity)


def replacement_tagger(
    run: Probe,
    root: Path,
    account: GitHubAccount | None,
    *,
    scoped: bool,
) -> tuple[TaggerIdentity, ScopedTagger | None]:
    """Resolve the identity for a tag this command creates.

    ``scoped`` derives a command-scoped noreply tagger from the verified account
    and leaves Git configuration untouched. Otherwise the effective Git identity
    must already be a verified noreply address for that account.
    """
    if not scoped:
        return read_effective_tagger(run, root, account), None
    address = account.noreply_address if account is not None else None
    if account is None or address is None:
        return TaggerIdentity(Verdict.HOLD, Reason.ACCOUNT_UNVERIFIED), None
    identity = TaggerIdentity(Verdict.PASS, Reason.SCOPED_NOREPLY)
    return identity, ScopedTagger(name=account.login, email=address)


def _read_tag_ref(run: Probe, root: Path, tag: str) -> tuple[str, str, str]:
    """Return ``(object type, object, tagger address)`` of a local tag ref.

    The address is returned for comparison only. Callers classify it and never
    place it in a report.
    """
    result = run(["git", "for-each-ref", _TAG_FORMAT, f"refs/tags/{tag}"], root)
    kind, _, rest = result.stdout.rstrip("\n").partition("\0")
    object_name, separated, email = rest.partition("\0")
    if (
        result.returncode != 0
        or not separated
        or not _SHA.fullmatch(object_name)
        or kind not in {"commit", "tag"}
    ):
        return "", "", ""
    return kind, object_name, email.strip("<>")


def _classify(email: str, account: GitHubAccount | None) -> tuple[Verdict, Reason]:
    match = _NOREPLY.fullmatch(email)
    if match is None:
        return Verdict.HOLD, Reason.TAGGER_NOT_NOREPLY
    if account is None:
        return Verdict.HOLD, Reason.ACCOUNT_UNVERIFIED
    if match["login"].lower() != account.login.lower():
        return Verdict.HOLD, Reason.ACCOUNT_MISMATCH
    if match["user_id"] is not None:
        # The modern address names an account ID. An unknown ID cannot confirm
        # it, so it must never validate an arbitrary one.
        if account.user_id is None:
            return Verdict.HOLD, Reason.ACCOUNT_UNVERIFIED
        if match["user_id"] != str(account.user_id):
            return Verdict.HOLD, Reason.ACCOUNT_MISMATCH
    return Verdict.PASS, Reason.ACCOUNT_NOREPLY
