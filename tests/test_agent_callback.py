"""Focused tests for Delivery Pack Director callback verification."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from devxkit.agent.callback import (
    CALLBACK_MARKER_V1,
    EXIT_BLOCKED,
    EXIT_DIRECTOR_READY,
    EXIT_IGNORE,
    CallbackDecision,
    _GithubSnapshot,
    verify_delivery_pack_callback,
)
from devxkit.agent.delivery_pack import DELIVERY_PACK_MARKER_V1
from devxkit.main import app
from tests.cli_assertions import assert_command_options

REPO = "example/project"
BRANCH = "feature/180-example"
HEAD = "a" * 40
PR_NUMBER = 180
COMMENT_ID = 1800001
OTHER_COMMENT_ID = 9999999999

runner = CliRunner()


def _pack_body(
    *,
    status: str = "IMPLEMENTER_STOP",
    head: str = HEAD,
    branch: str = BRANCH,
    marker: str = DELIVERY_PACK_MARKER_V1,
    extra_marker: bool = False,
) -> str:
    body = (
        f"{marker}\n"
        "# IMPLEMENTER DELIVERY PACK v1\n\n"
        f"STATUS: {status}\n"
        f"HEAD: {head}\n"
        f"BRANCH: {branch}\n"
    )
    if extra_marker:
        body = f"{body}\n{marker}\n"
    return body


def _event(
    *,
    action: str = "created",
    repository: str = REPO,
    comment_id: int = COMMENT_ID,
    body: str | None = None,
    pr_number: int = PR_NUMBER,
    is_pull_request: bool = True,
) -> dict[str, Any]:
    issue: dict[str, Any] = {"number": pr_number}
    if is_pull_request:
        issue["pull_request"] = {
            "url": f"https://api.github.com/repos/{repository}/pulls/{pr_number}"
        }
    return {
        "action": action,
        "repository": {"full_name": repository},
        "issue": issue,
        "comment": {
            "id": comment_id,
            "body": body if body is not None else _pack_body(),
        },
    }


def _pr_identity(
    *,
    state: str = "OPEN",
    is_draft: bool = True,
    base: str = "main",
    branch: str = BRANCH,
    head: str = HEAD,
) -> dict[str, Any]:
    return {
        "number": PR_NUMBER,
        "url": f"https://github.com/{REPO}/pull/{PR_NUMBER}",
        "state": state,
        "isDraft": is_draft,
        "headRefName": branch,
        "headRefOid": head,
        "baseRefName": base,
    }


def _snapshot(
    *,
    repository: str = REPO,
    identity: dict[str, Any] | None = None,
    comments: list[dict[str, Any]] | None = None,
    mutation_log: list[str] | None = None,
) -> _GithubSnapshot:
    log = mutation_log if mutation_log is not None else []
    resolved_identity = identity if identity is not None else _pr_identity()
    body = _pack_body()
    resolved_comments = comments if comments is not None else [{"id": COMMENT_ID, "body": body}]

    def current_repository(_cwd: Path) -> str:
        return repository

    def view_pr_publication(_cwd: Path, pr_number: int) -> dict:
        assert pr_number == PR_NUMBER
        return dict(resolved_identity)

    def list_all_pr_issue_comments(_cwd: Path, pr_number: int) -> list[dict]:
        assert pr_number == PR_NUMBER
        return list(resolved_comments)

    # Guardrails: mutation helpers must never be reached from callback verification.
    def _forbid(name: str):
        def _inner(*_args: object, **_kwargs: object) -> None:
            log.append(name)
            raise AssertionError(f"callback verifier must not call {name}")

        return _inner

    _ = _forbid  # available for explicit monkeypatch guards in CLI tests
    return _GithubSnapshot(
        current_repository=current_repository,
        view_pr_publication=view_pr_publication,
        list_all_pr_issue_comments=list_all_pr_issue_comments,
    )


def _verify(
    payload: dict[str, Any],
    *,
    tmp_path: Path,
    snapshot: _GithubSnapshot | None = None,
) -> CallbackDecision:
    # Minimal git root for load_agent_config / git_root; monkeypatch git_root.
    return verify_delivery_pack_callback(
        tmp_path,
        payload,
        github_snapshot=snapshot or _snapshot(),
        base_branch="main",
    )


@pytest.fixture(autouse=True)
def _stub_git_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.callback.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.callback.load_agent_config",
        lambda _root: type("Cfg", (), {"base_branch": "main"})(),
    )


def test_created_exact_callback_director_ready(tmp_path: Path) -> None:
    decision = _verify(_event(action="created"), tmp_path=tmp_path)
    assert decision.decision == "DIRECTOR_READY"
    assert decision.exit_code == EXIT_DIRECTOR_READY
    assert decision.comment_id == COMMENT_ID
    assert decision.head == HEAD
    assert decision.branch == BRANCH
    assert decision.delivery_pack_status == "IMPLEMENTER_STOP"
    assert decision.schema_version == 1


def test_edited_exact_canonical_callback_director_ready(tmp_path: Path) -> None:
    decision = _verify(_event(action="edited"), tmp_path=tmp_path)
    assert decision.decision == "DIRECTOR_READY"
    assert decision.reason == "exact canonical Delivery Pack callback verified"


def test_unrelated_comment_ignore(tmp_path: Path) -> None:
    decision = _verify(
        _event(body="thanks for the update"),
        tmp_path=tmp_path,
    )
    assert decision.decision == "IGNORE"
    assert decision.exit_code == EXIT_IGNORE
    assert "not a Delivery Pack" in decision.reason


def test_deleted_action_ignore(tmp_path: Path) -> None:
    decision = _verify(_event(action="deleted"), tmp_path=tmp_path)
    assert decision.decision == "IGNORE"
    assert "unsupported issue_comment action 'deleted'" in decision.reason


def test_marker_malformed_blocked(tmp_path: Path) -> None:
    body = f"{CALLBACK_MARKER_V1}\nSTATUS: IMPLEMENTER_STOP\nBRANCH: {BRANCH}\n"
    decision = _verify(_event(body=body), tmp_path=tmp_path)
    assert decision.decision == "BLOCKED"
    assert decision.exit_code == EXIT_BLOCKED
    assert "malformed" in decision.reason.lower() or "HEAD" in decision.reason


def test_status_not_implementer_stop_blocked(tmp_path: Path) -> None:
    decision = _verify(
        _event(body=_pack_body(status="IN_PROGRESS")),
        tmp_path=tmp_path,
    )
    assert decision.decision == "BLOCKED"
    assert decision.delivery_pack_status == "IN_PROGRESS"
    assert "IMPLEMENTER_STOP" in decision.reason


def test_pr_closed_blocked(tmp_path: Path) -> None:
    decision = _verify(
        _event(),
        tmp_path=tmp_path,
        snapshot=_snapshot(identity=_pr_identity(state="CLOSED")),
    )
    assert decision.decision == "BLOCKED"
    assert "not OPEN" in decision.reason


def test_pr_non_draft_blocked(tmp_path: Path) -> None:
    decision = _verify(
        _event(),
        tmp_path=tmp_path,
        snapshot=_snapshot(identity=_pr_identity(is_draft=False)),
    )
    assert decision.decision == "BLOCKED"
    assert "not Draft" in decision.reason


def test_base_not_main_blocked(tmp_path: Path) -> None:
    decision = _verify(
        _event(),
        tmp_path=tmp_path,
        snapshot=_snapshot(identity=_pr_identity(base="develop")),
    )
    assert decision.decision == "BLOCKED"
    assert "base is 'develop'" in decision.reason


def test_branch_mismatch_blocked(tmp_path: Path) -> None:
    decision = _verify(
        _event(),
        tmp_path=tmp_path,
        snapshot=_snapshot(identity=_pr_identity(branch="feature/other")),
    )
    assert decision.decision == "BLOCKED"
    assert "branch mismatch" in decision.reason


def test_head_mismatch_blocked(tmp_path: Path) -> None:
    decision = _verify(
        _event(),
        tmp_path=tmp_path,
        snapshot=_snapshot(identity=_pr_identity(head="b" * 40)),
    )
    assert decision.decision == "BLOCKED"
    assert "HEAD mismatch" in decision.reason


def test_duplicate_canonical_comments_blocked(tmp_path: Path) -> None:
    body = _pack_body()
    decision = _verify(
        _event(),
        tmp_path=tmp_path,
        snapshot=_snapshot(
            comments=[
                {"id": COMMENT_ID, "body": body},
                {"id": OTHER_COMMENT_ID, "body": body},
            ]
        ),
    )
    assert decision.decision == "BLOCKED"
    assert "2 canonical" in decision.reason
    assert str(COMMENT_ID) in decision.reason
    assert str(OTHER_COMMENT_ID) in decision.reason


def test_event_comment_id_not_canonical_blocked(tmp_path: Path) -> None:
    body = _pack_body()
    decision = _verify(
        _event(comment_id=OTHER_COMMENT_ID),
        tmp_path=tmp_path,
        snapshot=_snapshot(comments=[{"id": COMMENT_ID, "body": body}]),
    )
    assert decision.decision == "BLOCKED"
    assert "!= canonical Delivery Pack comment ID" in decision.reason


def test_repository_mismatch_ignore(tmp_path: Path) -> None:
    decision = _verify(
        _event(repository="other/owner-repo"),
        tmp_path=tmp_path,
        snapshot=_snapshot(repository=REPO),
    )
    assert decision.decision == "IGNORE"
    assert "repository mismatch" in decision.reason


def test_repeated_exact_event_idempotent_and_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mutations: list[str] = []
    snapshot = _snapshot()
    monkeypatch.setattr(
        "devxkit.agent.callback.github.create_pr_issue_comment",
        lambda *_a, **_k: mutations.append("create") or 1,
    )
    monkeypatch.setattr(
        "devxkit.agent.callback.github.update_issue_comment",
        lambda *_a, **_k: mutations.append("update") or 1,
    )
    monkeypatch.setattr(
        "devxkit.agent.callback.github.create_pr",
        lambda *_a, **_k: mutations.append("create_pr") or "url",
    )
    monkeypatch.setattr(
        "devxkit.agent.callback.github.update_pr",
        lambda *_a, **_k: mutations.append("update_pr") or "url",
    )

    first = _verify(_event(), tmp_path=tmp_path, snapshot=snapshot)
    second = _verify(_event(), tmp_path=tmp_path, snapshot=snapshot)

    assert first.decision == second.decision == "DIRECTOR_READY"
    assert first.to_dict() == second.to_dict()
    assert mutations == []


def test_no_github_mutation_commands_on_blocked_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mutations: list[str] = []

    def track(name: str):
        def _inner(*_args: object, **_kwargs: object) -> int:
            mutations.append(name)
            raise AssertionError(f"must not mutate via {name}")

        return _inner

    monkeypatch.setattr(
        "devxkit.agent.callback.github.create_pr_issue_comment", track("create_pr_issue_comment")
    )
    monkeypatch.setattr(
        "devxkit.agent.callback.github.update_issue_comment", track("update_issue_comment")
    )

    decision = _verify(
        _event(),
        tmp_path=tmp_path,
        snapshot=_snapshot(identity=_pr_identity(is_draft=False)),
    )
    assert decision.decision == "BLOCKED"
    assert mutations == []


def test_duplicate_markers_in_body_blocked(tmp_path: Path) -> None:
    decision = _verify(_event(body=_pack_body(extra_marker=True)), tmp_path=tmp_path)
    assert decision.decision == "BLOCKED"
    assert "2 Delivery Pack v1 markers" in decision.reason


def test_non_pr_issue_comment_ignore(tmp_path: Path) -> None:
    decision = _verify(_event(is_pull_request=False), tmp_path=tmp_path)
    assert decision.decision == "IGNORE"
    assert "not a pull_request" in decision.reason


def test_cli_json_exit_semantics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(_event()), encoding="utf-8")
    monkeypatch.setattr(
        "devxkit.agent.callback_cli.verify_delivery_pack_callback",
        lambda _cwd, _raw: CallbackDecision(
            schema_version=1,
            decision="DIRECTOR_READY",
            reason="exact canonical Delivery Pack callback verified",
            repository=REPO,
            pr_number=PR_NUMBER,
            comment_id=COMMENT_ID,
            head=HEAD,
            branch=BRANCH,
            delivery_pack_status="IMPLEMENTER_STOP",
        ),
    )
    result = runner.invoke(
        app,
        ["agent", "callback", "verify", "--event-file", str(event_path), "--json"],
    )
    assert result.exit_code == EXIT_DIRECTOR_READY
    payload = json.loads(result.stdout)
    assert payload["decision"] == "DIRECTOR_READY"
    assert payload["schema_version"] == 1
    assert payload["comment_id"] == COMMENT_ID


def test_cli_ignore_exit_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(_event(body="noise")), encoding="utf-8")
    monkeypatch.setattr(
        "devxkit.agent.callback_cli.verify_delivery_pack_callback",
        lambda _cwd, _raw: CallbackDecision(
            schema_version=1,
            decision="IGNORE",
            reason="comment is not a Delivery Pack v1 candidate",
            repository=REPO,
            pr_number=PR_NUMBER,
            comment_id=COMMENT_ID,
        ),
    )
    result = runner.invoke(
        app,
        ["agent", "callback", "verify", "--event-file", str(event_path), "--json"],
    )
    assert result.exit_code == EXIT_IGNORE
    assert json.loads(result.stdout)["decision"] == "IGNORE"


def test_cli_help_exposes_callback_verify() -> None:
    # Assert options via Click/Typer metadata — Rich help wrapping is CI-fragile.
    assert_command_options(
        app,
        ("agent", "callback", "verify"),
        includes=("--event-file", "--json"),
    )
    result = runner.invoke(app, ["agent", "callback", "verify", "--help"])
    assert result.exit_code == 0
