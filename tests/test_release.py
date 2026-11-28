from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.main import app
from devxkit.release.core import (
    ReleaseError,
    ReleaseState,
    build_release_plan,
    execute_release_plan,
    parse_version,
)
from tests.cli_assertions import assert_command_options

REPO_ROOT = Path(__file__).resolve().parents[1]

runner = CliRunner()
HEAD = "a" * 40


class FakeRunner:
    def __init__(
        self,
        root: Path,
        *,
        branch: str = "main",
        dirty: bool = False,
        origin_head: str = HEAD,
        merged_tags: tuple[str, ...] = ("v0.2.0",),
        local_tag_head: str | None = None,
        remote_tag_head: str | None = None,
        release_exists: bool = False,
    ) -> None:
        self.root = root
        self.branch = branch
        self.dirty = dirty
        self.origin_head = origin_head
        self.merged_tags = merged_tags
        self.local_tag_head = local_tag_head
        self.remote_tag_head = remote_tag_head
        self.release_exists = release_exists
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        command = tuple(argv)
        if command == ("git", "rev-parse", "--show-toplevel"):
            return self._result(argv, stdout=f"{self.root}\n")
        if command == ("git", "rev-parse", "HEAD"):
            return self._result(argv, stdout=f"{HEAD}\n")
        if command == ("git", "symbolic-ref", "--short", "-q", "HEAD"):
            return self._result(argv, stdout=f"{self.branch}\n")
        if command == ("git", "status", "--porcelain"):
            return self._result(argv, stdout=" M tracked.txt\n" if self.dirty else "")
        if command == ("git", "remote", "get-url", "origin"):
            return self._result(argv, stdout="https://github.com/example/repo.git\n")
        if command == ("git", "rev-parse", "--verify", "refs/remotes/origin/main"):
            return self._result(argv, stdout=f"{self.origin_head}\n")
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
        if command == ("git", "rev-parse", "--verify", "--quiet", "refs/tags/v0.3.0^{}"):
            if self.local_tag_head is None:
                return self._result(argv, returncode=1)
            return self._result(argv, stdout=f"{self.local_tag_head}\n")
        if command == (
            "git",
            "ls-remote",
            "--tags",
            "origin",
            "refs/tags/v0.3.0",
            "refs/tags/v0.3.0^{}",
        ):
            if self.remote_tag_head is None:
                return self._result(argv)
            return self._result(
                argv,
                stdout=f"{self.remote_tag_head}\trefs/tags/v0.3.0^{{}}\n",
            )
        if command == ("gh", "auth", "status"):
            return self._result(argv)
        if command == ("gh", "release", "view", "v0.3.0", "--json", "tagName,url"):
            if self.release_exists:
                return self._result(
                    argv,
                    stdout=json.dumps(
                        {"tagName": "v0.3.0", "url": "https://example.test/releases/v0.3.0"}
                    ),
                )
            return self._result(argv, returncode=1, stderr="release not found\n")
        if command[:3] == ("git", "tag", "-a"):
            return self._result(argv)
        if command == ("git", "push", "origin", "v0.3.0"):
            return self._result(argv)
        if command[:3] == ("gh", "release", "create"):
            return self._result(argv)
        raise AssertionError(f"unexpected command: {argv!r} cwd={cwd}")

    @staticmethod
    def _result(
        argv: list[str],
        *,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def _plan(
    tmp_path: Path,
    *,
    notes: bool = True,
    **runner_options: object,
):
    root = tmp_path / "repo"
    root.mkdir()
    if notes:
        release_notes = root / "releases" / "v0.3.0.md"
        release_notes.parent.mkdir()
        release_notes.write_text("# Release v0.3.0\n", encoding="utf-8")
    fake = FakeRunner(root, **runner_options)
    plan = build_release_plan(
        root,
        "0.3.0",
        runner=fake,
        which=lambda name: f"/usr/bin/{name}",
    )
    return plan, fake


@pytest.mark.parametrize("version", ("v0.3.0", "0.3", "foo", "0.3.0-beta"))
def test_version_parser_rejects_non_stable_semver(version: str) -> None:
    with pytest.raises(ReleaseError, match=re.escape("MAJOR.MINOR.PATCH")):
        parse_version(version)


def test_version_parser_builds_canonical_tag_and_notes() -> None:
    parsed = parse_version("0.3.0")
    assert parsed.value == "0.3.0"
    assert parsed.tag == "v0.3.0"
    assert parsed.notes_path == Path("releases/v0.3.0.md")


@pytest.mark.parametrize(
    ("options", "blocker"),
    [
        ({"branch": "feature/work"}, "current branch must be main"),
        ({"dirty": True}, "working tree must be clean"),
        ({"origin_head": "b" * 40}, "HEAD must equal origin/main"),
    ],
)
def test_plan_blocks_unsafe_repository_state(tmp_path: Path, options: dict, blocker: str) -> None:
    plan, _ = _plan(tmp_path, **options)
    assert plan.can_create is False
    assert any(blocker in item for item in plan.blockers)


def test_plan_requires_reviewed_release_notes(tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, notes=False)
    assert plan.release_notes_present is False
    assert plan.can_create is False
    assert any("release notes" in item for item in plan.blockers)


def test_fresh_plan_is_read_only_and_lists_exact_operations(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path)
    assert plan.state is ReleaseState.FRESH
    assert plan.previous_tag == "v0.2.0"
    assert plan.can_create is True
    assert plan.planned_operations == (
        "git tag -a v0.3.0 -m 'Release v0.3.0' <HEAD>",
        "git push origin v0.3.0",
        "gh release create v0.3.0 --title 'Release v0.3.0' "
        "--notes-file releases/v0.3.0.md --verify-tag",
    )
    assert not any(call[:2] == ["git", "push"] for call in fake.calls)
    assert not any(call[:2] == ["git", "tag"] and "-a" in call for call in fake.calls)
    assert not any(call[:3] == ["gh", "release", "create"] for call in fake.calls)


def test_previous_tag_uses_highest_lower_stable_semver_and_ignores_legacy_tags(
    tmp_path: Path,
) -> None:
    plan, _ = _plan(
        tmp_path,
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
    plan, fake = _plan(tmp_path)
    fake.calls.clear()
    execute_release_plan(plan, runner=fake)
    assert fake.calls == [
        ["git", "tag", "-a", "v0.3.0", "-m", "Release v0.3.0", HEAD],
        ["git", "push", "origin", "v0.3.0"],
        [
            "gh",
            "release",
            "create",
            "v0.3.0",
            "--title",
            "Release v0.3.0",
            "--notes-file",
            "releases/v0.3.0.md",
            "--verify-tag",
        ],
    ]


def test_remote_tag_at_head_is_resumable_with_gh_only(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD, remote_tag_head=HEAD)
    assert plan.state is ReleaseState.RESUMABLE
    fake.calls.clear()
    execute_release_plan(plan, runner=fake)
    assert [call[:3] for call in fake.calls] == [["gh", "release", "create"]]


def test_local_tag_at_head_pushes_tag_then_creates_release(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path, local_tag_head=HEAD)
    assert plan.state is ReleaseState.LOCAL_TAG_ONLY
    fake.calls.clear()
    execute_release_plan(plan, runner=fake)
    assert fake.calls[0] == ["git", "push", "origin", "v0.3.0"]
    assert fake.calls[1][:3] == ["gh", "release", "create"]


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


def test_release_cli_surface_and_confirmation_guard(monkeypatch) -> None:
    assert_command_options(app, ("release", "plan"), includes=("--version",))
    assert_command_options(
        app,
        ("release", "create"),
        includes=("--version", "--dry-run", "--yes"),
    )
    monkeypatch.setattr(
        "devxkit.release.cli.build_release_plan",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not inspect")),
    )
    result = runner.invoke(app, ["release", "create", "--version", "0.3.0"])
    assert result.exit_code == 2
    assert "Refusing" in result.stderr
    assert "--yes" in result.stderr


def test_create_dry_run_never_executes_mutation(monkeypatch, tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path)
    monkeypatch.setattr("devxkit.release.cli.build_release_plan", lambda *_args, **_kwargs: plan)
    monkeypatch.setattr(
        "devxkit.release.cli.execute_release_plan",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("mutation")),
    )
    result = runner.invoke(
        app,
        ["release", "create", "--version", "0.3.0", "--dry-run"],
    )
    assert result.exit_code == 0
    assert "Can create: YES" in result.stdout


def test_plan_reports_feature_branch_blocker(monkeypatch, tmp_path: Path) -> None:
    plan, _ = _plan(tmp_path, branch="feature/work")
    monkeypatch.setattr("devxkit.release.cli.build_release_plan", lambda *_args, **_kwargs: plan)
    result = runner.invoke(app, ["release", "plan", "--version", "0.3.0"])
    assert result.exit_code == 1
    assert "Current branch: feature/work" in result.stdout
    assert "Can create: NO" in result.stdout


def test_execute_failure_stops_sequence(tmp_path: Path) -> None:
    plan, fake = _plan(tmp_path)
    original = fake.__call__

    def fail_push(argv: list[str], cwd: Path):
        if argv[:2] == ["git", "push"]:
            return subprocess.CompletedProcess(argv, 1, "", "push failed")
        return original(argv, cwd)

    with pytest.raises(ReleaseError, match=re.escape("git push origin v0.3.0")):
        execute_release_plan(plan, runner=fail_push)
    assert not any(call[:3] == ["gh", "release", "create"] for call in fake.calls)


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
