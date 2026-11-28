import json
import subprocess
from pathlib import Path

import pytest

from devxkit.agent.config import GitHubLabelDefinition, GitHubProjectConfig
from devxkit.agent.github import (
    GitHubCliError,
    add_to_project,
    branch_has_upstream,
    create_issue,
    create_pr,
    create_pr_issue_comment,
    ensure_labels,
    list_all_pr_issue_comments,
    update_issue_comment,
    update_pr,
)
from tests.test_agent_handoff import HANDOFF


def test_create_issue_uses_gh_without_shell_and_existing_labels(
    monkeypatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []

    def fake_run(
        argv: list[str],
        *,
        cwd: Path,
        check: bool,
        shell: bool,
        text: bool,
        capture_output: bool,
    ) -> subprocess.CompletedProcess[str]:
        assert cwd == tmp_path
        assert check is False
        assert shell is False
        assert text is True
        assert capture_output is True
        calls.append(argv)
        if argv[:3] == ["gh", "auth", "status"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "repo", "view"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "label", "list"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout='[{"name":"agent:slice"},{"name":"slice:vertical"}]',
                stderr="",
            )
        if argv[:3] == ["gh", "issue", "create"]:
            assert "--label" in argv
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout="https://github.com/example/repo/issues/123\n",
                stderr="",
            )
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    number = create_issue(tmp_path, title="Add OpenLibrary ingestion source", body=HANDOFF)

    assert number == 123
    assert calls[0] == ["gh", "auth", "status"]
    assert calls[1] == ["gh", "repo", "view"]
    assert any(call[:3] == ["gh", "issue", "create"] for call in calls)


def test_create_issue_passes_explicit_metadata_strictly(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(
        argv: list[str],
        *,
        cwd: Path,
        check: bool,
        shell: bool,
        text: bool,
        capture_output: bool,
    ) -> subprocess.CompletedProcess[str]:
        assert cwd == tmp_path
        assert check is False
        assert shell is False
        assert text is True
        assert capture_output is True
        calls.append(argv)
        if argv[:3] == ["gh", "auth", "status"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "repo", "view"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "label", "list"]:
            raise AssertionError("explicit metadata must not preflight labels")
        if argv[:3] == ["gh", "issue", "create"]:
            assert argv[-6:-4] == ["--assignee", "jesuserro"]
            assert argv[-4:-2] == ["--label", "enhancement,agent:slice"]
            assert argv[-2:] == ["--milestone", "AI"]
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout="https://github.com/example/repo/issues/124\n",
                stderr="",
            )
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    number = create_issue(
        tmp_path,
        title="Add metadata",
        body=HANDOFF,
        assignees=("jesuserro",),
        labels=("enhancement", "agent:slice"),
        milestone="AI",
        strict_labels=True,
    )

    assert number == 124
    assert all(call[:3] != ["gh", "label", "list"] for call in calls)


def test_create_pr_passes_metadata_to_gh(monkeypatch, tmp_path: Path) -> None:
    body_file = tmp_path / "body.md"
    body_file.write_text("## Summary\n\nDone.\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(
        argv: list[str],
        *,
        cwd: Path,
        check: bool,
        shell: bool,
        text: bool,
        capture_output: bool,
    ) -> subprocess.CompletedProcess[str]:
        assert cwd == tmp_path
        assert check is False
        assert shell is False
        assert text is True
        assert capture_output is True
        calls.append(argv)
        if argv[:3] == ["gh", "auth", "status"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "repo", "view"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "pr", "create"]:
            assert argv[-6:-4] == ["--assignee", "jesuserro"]
            assert argv[-4:-2] == ["--label", "enhancement"]
            assert argv[-2:] == ["--milestone", "AI"]
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout="https://github.com/example/repo/pull/125\n",
                stderr="",
            )
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    url = create_pr(
        tmp_path,
        base_branch="dev",
        title="#124 Add metadata",
        body_file=body_file,
        assignees=("jesuserro",),
        labels=("enhancement",),
        milestone="AI",
    )

    assert url == "https://github.com/example/repo/pull/125"
    create_call = next(call for call in calls if call[:3] == ["gh", "pr", "create"])
    assert "--draft" in create_call
    forbidden = {"ready", "merge", "release", "deploy"}
    assert forbidden.isdisjoint(create_call)


