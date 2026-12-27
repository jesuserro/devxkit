from __future__ import annotations

import json
import os
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.delivery.cli import app
from devxkit.delivery.preflight import Verdict, build_delivery_preflight
from devxkit.main import app as devxkit

NOREPLY = "123+octocat@users.noreply.github.com"
PRIVATE = "sensitive@example.invalid"


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for key in os.environ:
        if key.startswith("GIT_") or key == "EMAIL":
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global-config"))
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Sensitive Name")
    git(root, "config", "user.email", NOREPLY)
    git(root, "remote", "add", "origin", "git@github.com:org/repo.git")
    git(root, "commit", "--allow-empty", "-m", "base")
    return root


@pytest.fixture
def github(repo, monkeypatch, tmp_path):
    base = git(repo, "rev-parse", "HEAD")
    body = {
        "user": {"login": "octocat", "email": PRIVATE},
        "repos/org/repo": {
            "full_name": "org/repo",
            "permissions": {"push": True},
            "default_branch": "main",
        },
        "repos/org/repo/branches/main": {"commit": {"sha": base}},
    }
    stub = tmp_path / "gh"
    stub.write_text(
        "#!/bin/sh\n"
        'test "$*" = "api --hostname github.com --method GET $6" || exit 99\n'
        'printf "%s\\n" "$6" >> "$PREFLIGHT_CALLS"\n'
        'case "$PREFLIGHT_FAILURE:$6" in\n'
        '  auth:user) echo "Bad credentials (HTTP 401)" >&2; exit 1 ;;\n'
        '  api:user|denied:repos/org/repo) echo "sensitive response (HTTP 403)" >&2; exit 1 ;;\n'
        "esac\n"
        'case "$6" in\n'
        '  user) printf "%s" "$PREFLIGHT_USER" ;;\n'
        '  repos/org/repo) printf "%s" "$PREFLIGHT_REPO" ;;\n'
        '  repos/org/repo/branches/main) printf "%s" "$PREFLIGHT_BRANCH" ;;\n'
        "  *) exit 99 ;;\n"
        "esac\n"
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    calls = tmp_path / "calls"
    monkeypatch.setenv("PREFLIGHT_CALLS", str(calls))
    for key, endpoint in zip(("USER", "REPO", "BRANCH"), body, strict=True):
        monkeypatch.setenv(f"PREFLIGHT_{key}", json.dumps(body[endpoint]))
    return calls


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }


