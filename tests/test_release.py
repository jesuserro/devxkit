from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from devxkit.release.core import (
    HoldCode,
    ReleaseError,
    ReleaseHold,
    ReleaseState,
    _run,
    build_release_plan,
    execute_release_plan,
    parse_version,
    render_release_plan,
)
from devxkit.release.identity import (
    GitHubAccount,
    Reason,
    ScopedTagger,
    Verdict,
    read_effective_tagger,
    read_local_tag,
)
from tests.cli_assertions import assert_command_options

REPO_ROOT = Path(__file__).resolve().parents[1]

runner = CliRunner()
HEAD = "a" * 40
TAG = "v0.3.0"
TAG_OBJECT = "d" * 40
NOREPLY = "123+octocat@users.noreply.github.com"
PRIVATE = "sensitive@example.invalid"
ACCOUNT = json.dumps({"login": "octocat", "id": 123})
ORIGIN = "https://operator:ghp_secret@github.com/example/repo.git"
GH007 = (
    "To https://operator:ghp_secret@github.com/example/repo.git\n"
    "remote: error: GH007: Your push would publish a private email address.\n"
    f"remote: address {PRIVATE}\n"
    " ! [remote rejected] v0.3.0 -> v0.3.0 (push declined due to email privacy constraints)\n"
)
TAG_REF_FORMAT = "--format=%(objecttype)%00%(objectname)%00%(taggeremail)"
PUSH = ["git", "-c", "remote.origin.mirror=false", "push", "--no-follow-tags", "origin"]
MUTATIONS = (
    "git tag -a",
    "git -c remote.origin.mirror=false push",
    "gh release create",
    "git update-ref",
)
RELEASE = [
    "gh",
    "release",
    "create",
    TAG,
    "--repo",
    "example/repo",
    "--title",
    "Release v0.3.0",
    "--notes-file",
    "releases/v0.3.0.md",
    "--verify-tag",
]