def test_comment_publication_only_emits_specific_comment_api_commands(
    monkeypatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[:3] in (["gh", "auth", "status"], ["gh", "repo", "view"]):
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:2] == ["gh", "api"]:
            comment_id = 501 if "POST" in argv else 412
            return subprocess.CompletedProcess(argv, 0, stdout=f'{{"id": {comment_id}}}', stderr="")
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    assert create_pr_issue_comment(tmp_path, pr_number=77, body="new") == 501
    assert update_issue_comment(tmp_path, comment_id=412, body="updated") == 412

    api_calls = [call for call in calls if call[:2] == ["gh", "api"]]
    assert any("POST" in call and "/issues/77/comments" in " ".join(call) for call in api_calls)
    assert any("PATCH" in call and "/issues/comments/412" in " ".join(call) for call in api_calls)
    forbidden = {"ready", "merge", "release", "deploy"}
    assert all(forbidden.isdisjoint(call) for call in calls)


def test_list_all_pr_comments_aggregates_every_paginated_page(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[:3] in (["gh", "auth", "status"], ["gh", "repo", "view"]):
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:2] == ["gh", "api"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=('[{"id": 1, "body": "first"}]\n[{"id": 2, "body": "second"}]\n'),
                stderr="",
            )
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    assert list_all_pr_issue_comments(tmp_path, 77) == [
        {"id": 1, "body": "first"},
        {"id": 2, "body": "second"},
    ]
    api_call = next(call for call in calls if call[:2] == ["gh", "api"])
    assert "--paginate" in api_call
    assert "--slurp" not in api_call
    assert "per_page=100" in " ".join(api_call)


def test_update_pr_uses_exact_rest_patch_without_ready_or_merge(
    monkeypatch, tmp_path: Path
) -> None:
    body_file = tmp_path / "body.md"
    body_file.write_text("## Summary\n\nReady for Draft review.\n", encoding="utf-8")
    calls: list[list[str]] = []
    payloads: list[dict] = []

    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[:3] in (["gh", "auth", "status"], ["gh", "repo", "view"]):
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:2] == ["gh", "api"]:
            payload_path = Path(argv[argv.index("--input") + 1])
            payloads.append(json.loads(payload_path.read_text(encoding="utf-8")))
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout='{"html_url":"https://github.com/example/repo/pull/177"}',
                stderr="",
            )
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    url = update_pr(tmp_path, pr_number=177, title="#176 Safe publication", body_file=body_file)

    assert url == "https://github.com/example/repo/pull/177"
    assert payloads == [
        {"title": "#176 Safe publication", "body": "## Summary\n\nReady for Draft review.\n"}
    ]
    api_call = next(call for call in calls if call[:2] == ["gh", "api"])
    assert "PATCH" in api_call
    assert "repos/{owner}/{repo}/pulls/177" in api_call
    forbidden = {"ready", "merge", "release", "deploy"}
    assert all(forbidden.isdisjoint(call) for call in calls)


