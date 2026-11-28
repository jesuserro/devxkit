"""Focused tests for the verified director-ready wakeup signal."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.agent.callback import (
    EXIT_DIRECTOR_READY,
    EXIT_IGNORE,
    CallbackDecision,
    verify_delivery_pack_callback,
)
from devxkit.agent.delivery_pack import DELIVERY_PACK_MARKER_V1
from devxkit.agent.director_ready import (
    DIRECTOR_READY_MARKER_V1,
    DirectorReadyError,
    parse_director_ready_signal_v1,
    publish_director_ready_signal,
    render_director_ready_signal_v1,
    select_director_ready_signals,
)
from devxkit.main import app
from tests.cli_assertions import assert_command_options
from tests.test_agent_callback import (
    BRANCH,
    COMMENT_ID,
    HEAD,
    PR_NUMBER,
    REPO,
    _event,
    _pack_body,
    _snapshot,
    _verify,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
runner = CliRunner()


@pytest.fixture(autouse=True)
def _stub_callback_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.callback.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.callback.load_agent_config",
        lambda _root: type("Cfg", (), {"base_branch": "main"})(),
    )


def _ready_decision() -> CallbackDecision:
    return CallbackDecision(
        schema_version=1,
        decision="DIRECTOR_READY",
        reason="exact canonical Delivery Pack callback verified",
        repository=REPO,
        pr_number=PR_NUMBER,
        comment_id=COMMENT_ID,
        head=HEAD,
        branch=BRANCH,
        delivery_pack_status="IMPLEMENTER_STOP",
    )


def test_render_and_parse_round_trip() -> None:
    body = render_director_ready_signal_v1(
        repository=REPO,
        pr_number=PR_NUMBER,
        head=HEAD,
        delivery_pack_comment_id=COMMENT_ID,
    )
    assert body.count(DIRECTOR_READY_MARKER_V1) == 1
    assert DELIVERY_PACK_MARKER_V1 not in body
    signal = parse_director_ready_signal_v1(body, comment_id=42)
    assert signal is not None
    assert signal.repository == REPO
    assert signal.pr_number == PR_NUMBER
    assert signal.head == HEAD
    assert signal.delivery_pack_comment_id == COMMENT_ID
    assert signal.comment_id == 42


def test_verifier_ignores_director_ready_signal(tmp_path: Path) -> None:
    body = render_director_ready_signal_v1(
        repository=REPO,
        pr_number=PR_NUMBER,
        head=HEAD,
        delivery_pack_comment_id=COMMENT_ID,
    )
    decision = _verify(_event(body=body), tmp_path=tmp_path)
    assert decision.decision == "IGNORE"
    assert decision.exit_code == EXIT_IGNORE
    assert "director-ready" in decision.reason


def test_verifier_allows_delivery_pack_that_mentions_director_ready_marker(
    tmp_path: Path,
) -> None:
    body = _pack_body() + (
        "\nNote: workflow emits <!-- dil-director-ready:v1 --> after DIRECTOR_READY.\n"
    )
    decision = _verify(_event(body=body), tmp_path=tmp_path)
    assert decision.decision == "DIRECTOR_READY"


def test_fixture_delivery_pack_is_director_ready(tmp_path: Path) -> None:
    payload = json.loads(
        (FIXTURES / "issue_comment_delivery_pack_created.json").read_text(encoding="utf-8")
    )
    decision = verify_delivery_pack_callback(
        tmp_path,
        payload,
        github_snapshot=_snapshot(),
        base_branch="main",
    )
    assert decision.decision == "DIRECTOR_READY"
    assert decision.comment_id == COMMENT_ID
    assert decision.head == HEAD


def test_fixture_director_ready_is_ignored(tmp_path: Path) -> None:
    payload = json.loads(
        (FIXTURES / "issue_comment_director_ready_created.json").read_text(encoding="utf-8")
    )
    decision = verify_delivery_pack_callback(
        tmp_path,
        payload,
        github_snapshot=_snapshot(),
        base_branch="main",
    )
    assert decision.decision == "IGNORE"
    assert "director-ready" in decision.reason


def test_publish_creates_when_none_exists(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    comments: list[dict] = []
    monkeypatch.setattr("devxkit.agent.director_ready.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.director_ready.github.list_all_pr_issue_comments",
        lambda _cwd, _number: comments,
    )

    def create(_cwd: Path, *, pr_number: int, body: str) -> int:
        assert pr_number == PR_NUMBER
        assert DIRECTOR_READY_MARKER_V1 in body
        assert DELIVERY_PACK_MARKER_V1 not in body
        comments.append({"id": 701, "body": body})
        return 701

    monkeypatch.setattr("devxkit.agent.director_ready.github.create_pr_issue_comment", create)
    monkeypatch.setattr(
        "devxkit.agent.director_ready.github.update_issue_comment",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must create")),
    )

    result = publish_director_ready_signal(tmp_path, _ready_decision())
    assert result.action == "created"
    assert result.comment_id == 701
    assert result.delivery_pack_comment_id == COMMENT_ID
    assert len(select_director_ready_signals(comments)) == 1


def test_publish_updates_idempotently(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    body = render_director_ready_signal_v1(
        repository=REPO,
        pr_number=PR_NUMBER,
        head=HEAD,
        delivery_pack_comment_id=COMMENT_ID,
    )
    comments = [{"id": 412, "body": body}]
    updated: list[int] = []
    monkeypatch.setattr("devxkit.agent.director_ready.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.director_ready.github.list_all_pr_issue_comments",
        lambda _cwd, _number: comments,
    )
    monkeypatch.setattr(
        "devxkit.agent.director_ready.github.create_pr_issue_comment",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must update")),
    )

    def update(_cwd: Path, *, comment_id: int, body: str) -> int:
        updated.append(comment_id)
        comments[0] = {"id": comment_id, "body": body}
        return comment_id

    monkeypatch.setattr("devxkit.agent.director_ready.github.update_issue_comment", update)

    first = publish_director_ready_signal(tmp_path, _ready_decision())
    assert first.action == "unchanged"
    assert updated == []

    new_head = "c" * 40
    decision = CallbackDecision(
        schema_version=1,
        decision="DIRECTOR_READY",
        reason="exact canonical Delivery Pack callback verified",
        repository=REPO,
        pr_number=PR_NUMBER,
        comment_id=COMMENT_ID,
        head=new_head,
        branch=BRANCH,
        delivery_pack_status="IMPLEMENTER_STOP",
    )
    second = publish_director_ready_signal(tmp_path, decision)
    assert second.action == "updated"
    assert second.head == new_head
    assert updated == [412]
    assert len(comments) == 1


def test_publish_refuses_duplicates(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    body = render_director_ready_signal_v1(
        repository=REPO,
        pr_number=PR_NUMBER,
        head=HEAD,
        delivery_pack_comment_id=COMMENT_ID,
    )
    monkeypatch.setattr("devxkit.agent.director_ready.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.director_ready.github.list_all_pr_issue_comments",
        lambda _cwd, _number: [{"id": 11, "body": body}, {"id": 22, "body": body}],
    )
    with pytest.raises(DirectorReadyError, match=r"comment IDs: 11, 22"):
        publish_director_ready_signal(tmp_path, _ready_decision())


def test_publish_refuses_ignore_decision(tmp_path: Path) -> None:
    decision = CallbackDecision(
        schema_version=1,
        decision="IGNORE",
        reason="noise",
        repository=REPO,
        pr_number=PR_NUMBER,
        comment_id=COMMENT_ID,
    )
    with pytest.raises(DirectorReadyError, match="refusing"):
        publish_director_ready_signal(tmp_path, decision)


def test_cli_bind_dry_run_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(_event()), encoding="utf-8")
    monkeypatch.setattr(
        "devxkit.agent.callback_cli.verify_delivery_pack_callback",
        lambda _cwd, _raw: _ready_decision(),
    )
    published = {"called": False}

    def _publish(_cwd: Path, _decision: CallbackDecision):
        published["called"] = True
        raise AssertionError("dry-run must not publish")

    monkeypatch.setattr("devxkit.agent.callback_cli.publish_director_ready_signal", _publish)
    result = runner.invoke(
        app,
        [
            "agent",
            "callback",
            "bind",
            "--event-file",
            str(event_path),
            "--dry-run",
            "--json",
        ],
    )
    assert result.exit_code == EXIT_DIRECTOR_READY
    payload = json.loads(result.stdout)
    assert payload["decision"]["decision"] == "DIRECTOR_READY"
    assert payload["signal"]["action"] == "dry_run"
    assert published["called"] is False


def test_cli_bind_ignore_does_not_publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
    monkeypatch.setattr(
        "devxkit.agent.callback_cli.publish_director_ready_signal",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("IGNORE must not publish")),
    )
    result = runner.invoke(
        app,
        ["agent", "callback", "bind", "--event-file", str(event_path), "--json"],
    )
    assert result.exit_code == EXIT_IGNORE
    assert "signal" not in json.loads(result.stdout)


def test_cli_help_exposes_callback_bind() -> None:
    assert_command_options(
        app,
        ("agent", "callback", "bind"),
        includes=("--event-file", "--json", "--dry-run"),
    )