class FakeRunner:
    """Synthetic Git and GitHub state machine. It never runs a real command."""

    def __init__(
        self,
        root: Path,
        *,
        branch: str = "main",
        dirty: bool = False,
        origin: str = ORIGIN,
        origin_head: str = HEAD,
        merged_tags: tuple[str, ...] = ("v0.2.0",),
        local_tag_head: str | None = None,
        local_tag_tagger: str | None = PRIVATE,
        remote_tag_head: str | None = None,
        release_exists: bool = False,
        auth: bool = True,
        account: str | None = ACCOUNT,
        tagger: str | None = PRIVATE,
        scopes: dict[str, str] | None = None,
        tag_signers: tuple[str | None, ...] = (),
        push_errors: tuple[str, ...] = (),
        cas_fails: bool = False,
        tag_fails: bool = False,
        release_fails: bool = False,
        ls_remote_fails: bool = False,
        after_failed_push: object = None,
        main_ls_remote: str | None = None,
        main_fails: bool = False,
        repo_name: str | None = "example/repo",
        intercept: object = None,
        push_origin: str | None = None,
        tags_ls_remote: str | None = None,
        remote_tag_object: str | None = None,
    ) -> None:
        self.root = root
        self.branch = branch
        self.dirty = dirty
        self.origin = origin
        self.fetch_urls = [origin]
        self.push_urls = [origin if push_origin is None else push_origin]
        self.origin_head = origin_head
        self.merged_tags = merged_tags
        self.local_tag_head = local_tag_head
        self.local_tag_tagger = local_tag_tagger if local_tag_head is not None else None
        self.local_tag_object = (
            (TAG_OBJECT if local_tag_tagger is not None else local_tag_head)
            if local_tag_head is not None
            else None
        )
        self.remote_tag_head = remote_tag_head
        self.remote_tag_object = remote_tag_object or ("f" * 40 if remote_tag_head else None)
        self.tags_ls_remote = tags_ls_remote
        self.release_exists = release_exists
        self.auth = auth
        self.account = account
        self.tagger = tagger
        self.scopes = {"user.email": "global"} if scopes is None else scopes
        self.tag_signers = list(tag_signers)
        self.push_errors = list(push_errors)
        self.cas_fails = cas_fails
        self.tag_fails = tag_fails
        self.release_fails = release_fails
        self.ls_remote_fails = ls_remote_fails
        self.after_failed_push = after_failed_push
        self.main_ls_remote = main_ls_remote
        self.main_fails = main_fails
        self.repo_name = repo_name
        self.intercept = intercept
        self.head = HEAD
        self.pushes: list[list[str]] = []
        self.objects = iter(f"{number:040x}" for number in range(0xD0, 0xE0))
        self.created_objects: list[str] = []
        self.calls: list[list[str]] = []
        self.environments: list[dict[str, str] | None] = []

    def __call__(
        self, argv: list[str], cwd: Path, *, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        self.cwd = cwd
        self.environments.append(dict(env) if env else None)
        if self.intercept is not None:
            self.intercept(argv)
        command = tuple(argv)
        if command == ("git", "rev-parse", "--show-toplevel"):
            return self._result(argv, stdout=f"{self.root}\n")
        if command == ("git", "rev-parse", "HEAD"):
            return self._result(argv, stdout=f"{self.head}\n")
        if command == ("git", "symbolic-ref", "--short", "-q", "HEAD"):
            return self._result(argv, stdout=f"{self.branch}\n")
        if command == ("git", "status", "--porcelain"):
            return self._result(argv, stdout=" M tracked.txt\n" if self.dirty else "")
        if command in {
            ("git", "remote", "get-url", "--all", "origin"),
            ("git", "remote", "get-url", "--push", "--all", "origin"),
        }:
            urls = self.fetch_urls if "--push" not in command else self.push_urls
            return self._result(argv, stdout="".join(f"{url}\n" for url in urls))
        if command == ("git", "ls-remote", "origin", "refs/heads/main"):
            if self.main_fails:
                return self._result(argv, returncode=128, stderr=f"fatal: {ORIGIN}\n")
            if self.main_ls_remote is not None:
                return self._result(argv, stdout=self.main_ls_remote)
            return self._result(argv, stdout=f"{self.origin_head}\trefs/heads/main\n")
        if command in {
            (
                "git",
                "tag",
                "--merged",
                "HEAD",
                "--sort=-version:refname",
                "--list",
                "v[0-9]*",
            ),
            ("git", "tag", "--merged", "HEAD"),
        }:
            return self._result(argv, stdout="\n".join(self.merged_tags) + "\n")
        if command == ("git", "rev-parse", "--verify", "--quiet", f"refs/tags/{TAG}^{{}}"):
            if self.local_tag_head is None:
                return self._result(argv, returncode=1)
            return self._result(argv, stdout=f"{self.local_tag_head}\n")
        if command == (
            "git",
            "ls-remote",
            "--tags",
            "origin",
            f"refs/tags/{TAG}",
            f"refs/tags/{TAG}^{{}}",
        ):
            if self.ls_remote_fails:
                return self._result(argv, returncode=128, stderr="fatal: remote error\n")
            if self.tags_ls_remote is not None:
                return self._result(argv, stdout=self.tags_ls_remote)
            if self.remote_tag_head is None:
                return self._result(argv)
            raw = self.remote_tag_object
            rows = f"{raw}\trefs/tags/{TAG}\n"
            if raw != self.remote_tag_head:
                rows += f"{self.remote_tag_head}\trefs/tags/{TAG}^{{}}\n"
            return self._result(argv, stdout=rows)
        return self._late(argv, command)

    def _late(self, argv: list[str], command: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        if command == ("gh", "auth", "status"):
            return self._result(argv) if self.auth else self._result(argv, returncode=1)
        if command == ("gh", "api", "--hostname", "github.com", "--method", "GET", "user"):
            if self.account is None:
                return self._result(argv, returncode=1, stderr="Bad credentials (HTTP 401)\n")
            return self._result(argv, stdout=f"{self.account}\n")
        if command == ("gh", "repo", "view", "example/repo", "--json", "nameWithOwner"):
            if self.repo_name is None:
                return self._result(argv, returncode=1, stderr="not found\n")
            return self._result(argv, stdout=json.dumps({"nameWithOwner": self.repo_name}))
        if command == (
            "gh",
            "release",
            "view",
            TAG,
            "--repo",
            "example/repo",
            "--json",
            "tagName,url",
        ):
            if self.release_exists:
                return self._result(
                    argv,
                    stdout=json.dumps({"tagName": TAG, "url": "https://example.test/v0.3.0"}),
                )
            return self._result(argv, returncode=1, stderr="release not found\n")
        if command[:3] == ("git", "config", "--null"):
            if command[-1] not in self.scopes:
                return self._result(argv, returncode=1)
            return self._result(argv, stdout=f"{self.scopes[command[-1]]}\0{PRIVATE}\0")
        if command == ("git", "var", "GIT_COMMITTER_IDENT"):
            if self.tagger is None:
                return self._result(
                    argv,
                    returncode=128,
                    stderr=f"fatal: empty ident name (for <{PRIVATE}>) not allowed\n",
                )
            return self._result(argv, stdout=f"Fixture <{self.tagger}> 1797148067 +0100\n")
        return self._mutation(argv, command)

    def _mutation(
        self, argv: list[str], command: tuple[str, ...]
    ) -> subprocess.CompletedProcess[str]:
        env = self.environments[-1]
        if command[:2] == ("git", "for-each-ref"):
            if self.local_tag_head is None:
                return self._result(argv)
            if self.local_tag_tagger is None:
                return self._result(argv, stdout=f"commit\0{self.local_tag_head}\0\n")
            return self._result(
                argv,
                stdout=f"tag\0{self.local_tag_object}\0<{self.local_tag_tagger}>\n",
            )
        if command[:4] == ("git", "update-ref", "-d", f"refs/tags/{TAG}"):
            if self.cas_fails:
                return self._result(argv, returncode=1, stderr="cannot lock ref\n")
            self.local_tag_head = self.local_tag_tagger = self.local_tag_object = None
            return self._result(argv)
        if command[:3] == ("git", "tag", "-a"):
            if self.tag_fails:
                return self._result(
                    argv,
                    returncode=128,
                    stderr=f"fatal: unable to auto-detect email address (got '{PRIVATE}')\n",
                )
            signer = (
                self.tag_signers.pop(0)
                if self.tag_signers
                else (env or {}).get("GIT_COMMITTER_EMAIL", self.tagger)
            )
            self.local_tag_head = command[-1]
            self.local_tag_object = next(self.objects)
            self.created_objects.append(self.local_tag_object)
            self.local_tag_tagger = signer
            return self._result(argv)
        if command[:6] == tuple(PUSH):
            assert "--force" not in command and "-f" not in command
            current = self.local_tag_object or self.local_tag_head
            assert command[6] == f"{current}:refs/tags/{TAG}", command
            self.pushes.append(argv)
            if self.push_errors:
                error = self.push_errors.pop(0)
                if self.after_failed_push is not None:
                    self.after_failed_push()
                return self._result(argv, returncode=1, stderr=error)
            self.remote_tag_head = HEAD
            self.remote_tag_object = current
            return self._result(argv)
        if command[:3] == ("gh", "release", "create"):
            if self.release_fails:
                return self._result(argv, returncode=1, stderr=f"HTTP 422: {PRIVATE}\n")
            self.release_exists = True
            return self._result(argv)
        raise AssertionError(f"unexpected command: {argv!r} cwd={self.cwd!r}")

    @staticmethod
    def _result(
        argv: list[str],
        *,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def _build(fake: FakeRunner, **options: object):
    return build_release_plan(
        fake.root, "0.3.0", runner=fake, which=lambda name: "/bin/" + name, **options
    )


def _plan(tmp_path: Path, *, notes: bool = True, **runner_options: object):
    root = tmp_path / "repo"
    root.mkdir()
    if notes:
        release_notes = root / "releases" / f"{TAG}.md"
        release_notes.parent.mkdir()
        release_notes.write_text(f"# Release {TAG}\n", encoding="utf-8")
    fake = FakeRunner(root, **runner_options)
    return _build(fake), fake


def _mutations(fake: FakeRunner) -> list[list[str]]:
    return [
        call for call in fake.calls if any(" ".join(call).startswith(name) for name in MUTATIONS)
    ]


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for key in [key for key in os.environ if key.startswith("GIT_") or key == "EMAIL"]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global-config"))
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Sensitive Name")
    git(root, "config", "user.email", PRIVATE)
    git(root, "commit", "--allow-empty", "-m", "base")
    return root


# ------------------------------------------------------------- existing contract


@pytest.mark.parametrize("version", ("v0.3.0", "0.3", "foo", "0.3.0-beta"))
def test_version_parser_rejects_non_stable_semver(version: str) -> None:
    with pytest.raises(ReleaseError, match=re.escape("MAJOR.MINOR.PATCH")):
        parse_version(version)


def test_version_parser_builds_canonical_tag_and_notes() -> None:
    parsed = parse_version("0.3.0")
    assert parsed.value == "0.3.0"
    assert parsed.tag == TAG
    assert parsed.notes_path == Path("releases/v0.3.0.md")


@pytest.mark.parametrize(
    ("options", "blocker"),
    [
        ({"branch": "feature/work"}, "current branch must be main"),
        ({"dirty": True}, "working tree must be clean"),
        ({"origin_head": "b" * 40}, "HEAD must equal live origin/main"),
    ],
)
def test_plan_blocks_unsafe_repository_state(tmp_path: Path, options: dict, blocker: str) -> None:
    plan, _ = _plan(tmp_path, tagger=NOREPLY, **options)
    assert plan.can_create is False
    assert any(blocker in item for item in plan.blockers)


def test_plan_requires_reviewed_release_notes(tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, notes=False, tagger=NOREPLY)
    assert plan.release_notes_present is False
    assert plan.can_create is False
    assert any("release notes" in item for item in plan.blockers)


def test_fresh_plan_is_read_only_and_lists_exact_operations(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    assert plan.state is ReleaseState.FRESH
    assert plan.previous_tag == "v0.2.0"
    assert plan.can_create is True
    assert plan.planned_operations == (
        "git tag -a v0.3.0 -m 'Release v0.3.0' <HEAD>",
        "git push origin <created tag object>:refs/tags/v0.3.0 (no force)",
        "gh release create v0.3.0 --title 'Release v0.3.0' "
        "--notes-file releases/v0.3.0.md --verify-tag",
    )
    assert _mutations(fake) == []


def test_previous_tag_uses_highest_lower_stable_semver_and_ignores_legacy_tags(
    tmp_path: Path,
) -> None:
    plan, _ = _plan(
        tmp_path,
        tagger=NOREPLY,
        merged_tags=(
            "v2026.06.06_2316",
            "v0.3.0",
            "v0.2.0",
            "v0.3.0-rc.1",
            "v0.1.0",
        ),
    )

    assert plan.previous_tag == "v0.2.0"


def test_fresh_create_uses_annotated_tag_then_exact_push_then_gh(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    fake.calls.clear()
    fake.environments.clear()
    assert execute_release_plan(plan, runner=fake) == (
        ("git", "tag", "-a", TAG, "-m", "Release v0.3.0", HEAD),
        (*PUSH, f"{fake.created_objects[0]}:refs/tags/{TAG}"),
        tuple(RELEASE),
    )
    assert _mutations(fake) == [
        ["git", "tag", "-a", TAG, "-m", "Release v0.3.0", HEAD],
        [*PUSH, f"{fake.created_objects[0]}:refs/tags/{TAG}"],
        RELEASE,
    ]
    assert all(env is None for env in fake.environments)


def test_remote_tag_at_head_is_resumable_with_gh_only(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=PRIVATE, local_tag_head=HEAD, remote_tag_head=HEAD)
    assert plan.state is ReleaseState.RESUMABLE
    assert plan.tagger is None
    fake.calls.clear()
    execute_release_plan(plan, runner=fake)
    assert _mutations(fake) == [RELEASE]


def test_local_lightweight_tag_at_head_pushes_tag_then_creates_release(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD, local_tag_tagger=None)
    assert plan.state is ReleaseState.LOCAL_TAG_ONLY
    assert plan.tagger.reason is Reason.LOCAL_TAG_LIGHTWEIGHT
    fake.calls.clear()
    execute_release_plan(plan, runner=fake)
    assert _mutations(fake) == [[*PUSH, f"{HEAD}:refs/tags/{TAG}"], RELEASE]


def test_tag_conflict_blocks_with_zero_mutation(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, remote_tag_head="c" * 40)
    assert plan.state is ReleaseState.CONFLICT
    assert plan.can_create is False
    fake.calls.clear()
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)
    assert fake.calls == []


def test_existing_release_is_safe_noop(tmp_path: Path) -> None:
    plan, fake = _plan(
        tmp_path,
        local_tag_head=HEAD,
        remote_tag_head=HEAD,
        release_exists=True,
    )
    assert plan.state is ReleaseState.ALREADY_RELEASED
    assert plan.can_create is False
    fake.calls.clear()
    assert execute_release_plan(plan, runner=fake) == ()
    assert fake.calls == []


def test_plan_output_never_shows_origin_credentials(tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, tagger=NOREPLY)
    assert "Repository: https://github.com/example/repo.git" in render_release_plan(plan)
    assert "ghp_secret" not in render_release_plan(plan)


# --------------------------------------------------------- tagger identity preflight


def test_private_tagger_holds_and_is_never_printed(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path)
    assert plan.state is ReleaseState.FRESH
    assert plan.can_create is False
    assert plan.tagger.verdict is Verdict.HOLD
    assert plan.tagger.reason is Reason.TAGGER_NOT_NOREPLY
    blocker = next(item for item in plan.blockers if item.startswith("tagger identity HOLD"))
    assert "tagger_email_is_not_github_noreply" in blocker
    assert "--tagger-noreply" in blocker
    rendered = render_release_plan(plan)
    assert "Tagger identity: HOLD (tagger_email_is_not_github_noreply)" in rendered
    assert "Tagger identity sources: user.email=global" in rendered
    assert "Tag recovery authorization: NO" in rendered
    for secret in (PRIVATE, "sensitive", "Fixture"):
        assert secret not in rendered
        assert secret not in repr(plan)
    assert _mutations(fake) == []
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)


def test_account_noreply_tagger_passes_without_new_operations(tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, tagger=NOREPLY)
    assert plan.can_create is True
    assert plan.tagger.verdict is Verdict.PASS
    assert plan.tagger.reason is Reason.ACCOUNT_NOREPLY
    assert plan.scoped_tagger is None
    assert plan.planned_operations[0] == "git tag -a v0.3.0 -m 'Release v0.3.0' <HEAD>"


@pytest.mark.parametrize(
    "tagger",
    (
        "123+octokitty@users.noreply.github.com",
        "9+octocat@users.noreply.github.com",
        "octocat@example.invalid",
        "malformed",
    ),
)
def test_tagger_that_is_not_the_account_noreply_holds(tmp_path: Path, tagger: str) -> None:
    plan, _ = _plan(tmp_path, tagger=tagger)
    assert plan.can_create is False
    assert plan.tagger.verdict is Verdict.HOLD
    assert tagger not in render_release_plan(plan)


@pytest.mark.parametrize(
    "tagger", ("octocat@users.noreply.github.com", "123+OctoCat@users.noreply.github.com")
)
def test_documented_noreply_forms_of_the_account_pass(tmp_path: Path, tagger: str) -> None:
    plan, _ = _plan(tmp_path, tagger=tagger)
    assert plan.can_create is True
    assert plan.tagger.reason is Reason.ACCOUNT_NOREPLY


@pytest.mark.parametrize("account", (None, "not json", json.dumps({"login": 7})))
def test_unverified_account_holds_even_for_a_noreply_tagger(
    tmp_path: Path, account: str | None
) -> None:
    plan, _ = _plan(tmp_path, tagger=NOREPLY, account=account)
    assert plan.can_create is False
    assert plan.tagger.verdict is Verdict.HOLD
    assert plan.tagger.reason is Reason.ACCOUNT_UNVERIFIED
    assert plan.scoped_tagger is None


@pytest.mark.parametrize(
    "account",
    (None, "not json", json.dumps({"login": "octocat"})),
)
def test_scoped_noreply_requires_a_verified_account_with_an_id(
    tmp_path: Path, account: str | None
) -> None:
    plan, fake = _plan(tmp_path, account=account)
    plan = _build(fake, tagger_noreply=True)
    assert plan.can_create is False
    assert plan.tagger.verdict is Verdict.HOLD
    assert plan.tagger.reason is Reason.ACCOUNT_UNVERIFIED
    assert plan.scoped_tagger is None


def test_unauthenticated_gh_holds_before_any_account_read(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY, auth=False)
    assert plan.can_create is False
    assert "gh authentication is not ready" in plan.blockers
    assert plan.tagger.reason is Reason.ACCOUNT_UNVERIFIED
    assert not any(call[:2] == ["gh", "api"] for call in fake.calls)


def test_unavailable_effective_tagger_holds_without_leaking_git_diagnostics(tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, tagger=None)
    assert plan.can_create is False
    assert plan.tagger.reason is Reason.TAGGER_UNAVAILABLE
    rendered = render_release_plan(plan)
    assert PRIVATE not in rendered
    assert PRIVATE not in repr(plan.blockers)


def test_effective_tagger_follows_environment_overrides(repo, monkeypatch) -> None:
    account = GitHubAccount(login="octocat", user_id=123)
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", NOREPLY)
    identity = read_effective_tagger(_run, repo, account)
    assert identity.verdict is Verdict.PASS
    assert identity.reason is Reason.ACCOUNT_NOREPLY
    assert identity.environment_keys == ("GIT_COMMITTER_EMAIL",)
    assert identity.config_scopes == {"user.email": "local"}
    assert PRIVATE not in repr(identity)

    git(repo, "config", "user.email", NOREPLY)
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", PRIVATE)
    identity = read_effective_tagger(_run, repo, account)
    assert identity.verdict is Verdict.HOLD
    assert identity.reason is Reason.TAGGER_NOT_NOREPLY
    assert identity.environment_keys == ("GIT_COMMITTER_EMAIL",)
    assert PRIVATE not in repr(identity)


def test_scoped_tagger_signs_a_real_tag_without_touching_configuration(repo, tmp_path) -> None:
    scoped = ScopedTagger(name="octocat", email=NOREPLY)
    global_config = tmp_path / "global-config"
    global_config.write_text("[user]\n\temail = global@example.invalid\n", encoding="utf-8")
    argv = ["git", "tag", "-a", TAG, "-m", f"Release {TAG}", git(repo, "rev-parse", "HEAD")]
    assert _run(argv, repo, env=scoped.environment()).returncode == 0

    account = GitHubAccount(login="octocat", user_id=123)
    local = read_local_tag(_run, repo, TAG, account)
    assert local is not None
    assert local.tagger.verdict is Verdict.PASS
    assert local.tagger.reason is Reason.ACCOUNT_NOREPLY
    assert git(repo, "config", "--get", "user.email") == PRIVATE
    assert global_config.read_text(encoding="utf-8") == "[user]\n\temail = global@example.invalid\n"


# ---------------------------------------------------- scoped tagger and recovery


def test_scoped_noreply_is_applied_to_the_tag_command_only(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path)
    plan = _build(fake, tagger_noreply=True)
    assert plan.can_create is True
    assert plan.tagger.reason is Reason.SCOPED_NOREPLY
    assert plan.planned_operations[0] == (
        "git tag -a v0.3.0 -m 'Release v0.3.0' <HEAD> (tagger: command-scoped GitHub noreply)"
    )
    assert NOREPLY not in render_release_plan(plan)
    fake.calls.clear()
    fake.environments.clear()
    executed = execute_release_plan(plan, runner=fake)
    assert executed[0] == ("git", "tag", "-a", TAG, "-m", "Release v0.3.0", HEAD)
    scoped = {"GIT_COMMITTER_NAME": "octocat", "GIT_COMMITTER_EMAIL": NOREPLY}
    assert [env for call, env in zip(fake.calls, fake.environments, strict=True) if env] == [scoped]
    assert fake.environments[fake.calls.index(_mutations(fake)[0])] == scoped
    assert [call[:2] for call in _mutations(fake)] == [
        ["git", "tag"],
        ["git", "-c"],
        ["gh", "release"],
    ]
    assert all("--get" in call for call in fake.calls if call[:2] == ["git", "config"])


def test_created_tag_without_the_scoped_tagger_is_never_pushed(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path)
    plan = _build(fake, tagger_noreply=True)
    fake.tag_signers = [PRIVATE]
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.TAG_FAILED
    assert PRIVATE not in str(held.value)
    assert not any("push" in call[:5] for call in fake.calls)
    assert not any(call[:3] == ["gh", "release", "create"] for call in fake.calls)


def test_rejected_local_tag_is_distinct_and_needs_explicit_authorization(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD)
    assert plan.state is ReleaseState.REJECTED_LOCAL_TAG
    assert plan.local_tag_status == "at HEAD"
    assert plan.remote_tag_status == "missing"
    assert plan.local_tag_object == TAG_OBJECT
    assert plan.can_create is False
    assert plan.planned_operations == ()
    blocker = next(item for item in plan.blockers if item.startswith("local tag v0.3.0"))
    assert "tagger_email_is_not_github_noreply" in blocker
    assert "--recover-rejected-tag" in blocker
    rendered = render_release_plan(plan)
    assert "Tagger identity: HOLD (tagger_email_is_not_github_noreply)" in rendered
    assert PRIVATE not in rendered
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)
    assert _mutations(fake) == []


def test_recovery_authorization_does_not_bypass_the_tagger_gate(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD)
    plan = _build(fake, recover_rejected_tag=TAG_OBJECT)
    assert plan.state is ReleaseState.REJECTED_LOCAL_TAG
    assert plan.can_create is False
    assert any(item.startswith("tagger identity HOLD") for item in plan.blockers)
    assert _mutations(fake) == []


@pytest.mark.parametrize(
    "options",
    (
        {"branch": "feature/work"},
        {"dirty": True},
        {"origin_head": "b" * 40},
    ),
)
def test_recovery_keeps_exact_main_and_clean_tree_gates(tmp_path: Path, options: dict) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD, **options)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    assert plan.state is ReleaseState.REJECTED_LOCAL_TAG
    assert plan.can_create is False
    assert _mutations(fake) == []
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)
    assert _mutations(fake) == []


