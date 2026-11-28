from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from devxkit.agent.closure import (
    ClosureError,
    ClosureResult,
    create_closure_request,
    execute_closure,
    read_closure_request,
    run_pending_closures_once,
    write_validation_evidence,
)
from devxkit.agent.metadata import SliceMetadata, write_metadata
from devxkit.agent.validate import ValidationCommandResult, ValidationReport
from devxkit.main import app

ISSUE = 23
BRANCH = "feature/23-dil-closure"


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(["git", *args], cwd=root, check=True, text=True, capture_output=True)
    return completed.stdout.strip()


def _prepare(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "repo"
    remote = tmp_path / "remote.git"
    root.mkdir()
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test User")
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    _git(root, "remote", "add", "origin", str(remote))
    (root / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    (root / ".project.toml").write_text(
        "[devxkit.agent]\n"
        'base_branch = "main"\n'
        'runs_dir = ".agent-runs"\n'
        "\n"
        "[devxkit.agent.validation]\n"
        'commands = ["test"]\n',
        encoding="utf-8",
    )
    implementation = root / "implementation.txt"
    implementation.write_text("baseline\n", encoding="utf-8")
    _git(root, "add", ".gitignore", ".project.toml", "implementation.txt")
    _git(root, "commit", "-m", "baseline")
    _git(root, "checkout", "-b", BRANCH)

    run_dir = root / ".agent-runs" / str(ISSUE)
    run_dir.mkdir(parents=True)
    write_metadata(
        run_dir,
        SliceMetadata(
            issue_number=ISSUE,
            issue_title="Add bounded DIL closure",
            issue_url=f"https://github.com/example/devxkit/issues/{ISSUE}",
            base_branch="main",
            target_branch=BRANCH,
            status="prepared",
            created_by="test",
        ),
    )
    (run_dir / "pr-body.md").write_text(
        "## Summary\n\nAdd bounded validated closure.\n\nCloses #23.\n",
        encoding="utf-8",
    )
    implementation.write_text("validated change\n", encoding="utf-8")
    return root, remote, implementation


def _report() -> ValidationReport:
    return ValidationReport(
        issue_number=ISSUE,
        target_branch=BRANCH,
        commands=(ValidationCommandResult(command="test", exit_code=0, duration_seconds=0.1),),
    )


def _herdr_env() -> dict[str, str]:
    return {
        "HERDR_ENV": "1",
        "HERDR_WORKSPACE_ID": "w1",
        "HERDR_TAB_ID": "w1:t1",
        "HERDR_PANE_ID": "w1:p1",
    }


def _stub_publication(monkeypatch: pytest.MonkeyPatch, root: Path) -> list[str]:
    packs: list[str] = []
    monkeypatch.setattr(
        "devxkit.agent.closure.create_pr_for_issue",
        lambda _root, _issue: "https://github.com/example/devxkit/pull/9",
    )

    def publish(_root: Path, issue: int, body_file: Path) -> SimpleNamespace:
        assert _root == root
        assert issue == ISSUE
        packs.append(body_file.read_text(encoding="utf-8"))
        return SimpleNamespace(comment_id=501)

    monkeypatch.setattr("devxkit.agent.closure.publish_delivery_pack", publish)
    return packs


def test_worker_can_persist_pass_and_request_closure_without_git_mutation(tmp_path: Path) -> None:
    root, _remote, _implementation = _prepare(tmp_path)
    head = _git(root, "rev-parse", "HEAD")

    evidence = write_validation_evidence(root, _report())
    result = create_closure_request(root, ISSUE)

    assert _git(root, "rev-parse", "HEAD") == head
    assert result.state == "pending"
    payload = json.loads(result.request_path.read_text(encoding="utf-8"))
    assert payload["authority"] == {
        "commit_feature_branch": True,
        "push_feature_branch": True,
        "draft_pr": True,
        "delivery_pack": True,
        "merge": False,
        "ready_for_review": False,
        "release": False,
        "deploy": False,
    }
    assert payload["changed_files"][0]["path"] == "implementation.txt"
    assert json.loads(evidence.read_text(encoding="utf-8"))["passed"] is True
    replay = read_closure_request(root, ISSUE)
    assert replay is not None
    assert replay.request_path == result.request_path


def test_repeated_cli_signal_does_not_rerun_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request_path = tmp_path / "request.json"
    monkeypatch.setattr(
        "devxkit.agent.cli.read_closure_request",
        lambda _cwd, issue: ClosureResult(
            issue_number=issue,
            state="pending",
            request_path=request_path,
        ),
    )
    monkeypatch.setattr(
        "devxkit.agent.cli.validate_slice",
        lambda *_args: (_ for _ in ()).throw(AssertionError("validation must not rerun")),
    )

    result = CliRunner().invoke(app, ["agent", "validate", "23"])

    assert result.exit_code == 0
    assert "Closure #23: pending" in result.stdout


def test_plain_validate_auto_requests_closure_when_git_metadata_is_read_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request_path = tmp_path / "request.json"
    report = _report()
    calls: list[str] = []
    monkeypatch.setattr("devxkit.agent.cli.read_closure_request", lambda *_args: None)
    monkeypatch.setattr(
        "devxkit.agent.cli.validate_slice",
        lambda *_args: calls.append("validate") or report,
    )
    monkeypatch.setattr(
        "devxkit.agent.cli.probe_git_metadata_writability",
        lambda *_args: SimpleNamespace(writable=False, detail="sandbox denied write"),
    )
    monkeypatch.setattr(
        "devxkit.agent.cli.write_validation_evidence",
        lambda *_args: calls.append("evidence") or tmp_path / "validation-evidence.json",
    )
    monkeypatch.setattr(
        "devxkit.agent.cli.create_closure_request",
        lambda *_args: (
            calls.append("closure")
            or ClosureResult(issue_number=ISSUE, state="pending", request_path=request_path)
        ),
    )

    result = CliRunner().invoke(app, ["agent", "validate", str(ISSUE)])

    assert result.exit_code == 0, result.output
    assert calls == ["validate", "evidence", "closure"]
    assert "Git metadata: unavailable" in result.stdout
    assert "Closure #23: pending" in result.stdout


def test_plain_validate_preserves_writable_git_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    report = _report()
    monkeypatch.setattr("devxkit.agent.cli.read_closure_request", lambda *_args: None)
    monkeypatch.setattr("devxkit.agent.cli.validate_slice", lambda *_args: report)
    monkeypatch.setattr(
        "devxkit.agent.cli.probe_git_metadata_writability",
        lambda *_args: SimpleNamespace(writable=True, detail="Git metadata is writable"),
    )
    monkeypatch.setattr(
        "devxkit.agent.cli.write_validation_evidence",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not write closure evidence")),
    )

    result = CliRunner().invoke(app, ["agent", "validate", str(ISSUE)])

    assert result.exit_code == 0, result.output
    assert "Git metadata: writable" in result.stdout
    assert "Closure #" not in result.stdout


def test_closure_actor_completes_commit_push_draft_pr_and_exact_head_pack(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root, _remote, _implementation = _prepare(tmp_path)
    write_validation_evidence(root, _report())
    create_closure_request(root, ISSUE)
    packs = _stub_publication(monkeypatch, root)

    result = execute_closure(root, ISSUE, env=_herdr_env())

    assert result.state == "completed"
    assert result.pr_url.endswith("/pull/9")
    assert result.delivery_pack_comment_id == 501
    assert _git(root, "status", "--porcelain") == ""
    assert _git(root, "ls-remote", "--heads", "origin", f"refs/heads/{BRANCH}").startswith(
        result.commit_head
    )
    assert f"HEAD: {result.commit_head}" in packs[0]
    assert f"BRANCH: {BRANCH}" in packs[0]
    assert "PASS: `test`" in packs[0]


def test_interrupted_after_commit_is_adopted_without_duplicate_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root, _remote, _implementation = _prepare(tmp_path)
    write_validation_evidence(root, _report())
    request = create_closure_request(root, ISSUE)
    payload = json.loads(request.request_path.read_text(encoding="utf-8"))
    _git(root, "add", "implementation.txt")
    _git(root, "commit", "-m", payload["commit_message"])
    interrupted_head = _git(root, "rev-parse", "HEAD")
    packs = _stub_publication(monkeypatch, root)

    result = execute_closure(root, ISSUE, env=_herdr_env())
    replay = execute_closure(root, ISSUE, env=_herdr_env())

    assert result.commit_head == interrupted_head
    assert _git(root, "rev-list", "--count", "main..HEAD") == "1"
    assert replay.already_completed
    assert len(packs) == 1


def test_interrupted_after_staging_resumes_without_revalidation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root, _remote, _implementation = _prepare(tmp_path)
    write_validation_evidence(root, _report())
    create_closure_request(root, ISSUE)
    _git(root, "add", "implementation.txt")
    packs = _stub_publication(monkeypatch, root)

    result = execute_closure(root, ISSUE, env=_herdr_env())

    assert result.state == "completed"
    assert _git(root, "rev-list", "--count", "main..HEAD") == "1"
    assert len(packs) == 1


def test_closure_refuses_worktree_changed_after_pass(tmp_path: Path) -> None:
    root, _remote, implementation = _prepare(tmp_path)
    write_validation_evidence(root, _report())
    implementation.write_text("changed after validation\n", encoding="utf-8")

    with pytest.raises(ClosureError, match="worktree changed after validation"):
        create_closure_request(root, ISSUE)


def test_closure_refuses_missing_pass_evidence(tmp_path: Path) -> None:
    root, _remote, _implementation = _prepare(tmp_path)

    with pytest.raises(ClosureError, match="validation evidence not found"):
        create_closure_request(root, ISSUE)


def test_closure_refuses_remote_branch_that_appeared_after_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root, _remote, _implementation = _prepare(tmp_path)
    write_validation_evidence(root, _report())
    request = create_closure_request(root, ISSUE)
    baseline = _git(root, "rev-parse", "HEAD")
    _git(root, "push", "origin", f"{baseline}:refs/heads/{BRANCH}")
    monkeypatch.setattr(
        "devxkit.agent.closure.create_pr_for_issue",
        lambda *_args: (_ for _ in ()).throw(AssertionError("PR must not be created")),
    )

    with pytest.raises(ClosureError, match="remote branch moved"):
        execute_closure(root, ISSUE, env=_herdr_env())

    payload = json.loads(request.request_path.read_text(encoding="utf-8"))
    assert payload["state"] == "committed"
    assert payload["last_error"].startswith("ClosureError: remote branch moved")


def test_closure_rechecks_configured_validation_contract_before_mutation(tmp_path: Path) -> None:
    root, _remote, _implementation = _prepare(tmp_path)
    write_validation_evidence(root, _report())
    request = create_closure_request(root, ISSUE)
    (root / ".project.toml").write_text(
        "[devxkit.agent]\n"
        'base_branch = "main"\n'
        'runs_dir = ".agent-runs"\n'
        "\n"
        "[devxkit.agent.validation]\n"
        'commands = ["different validation"]\n',
        encoding="utf-8",
    )

    with pytest.raises(ClosureError, match="commands do not match"):
        execute_closure(root, ISSUE, env=_herdr_env())

    payload = json.loads(request.request_path.read_text(encoding="utf-8"))
    assert payload["state"] == "pending"
    assert _git(root, "rev-list", "--count", "main..HEAD") == "0"


def test_resident_consumer_requires_real_herdr_context(tmp_path: Path) -> None:
    root, _remote, _implementation = _prepare(tmp_path)
    write_validation_evidence(root, _report())
    create_closure_request(root, ISSUE)

    with pytest.raises(Exception, match="HERDR_ENV=1"):
        run_pending_closures_once(root, env={})