def test_ensure_labels_creates_missing_catalog_labels(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(
        argv: list[str],
        *,
        cwd: Path,
        check: bool,
        shell: bool,
        text: bool,
        capture_output: bool,
    ) -> subprocess.CompletedProcess[str]:
        assert cwd == tmp_path
        assert check is False
        assert shell is False
        assert text is True
        assert capture_output is True
        calls.append(argv)
        if argv[:3] == ["gh", "label", "list"]:
            return subprocess.CompletedProcess(
                argv, 0, stdout='[{"name":"type:feature"}]', stderr=""
            )
        if argv[:3] == ["gh", "label", "create"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    ensure_labels(
        tmp_path,
        labels=("type:feature", "area:devxkit-agent"),
        catalog=(
            GitHubLabelDefinition(
                name="area:devxkit-agent",
                color="5319E7",
                description="devxkit agent workflow",
            ),
        ),
        create_missing=True,
    )

    assert calls == [
        ["gh", "label", "list", "--json", "name", "--limit", "1000"],
        [
            "gh",
            "label",
            "create",
            "area:devxkit-agent",
            "--color",
            "5319E7",
            "--description",
            "devxkit agent workflow",
        ],
    ]


def test_ensure_labels_does_not_create_existing_labels(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(
        argv: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[:3] == ["gh", "label", "list"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout='[{"name":"type:feature"},{"name":"area:devxkit-agent"}]',
                stderr="",
            )
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    ensure_labels(
        tmp_path,
        labels=("type:feature", "area:devxkit-agent"),
        catalog=(),
        create_missing=True,
    )

    assert calls == [["gh", "label", "list", "--json", "name", "--limit", "1000"]]


def test_ensure_labels_rejects_missing_undeclared_labels(monkeypatch, tmp_path: Path) -> None:
    def fake_run(
        argv: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        if argv[:3] == ["gh", "label", "list"]:
            return subprocess.CompletedProcess(argv, 0, stdout="[]", stderr="")
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    with pytest.raises(GitHubCliError, match="not declared"):
        ensure_labels(
            tmp_path,
            labels=("type:feature",),
            catalog=(),
            create_missing=True,
        )


def test_ensure_labels_rejects_missing_labels_when_create_missing_false(
    monkeypatch,
    tmp_path: Path,
) -> None:
    def fake_run(
        argv: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        if argv[:3] == ["gh", "label", "list"]:
            return subprocess.CompletedProcess(argv, 0, stdout="[]", stderr="")
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    with pytest.raises(GitHubCliError, match="create_missing is false"):
        ensure_labels(
            tmp_path,
            labels=("type:feature",),
            catalog=(
                GitHubLabelDefinition(
                    name="type:feature",
                    color="1D76DB",
                    description="New functionality",
                ),
            ),
            create_missing=False,
        )


def test_create_issue_ensures_multiple_labels_and_adds_project(
    monkeypatch,
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []

    def fake_run(
        argv: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[:3] == ["gh", "auth", "status"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "repo", "view"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "label", "list"]:
            return subprocess.CompletedProcess(
                argv, 0, stdout='[{"name":"type:feature"}]', stderr=""
            )
        if argv[:3] == ["gh", "label", "create"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "issue", "create"]:
            assert argv[-2:] == ["--label", "type:feature,area:devxkit-agent"]
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout="https://github.com/example/repo/issues/126\n",
                stderr="",
            )
        if argv[:3] == ["gh", "project", "item-list"]:
            return subprocess.CompletedProcess(argv, 0, stdout='{"items":[]}', stderr="")
        if argv[:3] == ["gh", "project", "item-add"]:
            return subprocess.CompletedProcess(argv, 0, stdout='{"id":"PVTI_1"}', stderr="")
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    number = create_issue(
        tmp_path,
        title="Add metadata",
        body=HANDOFF,
        labels=("type:feature", "area:devxkit-agent"),
        strict_labels=True,
        label_catalog=(
            GitHubLabelDefinition(
                name="area:devxkit-agent",
                color="5319E7",
                description="devxkit agent workflow",
            ),
        ),
        create_missing_labels=True,
        project=GitHubProjectConfig(owner="jesuserro", title="Dotfiles", number=9),
    )

    assert number == 126
    assert [
        "gh",
        "project",
        "item-add",
        "9",
        "--owner",
        "jesuserro",
        "--url",
        "https://github.com/example/repo/issues/126",
    ] in calls


def test_create_pr_ensures_multiple_labels_and_adds_project(
    monkeypatch,
    tmp_path: Path,
) -> None:
    body_file = tmp_path / "body.md"
    body_file.write_text("## Summary\n\nDone.\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(
        argv: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[:3] == ["gh", "auth", "status"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "repo", "view"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "label", "list"]:
            return subprocess.CompletedProcess(
                argv, 0, stdout='[{"name":"type:feature"}]', stderr=""
            )
        if argv[:3] == ["gh", "label", "create"]:
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if argv[:3] == ["gh", "pr", "create"]:
            assert argv[-2:] == ["--label", "type:feature,area:devxkit-agent"]
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout="https://github.com/example/repo/pull/127\n",
                stderr="",
            )
        if argv[:3] == ["gh", "project", "item-list"]:
            return subprocess.CompletedProcess(argv, 0, stdout='{"items":[]}', stderr="")
        if argv[:3] == ["gh", "project", "item-add"]:
            return subprocess.CompletedProcess(argv, 0, stdout='{"id":"PVTI_2"}', stderr="")
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    url = create_pr(
        tmp_path,
        base_branch="dev",
        title="#126 Add metadata",
        body_file=body_file,
        labels=("type:feature", "area:devxkit-agent"),
        label_catalog=(
            GitHubLabelDefinition(
                name="area:devxkit-agent",
                color="5319E7",
                description="devxkit agent workflow",
            ),
        ),
        create_missing_labels=True,
        project=GitHubProjectConfig(owner="jesuserro", title="Dotfiles", number=9),
    )

    assert url == "https://github.com/example/repo/pull/127"
    assert [
        "gh",
        "project",
        "item-add",
        "9",
        "--owner",
        "jesuserro",
        "--url",
        "https://github.com/example/repo/pull/127",
    ] in calls


def test_add_to_project_skips_existing_item(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []
    url = "https://github.com/example/repo/issues/126"

    def fake_run(
        argv: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[:3] == ["gh", "project", "item-list"]:
            return subprocess.CompletedProcess(
                argv,
                0,
                stdout=f'{{"items":[{{"content":{{"url":"{url}"}}}}]}}',
                stderr="",
            )
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    add_to_project(
        tmp_path,
        url=url,
        project=GitHubProjectConfig(owner="jesuserro", number=9),
    )

    assert calls == [
        [
            "gh",
            "project",
            "item-list",
            "9",
            "--owner",
            "jesuserro",
            "--limit",
            "1000",
            "--format",
            "json",
        ]
    ]


def test_add_to_project_errors_when_title_not_found(monkeypatch, tmp_path: Path) -> None:
    def fake_run(
        argv: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        if argv[:3] == ["gh", "project", "list"]:
            return subprocess.CompletedProcess(argv, 0, stdout='{"projects":[]}', stderr="")
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    with pytest.raises(GitHubCliError, match="GitHub Project not found"):
        add_to_project(
            tmp_path,
            url="https://github.com/example/repo/issues/126",
            project=GitHubProjectConfig(owner="jesuserro", title="Dotfiles"),
        )


def test_branch_has_upstream_returns_true_when_upstream_exists(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(
        argv: list[str],
        *,
        cwd: Path,
        check: bool,
        shell: bool,
        text: bool,
        capture_output: bool,
    ) -> subprocess.CompletedProcess[str]:
        assert cwd == tmp_path
        assert check is False
        assert shell is False
        assert text is True
        assert capture_output is True
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="origin/feature/test\n", stderr="")

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    assert branch_has_upstream(tmp_path)
    assert calls == [["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]]


def test_branch_has_upstream_returns_false_when_missing(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(
        argv: list[str],
        *,
        cwd: Path,
        check: bool,
        shell: bool,
        text: bool,
        capture_output: bool,
    ) -> subprocess.CompletedProcess[str]:
        assert cwd == tmp_path
        assert check is False
        assert shell is False
        assert text is True
        assert capture_output is True
        calls.append(argv)
        return subprocess.CompletedProcess(
            argv,
            128,
            stdout="",
            stderr="fatal: no upstream configured for branch\n",
        )

    monkeypatch.setattr("devxkit.agent.github.subprocess.run", fake_run)

    assert not branch_has_upstream(tmp_path)
    assert calls == [["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]]
    assert all(call[:2] != ["git", "push"] for call in calls)