def test_recovery_requires_verified_remote_absence(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD, ls_remote_fails=True)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    assert plan.can_create is False
    assert "unable to inspect remote tag v0.3.0" in plan.blockers
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)
    assert _mutations(fake) == []


def test_wrong_target_is_a_conflict_even_with_recovery_authorization(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head="c" * 40)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    assert plan.state is ReleaseState.CONFLICT
    assert plan.tagger is None
    assert plan.local_tag_object is None
    fake.calls.clear()
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)
    assert fake.calls == []


@pytest.mark.parametrize(
    ("remote", "state"),
    ((HEAD, ReleaseState.RESUMABLE), ("c" * 40, ReleaseState.CONFLICT)),
)
def test_published_tag_is_never_deleted_or_rewritten(
    tmp_path: Path, remote: str, state: ReleaseState
) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD, remote_tag_head=remote)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    assert plan.state is state
    assert plan.local_tag_object is None
    fake.calls.clear()
    if state is ReleaseState.RESUMABLE:
        execute_release_plan(plan, runner=fake)
        assert _mutations(fake) == [RELEASE]
    else:
        with pytest.raises(ReleaseError, match="blocked"):
            execute_release_plan(plan, runner=fake)
        assert fake.calls == []


def test_authorized_recovery_replaces_only_the_inspected_tag_object(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    assert plan.state is ReleaseState.REJECTED_LOCAL_TAG
    assert plan.can_create is True
    assert plan.planned_operations[0] == (
        f"git update-ref -d refs/tags/{TAG} {TAG_OBJECT} "
        "(compare-and-swap of the unpublished rejected local tag)"
    )
    fake.calls.clear()
    fake.environments.clear()
    executed = execute_release_plan(plan, runner=fake)
    tag = ["git", "tag", "-a", TAG, "-m", "Release v0.3.0", HEAD]
    assert executed == (
        ("git", "update-ref", "-d", f"refs/tags/{TAG}", TAG_OBJECT),
        tuple(tag),
        (*PUSH, f"{fake.created_objects[0]}:refs/tags/{TAG}"),
        tuple(RELEASE),
    )
    assert fake.environments[fake.calls.index(tag)] == {
        "GIT_COMMITTER_NAME": "octocat",
        "GIT_COMMITTER_EMAIL": NOREPLY,
    }
    assert all(
        env is None for index, env in enumerate(fake.environments) if fake.calls[index] != tag
    )


def test_concurrent_ref_change_fails_closed_before_any_other_mutation(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD, cas_fails=True)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    assert plan.can_create is True
    fake.calls.clear()
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.TAG_CHANGED
    assert _mutations(fake) == [["git", "update-ref", "-d", f"refs/tags/{TAG}", TAG_OBJECT]]
    assert fake.local_tag_head == HEAD


def test_real_compare_and_swap_replaces_only_the_inspected_object(repo) -> None:
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "tag", "-a", TAG, "-m", "private", head)
    account = GitHubAccount(login="octocat", user_id=123)

    inspected = read_local_tag(_run, repo, TAG, account)
    assert inspected is not None
    assert inspected.tagger.verdict is Verdict.HOLD

    # Another writer re-creates the unpublished tag after the inspection.
    git(repo, "tag", "-f", "-a", TAG, "-m", "moved", head)
    stale = _run(["git", "update-ref", "-d", f"refs/tags/{TAG}", inspected.object], repo)
    assert stale.returncode != 0
    assert git(repo, "rev-parse", f"refs/tags/{TAG}") != inspected.object

    current = read_local_tag(_run, repo, TAG, account)
    assert current is not None and current.object != inspected.object
    assert (
        _run(["git", "update-ref", "-d", f"refs/tags/{TAG}", current.object], repo).returncode == 0
    )
    assert (
        _run(["git", "rev-parse", "--verify", "--quiet", f"refs/tags/{TAG}"], repo).returncode != 0
    )