def test_preflight_safe_history_redacted_and_read_only(repo, github, tmp_path, monkeypatch):
    git(repo, "commit", "--allow-empty", "-m", "ahead")
    global_config = tmp_path / "global-config"
    global_config.write_text("[user]\n\temail = global@example.invalid\n")
    before = snapshot(repo)
    monkeypatch.chdir(repo)
    result = CliRunner().invoke(app, ["preflight", "--json", "--github"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["account"] == "octocat"
    assert payload["github_privacy_setting"] == "unknown"
    assert payload["author"]["config_scopes"]["user.email"] == "local"
    assert payload["commits_examined"] == 1
    assert github.read_text().splitlines() == [
        "user",
        "repos/org/repo",
        "repos/org/repo/branches/main",
    ]
    assert snapshot(repo) == before
    assert global_config.read_text() == "[user]\n\temail = global@example.invalid\n"
    for secret in (PRIVATE, NOREPLY, "Sensitive Name", "global@example.invalid", str(tmp_path)):
        assert secret not in result.output


@pytest.mark.usefixtures("github")
def test_effective_role_overrides(repo, monkeypatch):
    git(repo, "config", "author.email", PRIVATE)
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "octocat@users.noreply.github.com")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", PRIVATE)
    report = build_delivery_preflight(repo, query_github=True)
    assert report.verdict == Verdict.UNKNOWN
    assert report.author.gh007.verdict == Verdict.PASS
    assert report.author.config_scopes["author.email"] == "local"
    assert report.author.environment_keys == ("GIT_AUTHOR_EMAIL",)
    assert report.committer.gh007.reason == "possible_private_email"
    assert PRIVATE not in json.dumps(asdict(report))


@pytest.mark.usefixtures("github")
def test_unusable_identity_holds(repo, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "malformed")
    report = build_delivery_preflight(repo, query_github=True)
    assert report.verdict == Verdict.HOLD
    assert report.committer.gh007.verdict == Verdict.HOLD


@pytest.mark.usefixtures("github")
def test_earlier_commit_with_private_email_is_unknown(repo, monkeypatch):
    with monkeypatch.context() as scoped:
        scoped.setenv("GIT_AUTHOR_EMAIL", PRIVATE)
        git(repo, "commit", "--allow-empty", "-m", "older")
    git(repo, "commit", "--allow-empty", "-m", "tip")
    report = build_delivery_preflight(repo, query_github=True)
    assert report.verdict == Verdict.UNKNOWN
    assert report.author.gh007.verdict == Verdict.PASS
    assert report.history.reason == "possible_private_historical_email"
    assert report.history_roles == ("author",)
    assert report.history_base == "github_default_branch"
    assert report.commits_examined == 2


@pytest.mark.parametrize(
    ("failure", "verdict", "auth"),
    [
        ("auth", Verdict.HOLD, Verdict.HOLD),
        ("api", Verdict.UNKNOWN, Verdict.UNKNOWN),
        ("denied", Verdict.UNKNOWN, Verdict.PASS),
    ],
)
@pytest.mark.usefixtures("github")
def test_api_failures(repo, monkeypatch, failure, verdict, auth):
    monkeypatch.setenv("PREFLIGHT_FAILURE", failure)
    report = build_delivery_preflight(repo, query_github=True)
    assert report.verdict == verdict
    assert report.authentication.verdict == auth
    assert report.repository_permission.verdict == Verdict.UNKNOWN
    assert "sensitive response" not in repr(report)


@pytest.mark.parametrize(("push", "expected"), [(False, Verdict.HOLD), (None, Verdict.UNKNOWN)])
@pytest.mark.usefixtures("github")
def test_repository_permission(repo, monkeypatch, push, expected):
    payload = json.loads(os.environ["PREFLIGHT_REPO"])
    payload["permissions"]["push"] = push
    monkeypatch.setenv("PREFLIGHT_REPO", json.dumps(payload))
    report = build_delivery_preflight(repo, query_github=True)
    assert report.verdict == expected
    assert report.repository_permission.verdict == expected


def test_default_is_offline_and_unknown(repo, github, monkeypatch):
    monkeypatch.chdir(repo)
    result = CliRunner().invoke(app, ["preflight"])
    assert result.exit_code == 2
    assert "Delivery preflight: UNKNOWN" in result.output
    assert not github.exists()


@pytest.mark.parametrize("stale_upstream", [False, True])
def test_linked_worktree_rebase_identity(repo, github, tmp_path, monkeypatch, stale_upstream):
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "-b", "topic", str(linked))
    (linked / "change").write_text("content")
    git(linked, "add", "change")
    git(linked, "commit", "-m", "topic")
    if stale_upstream:
        git(repo, "update-ref", "refs/remotes/origin/topic", "topic")
        git(linked, "branch", "--set-upstream-to=origin/topic")
    git(repo, "commit", "--allow-empty", "-m", "advance main")
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    monkeypatch.chdir(linked)
    with monkeypatch.context() as scoped:
        scoped.setenv("GIT_COMMITTER_EMAIL", PRIVATE)
        git(linked, "rebase", "main")
        assert build_delivery_preflight(linked).committer.gh007.reason == "possible_private_email"

    before = git(linked, "rev-parse", "HEAD")
    tree = git(linked, "rev-parse", "HEAD^{tree}")
    assert git(linked, "show", "-s", "--format=%ae %ce", "HEAD") == f"{NOREPLY} {PRIVATE}"
    runner = CliRunner()
    result = runner.invoke(devxkit, ["delivery", "preflight", "--json"])
    assert result.exit_code == 2
    assert PRIVATE not in result.output and NOREPLY not in result.output
    payload = json.loads(result.output)
    assert (
        payload["author"]["gh007"]["verdict"] == payload["committer"]["gh007"]["verdict"] == "pass"
    )
    assert payload["commits_examined"] == 1
    assert payload["history_base"] == "cached_origin"
    assert payload["history"]["reason"] == "possible_private_historical_email"
    assert payload["history_roles"] == ["committer"]
    assert "unpublished" in payload["remediation"]
    text = runner.invoke(devxkit, ["delivery", "preflight"])
    assert "unpublished" in text.output and PRIVATE not in text.output
    assert git(linked, "rev-parse", "HEAD") == before
    assert not github.exists()

    git(linked, "commit", "--amend", "--no-edit", "--reset-author")
    assert git(linked, "rev-parse", "HEAD") != before
    assert git(linked, "rev-parse", "HEAD^{tree}") == tree
    assert build_delivery_preflight(linked).history.verdict == Verdict.PASS


