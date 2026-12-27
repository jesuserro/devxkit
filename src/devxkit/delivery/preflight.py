"""Read-only delivery prerequisites with redacted identity evidence."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from urllib.parse import quote

from devxkit.agent.github import read_github_object

_NOREPLY = re.compile(
    r"(?:[1-9][0-9]*\+)?[a-z0-9]+(?:-[a-z0-9]+)*@users\.noreply\.github\.com", re.I | re.ASCII
)
_IDENT = re.compile(r"[^<>\n]+ <([^<>\n]*)> [0-9]+ [+-][0-9]{4}\n?")
_REPOSITORY = re.compile(
    r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
    r"([a-z0-9-]+/[a-z0-9_.-]+?)(?:\.git)?/?",
    re.I | re.ASCII,
)
_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_SCOPES = {"system", "global", "local", "worktree", "command"}
_HISTORY_LIMIT = 1000


class Verdict(StrEnum):
    PASS = "pass"
    HOLD = "hold"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Check:
    verdict: Verdict
    reason: str


@dataclass(frozen=True)
class Identity:
    gh007: Check
    config_scopes: dict[str, str]
    environment_keys: tuple[str, ...]


@dataclass(frozen=True)
class PreflightReport:
    verdict: Verdict
    tools: dict[str, Check]
    repository: Check
    author: Identity | None
    committer: Identity | None
    authentication: Check
    account: str | None
    repository_permission: Check
    history: Check
    commits_examined: int
    history_base: str
    history_roles: tuple[str, ...]
    remediation: str | None
    github_privacy_setting: Verdict = Verdict.UNKNOWN
    schema_version: int = 1


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_TRACE")}
    env.update(
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_GRAFT_FILE=os.devnull,
    )
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            env=env,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _stdout(cwd: Path, *args: str) -> str | None:
    result = _git(cwd, *args)
    return result.stdout if result is not None and result.returncode == 0 else None


def _email_risk(email: str) -> Check:
    if _NOREPLY.fullmatch(email):
        return Check(Verdict.PASS, "github_noreply")
    if not re.fullmatch(r"[^\s<>@]+@[^\s<>@]+", email):
        return Check(Verdict.HOLD, "missing_or_invalid_email")
    return Check(Verdict.UNKNOWN, "possible_private_email")


def _identity(cwd: Path, role: str) -> Identity:
    scopes = {}
    for key in (f"{role}.name", f"{role}.email", "user.name", "user.email", "user.useConfigOnly"):
        result = _git(cwd, "config", "--null", "--show-scope", "--get", key)
        if result is not None and result.returncode == 1:
            continue
        scope = result.stdout.partition("\0")[0] if result and result.returncode == 0 else ""
        scopes[key] = scope if scope in _SCOPES else "unknown"
    override_keys = (f"GIT_{role.upper()}_NAME", f"GIT_{role.upper()}_EMAIL", "EMAIL")
    ident = _git(cwd, "var", f"GIT_{role.upper()}_IDENT")
    match = _IDENT.fullmatch(ident.stdout) if ident and ident.returncode == 0 else None
    if match:
        check = _email_risk(match[1])
    elif ident is None:
        check = Check(Verdict.UNKNOWN, "identity_probe_unavailable")
    else:
        check = Check(Verdict.HOLD, "effective_identity_unavailable")
    return Identity(check, scopes, tuple(key for key in override_keys if key in os.environ))


def _local_base(cwd: Path) -> str | None:
    for ref in ("refs/remotes/origin/HEAD", "refs/remotes/origin/main"):
        sha = (_stdout(cwd, "rev-parse", "--verify", ref) or "").strip()
        if _SHA.fullmatch(sha):
            return sha
    return None


def _history(cwd: Path, base: str | None) -> tuple[Check, int, tuple[str, ...]]:
    shallow = _stdout(cwd, "rev-parse", "--is-shallow-repository")
    head = (_stdout(cwd, "rev-parse", "--verify", "HEAD") or "").strip()
    if not _SHA.fullmatch(head) or (base and shallow != "false\n"):
        return Check(Verdict.UNKNOWN, "incomplete_local_history"), 0, ()
    output = _stdout(
        cwd,
        "log",
        "--no-show-signature",
        "--no-notes",
        "--no-decorate",
        "--no-patch",
        "-z",
        f"--max-count={_HISTORY_LIMIT + 1 if base else 1}",
        "--format=%ae%x00%ce",
        f"{base}..{head}" if base else head,
        "--",
    )
    if output is None:
        return Check(Verdict.UNKNOWN, "base_or_history_unavailable"), 0, ()
    emails = output.removesuffix("\0").split("\0") if output else []
    if len(emails) % 2:
        return Check(Verdict.UNKNOWN, "invalid_history_evidence"), 0, ()
    count = len(emails) // 2
    examined = min(count, _HISTORY_LIMIT)
    checks = [_email_risk(email) for email in emails[: 2 * examined]]
    roles = tuple(
        role
        for offset, role in enumerate(("author", "committer"))
        if any(check.verdict != Verdict.PASS for check in checks[offset::2])
    )
    if any(check.verdict == Verdict.HOLD for check in checks):
        return Check(Verdict.HOLD, "invalid_historical_identity"), examined, roles
    if count > _HISTORY_LIMIT:
        return Check(Verdict.UNKNOWN, "history_limit_exceeded"), _HISTORY_LIMIT, roles
    if any(check.verdict == Verdict.UNKNOWN for check in checks):
        return Check(Verdict.UNKNOWN, "possible_private_historical_email"), examined, roles
    if not base:
        return Check(Verdict.UNKNOWN, "local_base_unavailable"), examined, ()
    reason = "branch_range_uses_github_noreply" if count else "branch_range_empty"
    return Check(Verdict.PASS, reason), examined, ()


def _github(cwd: Path, repo: str) -> tuple[Check, str | None, Check, str | None]:
    account, denied = read_github_object(cwd, "user")
    login = account.get("login") if account else None
    if not isinstance(login, str) or not re.fullmatch(r"[a-zA-Z0-9-]+(?:\[bot\])?", login):
        auth = (
            Check(Verdict.HOLD, "github_authentication_required")
            if denied
            else Check(Verdict.UNKNOWN, "github_account_unavailable")
        )
        unavailable = Check(Verdict.UNKNOWN, "github_account_unverified")
        return auth, None, unavailable, None

    auth = Check(Verdict.PASS, "github_account_observed")
    payload, _ = read_github_object(cwd, f"repos/{repo}")
    full_name = payload.get("full_name") if payload else None
    if payload is None or not isinstance(full_name, str) or full_name.lower() != repo.lower():
        unavailable = Check(Verdict.UNKNOWN, "github_repository_unverified")
        return auth, login, unavailable, None

    permissions = payload.get("permissions")
    push = permissions.get("push") if isinstance(permissions, dict) else None
    if payload.get("archived") is True or payload.get("disabled") is True or push is False:
        permission = Check(Verdict.HOLD, "repository_write_unavailable")
    elif push is True:
        permission = Check(Verdict.PASS, "repository_push_permission_reported")
    else:
        permission = Check(Verdict.UNKNOWN, "repository_push_permission_unverified")

    branch = payload.get("default_branch")
    if (
        isinstance(branch, str)
        and _stdout(cwd, "check-ref-format", f"refs/heads/{branch}") is not None
    ):
        ref, _ = read_github_object(cwd, f"repos/{repo}/branches/{quote(branch, safe='')}")
        commit = ref.get("commit") if ref else None
        base = commit.get("sha") if isinstance(commit, dict) else None
        if isinstance(base, str) and _SHA.fullmatch(base):
            return auth, login, permission, base
    return auth, login, permission, None


def build_delivery_preflight(cwd: Path, *, query_github: bool = False) -> PreflightReport:
    tools = {
        tool: Check(Verdict.PASS, "tool_present")
        if shutil.which(tool)
        else Check(Verdict.HOLD, "tool_missing")
        for tool in ("git", "gh")
    }
    skipped = Check(Verdict.UNKNOWN, "github_probe_skipped")
    auth = permission = history = skipped
    account = None
    commits_examined = 0
    history_base = "unavailable"
    history_roles = ()
    remediation = None
    author = committer = None
    inside = (
        _stdout(cwd, "rev-parse", "--is-inside-work-tree")
        if tools["git"].verdict == Verdict.PASS
        else None
    )
    if inside != "true\n":
        repository = Check(Verdict.HOLD, "git_worktree_required")
    else:
        author = _identity(cwd, "author")
        committer = _identity(cwd, "committer")
        remote = _stdout(cwd, "remote", "get-url", "--push", "--all", "origin")
        match = _REPOSITORY.fullmatch((remote or "").rstrip("\n"))
        if match is None or match[1].split("/")[1] in {".", ".."}:
            repository = Check(Verdict.HOLD, "single_github_origin_push_url_required")
        else:
            repository = Check(Verdict.PASS, "github_origin_push_url_observed")
            base = None
            if query_github and tools["gh"].verdict == Verdict.PASS:
                auth, account, permission, base = _github(cwd, match[1])
            if base:
                history_base = "github_default_branch"
            else:
                base = _local_base(cwd)
                history_base = "cached_origin" if base else "head_only"
            history, commits_examined, history_roles = _history(cwd, base)
            if (
                query_github
                and history_base != "github_default_branch"
                and history.verdict == Verdict.PASS
            ):
                history = Check(Verdict.UNKNOWN, "default_branch_tip_unverified")
            if history_roles or any(
                identity.gh007.verdict != Verdict.PASS for identity in (author, committer)
            ):
                remediation = (
                    "Verify both Git identities against the approved GitHub noreply address. "
                    "Correct only confirmed unpublished commits with operator approval, "
                    "compare exact tree hashes and rerun preflight before pushing."
                )

    checks = [*tools.values(), repository, auth, permission, history]
    if author is not None and committer is not None:
        checks.extend((author.gh007, committer.gh007))
    verdicts = {check.verdict for check in checks}
    verdict = next(
        status for status in (Verdict.HOLD, Verdict.UNKNOWN, Verdict.PASS) if status in verdicts
    )
    return PreflightReport(
        verdict,
        tools,
        repository,
        author,
        committer,
        auth,
        account,
        permission,
        history,
        commits_examined,
        history_base,
        history_roles,
        remediation,
    )


def render_delivery_preflight(report: PreflightReport) -> str:
    lines = [f"Delivery preflight: {report.verdict.upper()}"]
    checks = {
        **report.tools,
        "repository": report.repository,
        "github auth": report.authentication,
        "repository permission": report.repository_permission,
        "branch history": report.history,
    }
    for role, identity in (("author", report.author), ("committer", report.committer)):
        if identity:
            checks[role] = identity.gh007
    lines.extend(
        f"  {name}: {check.verdict.upper()} ({check.reason})" for name, check in checks.items()
    )
    for role, identity in (("author", report.author), ("committer", report.committer)):
        if identity:
            sources = [f"{key}={scope}" for key, scope in identity.config_scopes.items()]
            sources.extend(identity.environment_keys)
            lines.append(
                f"  {role} config scopes and environment keys: {', '.join(sources) or 'none'}"
            )
    lines.append(f"  GitHub account: {report.account or 'unverified'}")
    lines.append(f"  History base: {report.history_base}")
    lines.append(f"  Commits examined: {report.commits_examined}")
    if report.history_roles:
        lines.append(f"  History roles to review: {', '.join(report.history_roles)}")
    if report.remediation:
        lines.append(f"  {report.remediation}")
    lines.append("  GitHub push privacy setting: unknown")
    return "\n".join(lines)