def test_real_repository_recovery_end_to_end(repo, tmp_path, monkeypatch) -> None:
    """Real Git, a local bare origin with a GH007-like policy and a stub gh; no network."""
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    hook = bare / "hooks" / "pre-receive"
    policy = 'git cat-file -p "$new" | grep -q "^tagger .*@example.invalid>"'
    hook.write_text(
        "#!/bin/sh\n"
        "while read old new ref; do\n"
        '  if [ "$(git cat-file -t "$new")" = tag ] && ' + policy + "; then\n"
        '    echo "remote: error: GH007: Your push would publish a private email address." >&2\n'
        "    exit 1\n"
        "  fi\n"
        "done\n"
        "exit 0\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    calls = tmp_path / "gh-calls"
    monkeypatch.setenv("GH_STUB_CALLS", str(calls))
    stub = tmp_path / "bin" / "gh"
    stub.parent.mkdir()
    stub.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  "auth status") exit 0 ;;\n'
        '  "api --hostname github.com --method GET user") printf "%s\\n" '
        '\'{"login":"octocat","id":123}\' ;;\n'
        '  "repo view example/repo --json nameWithOwner") printf "%s\\n" '
        '\'{"nameWithOwner":"example/repo"}\' ;;\n'
        '  "release view v0.3.0 --repo example/repo --json tagName,url") '
        'echo "release not found" >&2; exit 1 ;;\n'
        '  "release create "*) printf "%s\\n" "$*" >> "$GH_STUB_CALLS" ;;\n'
        "  *) exit 99 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{os.environ['PATH']}")

    (repo / "releases").mkdir()
    (repo / "releases" / f"{TAG}.md").write_text(f"# Release {TAG}\n", encoding="utf-8")
    git(repo, "add", "releases")
    git(repo, "commit", "-q", "-m", "notes")
    git(repo, "remote", "add", "origin", str(bare))
    # Test-only evidence: the local bare repository stands in for github.com. The
    # effective-destination probe reports the GitHub URL; every other command is
    # real, and the production checks themselves are not bypassed.
    github = "https://github.com/example/repo.git"
    real_run = _run

    def with_effective_urls(argv, cwd, *, env=None):
        if argv[:3] == ["git", "remote", "get-url"]:
            return subprocess.CompletedProcess(argv, 0, f"{github}\n", "")
        return real_run(argv, cwd, env=env)

    monkeypatch.setattr("devxkit.release.core._run", with_effective_urls)
    git(repo, "push", "-q", "origin", "main")
    head = git(repo, "rev-parse", "HEAD")

    # An earlier attempt left an annotated tag with the configured private tagger.
    git(repo, "tag", "-a", TAG, "-m", f"Release {TAG}", head)
    rejected = _run(["git", "push", "origin", TAG], repo)
    assert rejected.returncode != 0
    assert "GH007" in rejected.stderr

    monkeypatch.chdir(repo)
    preview = runner.invoke(app, ["release", "plan", "--version", "0.3.0"])
    assert preview.exit_code == 1
    assert "Release state: REJECTED_LOCAL_TAG" in preview.stdout
    rejected_object = git(repo, "rev-parse", f"refs/tags/{TAG}")
    assert f"--recover-rejected-tag {rejected_object}" in preview.stdout
    assert PRIVATE not in preview.output
    tagger = git(repo, "for-each-ref", "--format=%(taggeremail)", f"refs/tags/{TAG}")
    assert tagger == f"<{PRIVATE}>"

    authorized = runner.invoke(
        app,
        [
            "release",
            "create",
            "--version",
            "0.3.0",
            "--yes",
            "--tagger-noreply",
            "--recover-rejected-tag",
            rejected_object,
        ],
    )
    assert authorized.exit_code == 0, authorized.output
    assert PRIVATE not in authorized.output
    assert "Release created: v0.3.0 (4 operations)." in authorized.output

    published = git(
        tmp_path, "--git-dir", str(bare), "for-each-ref", TAG_REF_FORMAT, f"refs/tags/{TAG}"
    )
    kind, object_name, signer = published.split("\0")
    assert (kind, signer) == ("tag", f"<{NOREPLY}>")
    assert re.fullmatch(r"[0-9a-f]{40}", object_name)
    assert git(tmp_path, "--git-dir", str(bare), "rev-parse", f"refs/tags/{TAG}^{{}}") == head
    assert git(repo, "config", "--get", "user.email") == PRIVATE
    assert calls.read_text(encoding="utf-8").startswith(
        "release create v0.3.0 --repo example/repo --title Release v0.3.0"
    )