def test_cherry_pick_without_cached_base(repo, monkeypatch):
    git(repo, "switch", "-c", "source")
    with monkeypatch.context() as scoped:
        scoped.setenv("GIT_AUTHOR_EMAIL", PRIVATE)
        git(repo, "commit", "--allow-empty", "-m", "source")
    git(repo, "switch", "-c", "topic", "main")
    git(repo, "cherry-pick", "--allow-empty", "source")
    report = build_delivery_preflight(repo)
    assert report.author.gh007.verdict == Verdict.PASS
    assert report.committer.gh007.verdict == Verdict.PASS
    assert report.history_roles == ("author",)
    assert report.history_base == "head_only"
    assert report.commits_examined == 1
    assert PRIVATE not in repr(report)


def test_offline_history_uses_cached_main_without_origin_head(repo, monkeypatch):
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    with monkeypatch.context() as scoped:
        scoped.setenv("GIT_AUTHOR_EMAIL", PRIVATE)
        git(repo, "commit", "--allow-empty", "-m", "older")
    git(repo, "commit", "--allow-empty", "-m", "tip")
    report = build_delivery_preflight(repo)
    assert report.history_roles == ("author",)
    assert report.commits_examined == 2
    assert report.verdict == Verdict.UNKNOWN


def test_non_github_remote_skips_history_and_account(repo, github):
    git(repo, "remote", "set-url", "origin", "git@example.invalid:org/repo.git")
    report = build_delivery_preflight(repo, query_github=True)
    assert report.verdict == Verdict.HOLD
    assert report.account is None and report.remediation is None
    assert report.commits_examined == 0
    assert not github.exists()


@pytest.mark.usefixtures("github")
def test_unknown_remote_commit_does_not_trigger_fetch(repo, monkeypatch):
    monkeypatch.setenv("PREFLIGHT_BRANCH", json.dumps({"commit": {"sha": "1" * 40}}))
    report = build_delivery_preflight(repo, query_github=True)
    assert report.verdict == Verdict.UNKNOWN
    assert report.history.reason == "base_or_history_unavailable"
    assert report.commits_examined == 0


def test_multiple_push_urls_hold_without_contact(repo, github):
    git(repo, "config", "--add", "remote.origin.pushurl", "git@github.com:org/repo")
    git(repo, "config", "--add", "remote.origin.pushurl", "git@github.com:other/repo")
    report = build_delivery_preflight(repo, query_github=True)
    assert report.verdict == Verdict.HOLD
    assert not github.exists()


@pytest.mark.usefixtures("github")
def test_command_scope_config_is_effective(repo, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "committer.email")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", PRIVATE)
    report = build_delivery_preflight(repo, query_github=True)
    assert report.committer.config_scopes["committer.email"] == "command"
    assert report.committer.gh007.verdict == Verdict.UNKNOWN
    assert report.author.gh007.verdict == Verdict.PASS
    assert PRIVATE not in repr(report)


def test_missing_tools_hold(repo, monkeypatch):
    monkeypatch.setenv("PATH", str(repo))
    report = build_delivery_preflight(repo, query_github=True)
    assert report.verdict == Verdict.HOLD
    assert report.tools["git"].reason == "tool_missing"
    assert report.tools["gh"].reason == "tool_missing"