# ------------------------------------------------------------------------ GH007


def test_gh007_holds_on_the_exact_attempted_object_without_any_recovery(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY, push_errors=(GH007,))
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.GH007_REJECTED
    message = str(held.value)
    created = fake.created_objects[0]
    assert "HOLD [gh007_push_rejected]" in message
    assert created in message
    for secret in (PRIVATE, "ghp_secret", "sensitive"):
        assert secret not in message
    assert fake.pushes == [[*PUSH, f"{created}:refs/tags/{TAG}"]]
    assert not any(call[:2] == ["git", "update-ref"] for call in fake.calls)
    assert not any(call[:3] == ["gh", "release", "create"] for call in fake.calls)
    assert fake.local_tag_object == created


@pytest.mark.parametrize(
    "change",
    (
        {"remote_tag_head": HEAD},
        {"local_tag_object": "e" * 40},
        {"origin_head": "b" * 40},
        {"dirty": True},
        {"ls_remote_fails": True},
    ),
)
def test_gh007_never_recovers_a_replacement_ref_or_a_changed_state(
    tmp_path: Path, change: dict
) -> None:
    def change_state() -> None:
        for key, value in change.items():
            setattr(fake, key, value)

    plan, fake = _plan(
        tmp_path,
        tagger=NOREPLY,
        push_errors=(GH007,),
        after_failed_push=change_state,
    )
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.GH007_REJECTED
    assert len(fake.pushes) == 1
    assert len(fake.created_objects) == 1
    assert _mutations(fake)[-1] == fake.pushes[0]
    assert PRIVATE not in str(held.value)


def test_gh007_on_the_authorized_replacement_is_not_retried(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD, push_errors=(GH007,))
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.GH007_REJECTED
    mutations = _mutations(fake)
    assert sum(call[:2] == ["git", "update-ref"] for call in mutations) == 1
    assert sum(call[:2] == ["git", "tag"] for call in mutations) == 1
    assert len(fake.pushes) == 1
    assert fake.local_tag_object == fake.created_objects[0]


# ------------------------------------------------- live state, races and binding


def _drift(fake: FakeRunner, when: tuple[str, ...], **change: object) -> None:
    """Apply ``change`` to the fake the first time a command starting with ``when`` runs."""
    fired: list[bool] = []

    def intercept(argv: list[str]) -> None:
        if not fired and tuple(argv[: len(when)]) == when:
            fired.append(True)
            for key, value in change.items():
                setattr(fake, key, value)

    fake.intercept = intercept


def test_plan_reads_live_origin_main_never_the_cached_ref(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    assert plan.origin_main == HEAD
    assert plan.main_synchronized is True
    assert ["git", "ls-remote", "origin", "refs/heads/main"] in fake.calls
    assert not any("refs/remotes/origin/main" in " ".join(call) for call in fake.calls)
    assert "origin/main (live): " + HEAD in render_release_plan(plan)


@pytest.mark.parametrize(
    "options",
    (
        {"main_fails": True},
        {"main_ls_remote": ""},
        {"main_ls_remote": "not-a-sha\trefs/heads/main\n"},
        {"main_ls_remote": f"{HEAD} refs/heads/main\n"},
        {"main_ls_remote": f"{HEAD}\trefs/heads/main\nextra line\n"},
        {"main_ls_remote": f"{HEAD}\trefs/heads/other\n"},
    ),
)
def test_missing_or_malformed_live_main_fails_closed(tmp_path: Path, options: dict) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY, **options)
    assert plan.can_create is False
    assert "unable to verify the live origin/main" in plan.blockers
    assert "ghp_secret" not in render_release_plan(plan)
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)
    assert _mutations(fake) == []


def test_actual_remote_main_drift_blocks_even_when_the_cache_would_match(tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, tagger=NOREPLY, origin_head="b" * 40)
    assert plan.main_synchronized is False
    assert "HEAD must equal live origin/main" in plan.blockers
    assert plan.can_create is False


@pytest.mark.parametrize(
    "change",
    (
        {"origin_head": "b" * 40},
        {"head": "b" * 40},
        {"dirty": True},
        {"branch": "feature/work"},
        {"remote_tag_head": HEAD},
        {"ls_remote_fails": True},
        {"main_fails": True},
    ),
)
def test_state_drift_after_the_plan_stops_before_any_mutation(tmp_path: Path, change: dict) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    for key, value in change.items():
        setattr(fake, key, value)
    fake.calls.clear()
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.STATE_CHANGED
    assert _mutations(fake) == []
    assert "ghp_secret" not in str(held.value)


def test_reviewed_notes_changed_after_the_plan_stop_before_any_mutation(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    (fake.root / "releases" / f"{TAG}.md").write_text("# edited after review\n", encoding="utf-8")
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.STATE_CHANGED
    assert "notes" in str(held.value)
    assert _mutations(fake) == []


def test_reviewed_local_tag_replaced_after_the_plan_is_never_deleted(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    fake.local_tag_object = "e" * 40
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.STATE_CHANGED
    assert _mutations(fake) == []
    assert fake.local_tag_object == "e" * 40


@pytest.mark.parametrize(
    "change",
    (
        {"remote_tag_head": HEAD},
        {"origin_head": "b" * 40},
        {"local_tag_object": "e" * 40},
    ),
)
def test_race_between_tag_creation_and_push_never_pushes(tmp_path: Path, change: dict) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    _drift(fake, ("git", "rev-parse", "--verify", "--quiet"), **change)
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.STATE_CHANGED
    assert fake.pushes == []
    assert [call[:2] for call in _mutations(fake)] == [["git", "tag"]]


def test_race_after_push_does_not_create_a_release(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    _drift(fake, ("git", "ls-remote", "origin", "refs/heads/main"), origin_head=HEAD)
    calls: list[int] = []

    def intercept(argv: list[str]) -> None:
        if "push" in argv[:5]:
            calls.append(1)
        elif calls and argv[:3] == ["git", "ls-remote", "origin"]:
            fake.origin_head = "b" * 40

    fake.intercept = intercept
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.STATE_CHANGED
    assert len(fake.pushes) == 1
    assert not any(call[:3] == ["gh", "release", "create"] for call in fake.calls)


def test_push_names_the_created_object_and_never_forces(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    execute_release_plan(plan, runner=fake)
    created = fake.created_objects[0]
    assert fake.pushes == [[*PUSH, f"{created}:refs/tags/{TAG}"]]
    assert not any("--force" in call or "-f" in call for call in fake.calls)


def test_unscoped_tag_is_verified_after_creation_and_never_pushed_if_wrong(
    tmp_path: Path,
) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY, tag_signers=(PRIVATE,))
    assert plan.scoped_tagger is None
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.TAG_FAILED
    assert PRIVATE not in str(held.value)
    assert fake.pushes == []


def test_created_tag_of_another_account_is_never_pushed(tmp_path: Path) -> None:
    plan, fake = _plan(
        tmp_path, tagger=NOREPLY, tag_signers=("999+someone@users.noreply.github.com",)
    )
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.TAG_FAILED
    assert fake.pushes == []


# ----------------------------------------------- manual recovery authorization


def test_recovery_must_name_the_exact_inspected_object(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag="e" * 40)
    assert plan.state is ReleaseState.REJECTED_LOCAL_TAG
    assert plan.can_create is False
    assert plan.planned_operations == ()
    assert any(
        TAG_OBJECT in item and "authorize that exact object" in item for item in plan.blockers
    )
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)
    assert _mutations(fake) == []


def test_the_proposal_names_the_inspected_object(tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, local_tag_head=HEAD)
    assert any(f"--recover-rejected-tag {TAG_OBJECT}" in item for item in plan.blockers)
    assert f"Inspected local tag object: {TAG_OBJECT}" in render_release_plan(plan)


@pytest.mark.parametrize("value", ("true", "abc", "A" * 40, "e" * 39, "e" * 41, ""))
def test_recovery_authorization_must_be_a_full_lowercase_object_name(
    tmp_path: Path, value: str
) -> None:
    _, fake = _plan(tmp_path, tagger=NOREPLY)
    with pytest.raises(ReleaseError, match="40-hex"):
        _build(fake, recover_rejected_tag=value)


@pytest.mark.parametrize(
    ("tagger", "account"),
    (
        ("999+someone@users.noreply.github.com", ACCOUNT),
        (NOREPLY, None),
        (NOREPLY, json.dumps({"login": "octocat"})),
    ),
)
def test_unknown_account_or_unrelated_tag_is_never_replaceable(
    tmp_path: Path, tagger: str, account: str | None
) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD, local_tag_tagger=tagger, account=account)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    assert plan.state is ReleaseState.LOCAL_TAG_ONLY
    assert plan.can_create is False
    assert any("not eligible for replacement" in item for item in plan.blockers)
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)
    assert _mutations(fake) == []


# ---------------------------------------------------- account, repository, errors


@pytest.mark.parametrize("user_id", (None, 0, -5, True, "123", 1.5))
def test_account_id_must_be_a_positive_integer(user_id: object) -> None:
    from devxkit.release.identity import read_github_account

    def probe(argv: list[str], _cwd: Path):
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"login": "octocat", "id": user_id}), ""
        )

    account = read_github_account(probe, Path())
    assert account is not None and account.user_id is None
    assert account.noreply_address is None


def test_modern_noreply_with_an_unknown_account_id_never_validates_an_arbitrary_id(
    tmp_path: Path,
) -> None:
    plan, _ = _plan(
        tmp_path,
        tagger="777+octocat@users.noreply.github.com",
        account=json.dumps({"login": "octocat"}),
    )
    assert plan.can_create is False
    assert plan.tagger.reason is Reason.ACCOUNT_UNVERIFIED


@pytest.mark.parametrize("repo_name", ("other/repo", None))
def test_authenticated_repository_must_correspond_to_origin(
    tmp_path: Path, repo_name: str | None
) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY, repo_name=repo_name)
    assert plan.can_create is False
    assert "the GitHub repository does not correspond to origin" in plan.blockers
    assert _mutations(fake) == []


@pytest.mark.parametrize(
    "origin",
    ("https://example.com/example/repo.git", "/srv/git/repo.git", "https://github.com/solo"),
)
def test_origin_must_be_a_github_repository(tmp_path: Path, origin: str) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY, origin=origin)
    assert plan.can_create is False
    assert "origin is not a github.com repository" in plan.blockers
    assert not any(call[:3] == ["gh", "release", "view"] for call in fake.calls)


@pytest.mark.parametrize(
    "origin",
    (
        "git@github.com:example/repo.git",
        "ssh://git@github.com/example/repo",
        "https://github.com/example/repo/",
        ORIGIN,
    ),
)
def test_github_origin_forms_resolve_the_same_repository(tmp_path: Path, origin: str) -> None:
    plan, _ = _plan(tmp_path, tagger=NOREPLY, origin=origin)
    assert plan.github_repository == "example/repo"
    assert plan.can_create is True


@pytest.mark.parametrize(
    "options",
    (
        {"push_origin": "https://github.com/other/repo.git"},
        {"push_origin": "https://example.com/example/repo.git"},
        {"origin": "https://github.com/example/repo.git", "push_origin": "/srv/mirror.git"},
    ),
)
def test_fetch_and_push_destinations_must_name_the_same_github_repository(
    tmp_path: Path, options: dict
) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY, **options)
    assert plan.can_create is False
    assert any("origin" in item for item in plan.blockers)
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)
    assert _mutations(fake) == []


@pytest.mark.parametrize("which", ("fetch", "push"))
@pytest.mark.parametrize("urls", ([], [ORIGIN, "https://github.com/example/repo.git"]))
def test_origin_needs_exactly_one_effective_fetch_and_push_url(
    tmp_path: Path, which: str, urls: list[str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "releases").mkdir()
    (root / "releases" / f"{TAG}.md").write_text("# notes\n", encoding="utf-8")
    fake = FakeRunner(root, tagger=NOREPLY)
    setattr(fake, f"{which}_urls", urls)
    plan = _build(fake)
    assert plan.can_create is False
    assert any("exactly one effective fetch URL" in item for item in plan.blockers)
    assert "ghp_secret" not in render_release_plan(plan)


@pytest.mark.parametrize("which", ("fetch", "push"))
def test_destination_drift_after_the_plan_never_mutates(tmp_path: Path, which: str) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    setattr(fake, f"{which}_urls", ["https://github.com/other/repo.git"])
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.STATE_CHANGED
    assert _mutations(fake) == []


def test_destination_drift_between_creation_and_push_never_pushes(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    _drift(
        fake,
        ("git", "rev-parse", "--verify", "--quiet"),
        push_urls=["https://github.com/other/repo.git"],
    )
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.STATE_CHANGED
    assert fake.pushes == []


def test_push_is_one_explicit_refspec_without_mirror_or_follow_tags(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)
    execute_release_plan(plan, runner=fake)
    (push,) = fake.pushes
    assert push[: len(PUSH)] == PUSH
    assert len(push) == len(PUSH) + 1
    assert "--no-follow-tags" in push and "remote.origin.mirror=false" in push
    assert not any(flag in push for flag in ("--mirror", "--tags", "--all", "--force"))


def test_after_push_the_remote_must_hold_the_exact_object_and_peel_to_head(
    tmp_path: Path,
) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)

    def swap_after_push(_argv: list[str]) -> None:
        if fake.pushes:
            fake.remote_tag_object = "9" * 40  # another object peeling to HEAD

    fake.intercept = swap_after_push
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.STATE_CHANGED
    assert not any(call[:3] == ["gh", "release", "create"] for call in fake.calls)


def test_remote_tag_peeling_elsewhere_after_push_is_refused(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY)

    def move_after_push(_argv: list[str]) -> None:
        if fake.pushes:
            fake.remote_tag_head = "b" * 40

    fake.intercept = move_after_push
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.STATE_CHANGED
    assert not any(call[:3] == ["gh", "release", "create"] for call in fake.calls)


def test_resume_binds_the_inspected_remote_tag_object(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=PRIVATE, local_tag_head=HEAD, remote_tag_head=HEAD)
    assert plan.state is ReleaseState.RESUMABLE
    assert plan.remote_tag_object == "f" * 40
    fake.remote_tag_object = "9" * 40
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.STATE_CHANGED
    assert _mutations(fake) == []


@pytest.mark.parametrize(
    "rows",
    (
        f"{'f' * 40}\trefs/tags/{TAG}\n{'f' * 40}\trefs/tags/{TAG}\n",
        f"{HEAD}\trefs/tags/{TAG}^{{}}\n",
        f"{'f' * 40}\trefs/tags/{TAG}\n{HEAD}\trefs/tags/other^{{}}\n",
        f"{'f' * 40}\trefs/tags/other\n",
        f"{'f' * 40} refs/tags/{TAG}\n",
        f"{'F' * 40}\trefs/tags/{TAG}\n",
        "garbage\n",
    ),
)
def test_malformed_duplicate_or_unexpected_remote_tag_rows_fail_closed(
    tmp_path: Path, rows: str
) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY, tags_ls_remote=rows)
    assert plan.can_create is False
    assert f"unable to inspect remote tag {TAG}" in plan.blockers
    with pytest.raises(ReleaseError, match="blocked"):
        execute_release_plan(plan, runner=fake)
    assert _mutations(fake) == []


def test_main_rows_with_duplicates_or_extra_refs_fail_closed(tmp_path: Path) -> None:
    for rows in (
        f"{HEAD}\trefs/heads/main\n{HEAD}\trefs/heads/main\n",
        f"{HEAD}\trefs/heads/main\n{HEAD}\trefs/heads/other\n",
    ):
        scratch = tmp_path / str(abs(hash(rows)))
        scratch.mkdir()
        plan, _ = _plan(scratch, tagger=NOREPLY, main_ls_remote=rows)
        assert plan.can_create is False
        assert "unable to verify the live origin/main" in plan.blockers


def test_command_diagnostics_never_leak_credentials() -> None:
    from devxkit.release.core import _required

    failed = subprocess.CompletedProcess(
        ["git"], 128, PRIVATE, f"fatal: unable to access '{ORIGIN}' ghp_baretoken {PRIVATE}"
    )
    with pytest.raises(ReleaseError) as raised:
        _required(failed, "resolve HEAD")
    assert str(raised.value) == "unable to resolve HEAD"


def test_a_missing_executable_is_a_failed_command_not_a_traceback(tmp_path: Path) -> None:
    result = _run(["devxkit-no-such-binary-for-test"], tmp_path)
    assert result.returncode == 127


def test_planning_and_dry_run_use_only_read_only_commands(tmp_path: Path) -> None:
    for options in (
        {},
        {"tagger_noreply": True},
        {"tagger_noreply": True, "recover_rejected_tag": TAG_OBJECT},
    ):
        scratch = tmp_path / str(len(options))
        scratch.mkdir()
        _, fake = _plan(scratch, local_tag_head=HEAD)
        _build(fake, **options)
        assert _mutations(fake) == []


# ---------------------------------------------------------------- resume behavior


def test_rerun_after_recovery_is_a_noop(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    execute_release_plan(plan, runner=fake)
    again = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    assert again.state is ReleaseState.ALREADY_RELEASED
    fake.calls.clear()
    assert execute_release_plan(again, runner=fake) == ()
    assert fake.calls == []


def test_rerun_after_a_failed_push_resumes_without_a_second_replacement(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD, push_errors=("network error\n",))
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.PUSH_FAILED
    resumed = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    assert resumed.state is ReleaseState.LOCAL_TAG_ONLY
    assert resumed.tagger.reason is Reason.ACCOUNT_NOREPLY
    fake.calls.clear()
    execute_release_plan(resumed, runner=fake)
    assert _mutations(fake) == [
        [*PUSH, f"{fake.created_objects[0]}:refs/tags/{TAG}"],
        RELEASE,
    ]


def test_execute_failure_stops_sequence(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY, push_errors=(f"push failed {PRIVATE}\n",))
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.PUSH_FAILED
    assert "git push of v0.3.0 failed" in str(held.value)
    assert PRIVATE not in str(held.value)
    assert not any(call[:3] == ["gh", "release", "create"] for call in fake.calls)


def test_release_failure_reports_a_safe_resume(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tagger=NOREPLY, release_fails=True)
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.RELEASE_FAILED
    assert "rerun the same command to create the release only" in str(held.value)
    assert PRIVATE not in str(held.value)


def test_tag_failure_reports_no_push_and_no_configuration_change(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, tag_fails=True)
    plan = _build(fake, tagger_noreply=True)
    with pytest.raises(ReleaseHold) as held:
        execute_release_plan(plan, runner=fake)
    assert held.value.code is HoldCode.TAG_FAILED
    assert PRIVATE not in str(held.value)
    assert not any("push" in call[:5] for call in fake.calls)


# ------------------------------------------------------------------------- CLI


def _boom(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("must not run")


def test_release_cli_surface_and_confirmation_guard(monkeypatch) -> None:
    authorization = ("--tagger-noreply", "--recover-rejected-tag")
    assert_command_options(app, ("release", "plan"), includes=("--version", *authorization))
    assert_command_options(
        app,
        ("release", "create"),
        includes=("--version", "--dry-run", "--yes", *authorization),
    )
    monkeypatch.setattr("devxkit.release.cli.build_release_plan", _boom)
    for extra in ((), (*authorization, TAG_OBJECT)):
        result = runner.invoke(app, ["release", "create", "--version", "0.3.0", *extra])
        assert result.exit_code == 2
        assert "Refusing" in result.stderr
        assert "--yes" in result.stderr


def test_create_dry_run_never_executes_mutation(monkeypatch, tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, tagger=NOREPLY)
    monkeypatch.setattr("devxkit.release.cli.build_release_plan", lambda *_args, **_kwargs: plan)
    monkeypatch.setattr("devxkit.release.cli.execute_release_plan", _boom)
    result = runner.invoke(
        app,
        ["release", "create", "--version", "0.3.0", "--dry-run"],
    )
    assert result.exit_code == 0
    assert "Can create: YES" in result.stdout


def test_create_dry_run_with_authorization_never_executes_mutation(
    monkeypatch, tmp_path: Path
) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    monkeypatch.setattr("devxkit.release.cli.build_release_plan", lambda *_args, **_kwargs: plan)
    monkeypatch.setattr("devxkit.release.cli.execute_release_plan", _boom)
    result = runner.invoke(
        app,
        [
            "release",
            "create",
            "--version",
            "0.3.0",
            "--dry-run",
            "--tagger-noreply",
            "--recover-rejected-tag",
            TAG_OBJECT,
        ],
    )
    assert result.exit_code == 0
    assert "Release state: REJECTED_LOCAL_TAG" in result.stdout
    assert f"Tag recovery authorization: {TAG_OBJECT}" in result.stdout
    assert "git update-ref -d refs/tags/v0.3.0" in result.stdout
    assert "Can create: YES" in result.stdout
    assert PRIVATE not in result.stdout


def test_plan_reports_feature_branch_blocker(monkeypatch, tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, branch="feature/work", tagger=NOREPLY)
    monkeypatch.setattr("devxkit.release.cli.build_release_plan", lambda *_args, **_kwargs: plan)
    result = runner.invoke(app, ["release", "plan", "--version", "0.3.0"])
    assert result.exit_code == 1
    assert "Current branch: feature/work" in result.stdout
    assert "Can create: NO" in result.stdout


def test_create_exits_nonzero_for_an_unauthorized_recovery(monkeypatch, tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, local_tag_head=HEAD)
    monkeypatch.setattr("devxkit.release.cli.build_release_plan", lambda *_args, **_kwargs: plan)
    monkeypatch.setattr("devxkit.release.cli.execute_release_plan", _boom)
    result = runner.invoke(app, ["release", "create", "--version", "0.3.0", "--yes"])
    assert result.exit_code == 1
    assert "Release state: REJECTED_LOCAL_TAG" in result.stdout
    assert "--recover-rejected-tag" in result.stdout
    assert PRIVATE not in result.output


def test_create_reports_a_typed_hold_on_stderr(monkeypatch, tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD, cas_fails=True)
    plan = _build(fake, tagger_noreply=True, recover_rejected_tag=TAG_OBJECT)
    monkeypatch.setattr("devxkit.release.cli.build_release_plan", lambda *_args, **_kwargs: plan)
    monkeypatch.setattr(
        "devxkit.release.cli.execute_release_plan",
        lambda current: execute_release_plan(current, runner=fake),
    )
    result = runner.invoke(
        app,
        [
            "release",
            "create",
            "--version",
            "0.3.0",
            "--yes",
            "--tagger-noreply",
            "--recover-rejected-tag",
            TAG_OBJECT,
        ],
    )
    assert result.exit_code == 1
    assert "HOLD [local_tag_changed]" in result.stderr
    assert PRIVATE not in result.output


def test_release_policy_uses_devxkit_and_excludes_github_mcp() -> None:
    from devxkit.agent.capabilities import RELEASE_POLICY

    assert "Use devxkit release" in RELEASE_POLICY
    assert "git + gh" in RELEASE_POLICY
    assert "Do not use GitHub MCP" in RELEASE_POLICY


def test_no_competing_tag_triggered_release_publisher() -> None:
    workflows = REPO_ROOT / ".github" / "workflows"
    assert not (workflows / "release.yml").exists()
    publisher_markers = (
        "gh release create",
        "repos.createRelease",
        "create-release@",
        "softprops/action-gh-release",
    )
    for path in sorted(workflows.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        for marker in publisher_markers:
            assert marker not in text, f"{path.name} still contains release publisher {marker}"
        if re.search(r"(?m)^\s*tags:\s*$", text) and re.search(r"(?m)^\s*-\s*['\"]?v\*", text):
            raise AssertionError(
                f"{path.name} still has a tag push trigger that could race with `devxkit release`"
            )
