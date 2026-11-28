"""Focused tests for explicit Director-selected dispatch continuation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.agent.dispatch import (
    build_continuation_plan,
    create_continuation_request,
    create_dispatch_request,
    list_dispatch_chain,
    read_dispatch_record,
    run_bridge_once,
)
from devxkit.main import app
from tests.test_agent_dispatch import FakeHerdrRunner, _git_identity, _herdr_env, _prepared_slice

runner = CliRunner()

BRANCH = "feature/163-dil-add-neutral-herdr-execution-adapter"
PRE_DISPATCH_HEAD = "0123456789abcdef0123456789abcdef01234567"
CURRENT_HEAD = "fedcba9876543210fedcba9876543210fedcba98"
REASON = "codex interrupted; explicit Director fallback to cursor"


def _write_uncertain_codex_parent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    head: str = PRE_DISPATCH_HEAD,
) -> tuple[Path, bytes]:
    _prepared_slice(tmp_path)
    monkeypatch.setattr("devxkit.agent.dispatch.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.dispatch.github.current_branch", lambda _cwd: BRANCH)
    monkeypatch.setattr("devxkit.agent.dispatch._git_head", lambda _root: head)
    monkeypatch.setattr("devxkit.agent.dispatch._working_tree_dirty", lambda _root: False)
    monkeypatch.setattr("devxkit.agent.dispatch._git_status_porcelain", lambda _root: "")
    monkeypatch.setattr("devxkit.agent.dispatch._git_log_oneline", lambda _root, _b: "")
    monkeypatch.setattr("devxkit.agent.dispatch._git_diff_stat", lambda _root, _b: "")
    monkeypatch.setattr(
        "devxkit.agent.dispatch.github.find_pr_for_branch",
        lambda *_args, **_kwargs: None,
    )
    record = create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    payload = json.loads(record.request_path.read_text(encoding="utf-8"))
    payload["state"] = "uncertain"
    payload["result"] = {
        "agent_name": "dil-163",
        "error_kind": "timeout",
        "retry_allowed": False,
    }
    payload["events"].append(
        {
            "at": "2026-09-26T12:00:00+00:00",
            "state": "uncertain",
            "message": "Herdr command outcome is uncertain; inspect before any retry",
        }
    )
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    record.request_path.write_text(text, encoding="utf-8")
    return record.request_path, text.encode("utf-8")


def test_uncertain_codex_parent_plans_cursor_continuation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_uncertain_codex_parent(tmp_path, monkeypatch)
    monkeypatch.setattr("devxkit.agent.dispatch._git_head", lambda _root: CURRENT_HEAD)

    plan = build_continuation_plan(
        tmp_path,
        163,
        adapter_name="herdr",
        backend_name="cursor",
        reason=REASON,
    )

    assert plan.eligible
    assert plan.parent_backend == "codex"
    assert plan.parent_state == "uncertain"
    assert plan.target_backend == "cursor"
    assert plan.expected_branch == BRANCH
    assert plan.current_head == CURRENT_HEAD
    assert plan.pre_dispatch_head == PRE_DISPATCH_HEAD
    assert plan.would_mutate
    assert not plan.already_continued
    assert plan.checkpoint["authority"] == {
        "merge": False,
        "main_write": False,
        "release": False,
        "deploy": False,
    }


def test_continuation_dry_run_does_not_mutate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request_path, parent_bytes = _write_uncertain_codex_parent(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        [
            "agent",
            "dispatch",
            "continue",
            "163",
            "--backend",
            "cursor",
            "--reason",
            REASON,
            "--dry-run",
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["eligible"] is True
    assert payload["would_mutate"] is True
    assert request_path.read_bytes() == parent_bytes
    assert not (tmp_path / ".agent-runs" / "163" / "dispatch" / "herdr" / "requests").exists()
    assert not (
        tmp_path / ".agent-runs" / "163" / "dispatch" / "herdr" / "continuation-prompt.md"
    ).exists()


def test_create_continuation_preserves_parent_bytes_and_links_new_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request_path, parent_bytes = _write_uncertain_codex_parent(tmp_path, monkeypatch)
    parent = read_dispatch_record(tmp_path, 163)
    monkeypatch.setattr("devxkit.agent.dispatch._git_head", lambda _root: CURRENT_HEAD)

    plan, record = create_continuation_request(
        tmp_path,
        163,
        adapter_name="herdr",
        backend_name="cursor",
        reason=REASON,
    )

    archive = plan.archive_path
    assert archive.is_file()
    assert archive.read_bytes() == parent_bytes
    assert record.request_id != parent.request_id
    assert record.parent_request_id == parent.request_id
    assert record.backend_name == "cursor"
    assert record.state == "pending"
    assert record.expected_branch == BRANCH
    assert record.expected_head == CURRENT_HEAD
    assert record.workspace == tmp_path.resolve()
    assert "CONTINUATION HANDOFF" in record.prompt_path.read_text(encoding="utf-8")
    assert str(parent.prompt_path) in record.prompt_path.read_text(encoding="utf-8")
    assert record.prompt_path != parent.prompt_path
    assert record.prompt_sha256 != parent.prompt_sha256
    assert record.continuation["original_prompt_sha256"] == parent.prompt_sha256
    assert record.continuation["reason"] == REASON
    assert record.result.get("retry_allowed") is not True
    archived = json.loads(archive.read_text(encoding="utf-8"))
    assert archived["result"]["retry_allowed"] is False
    assert request_path.read_bytes() != parent_bytes


def test_active_parent_states_reject_continuation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    for state in ("pending", "consuming", "pane_created", "agent_started", "prompt_submitted"):
        payload = json.loads(
            (tmp_path / ".agent-runs" / "163" / "dispatch" / "herdr" / "request.json").read_text(
                encoding="utf-8"
            )
        )
        payload["state"] = state
        (tmp_path / ".agent-runs" / "163" / "dispatch" / "herdr" / "request.json").write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        plan = build_continuation_plan(
            tmp_path,
            163,
            backend_name="cursor",
            reason=REASON,
        )
        assert not plan.eligible
        assert "refuse continuation while transport" in plan.blockers[0]


def test_transport_completed_parent_can_continue_but_reconciled_parent_cannot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request_path, _ = _write_uncertain_codex_parent(tmp_path, monkeypatch)
    payload = json.loads(request_path.read_text(encoding="utf-8"))
    payload["state"] = "completed"
    payload["result"] = {"settled_state": "done", "retry_allowed": False}
    request_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    transport_settled = build_continuation_plan(
        tmp_path,
        163,
        backend_name="cursor",
        reason=REASON,
    )
    assert transport_settled.eligible

    payload["state"] = "completed_by_durable_evidence"
    payload["result"] = {
        "retry_allowed": False,
        "reconciliation": {"result": "reconciled", "schema_version": 1},
    }
    request_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    delivered = build_continuation_plan(
        tmp_path,
        163,
        backend_name="cursor",
        reason=REASON,
    )
    assert not delivered.eligible
    assert any(
        "does not require continuation" in item or "reconciled" in item
        for item in delivered.blockers
    )


def test_duplicate_continuation_is_idempotent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_uncertain_codex_parent(tmp_path, monkeypatch)
    monkeypatch.setattr("devxkit.agent.dispatch._git_head", lambda _root: CURRENT_HEAD)

    plan1, first = create_continuation_request(tmp_path, 163, backend_name="cursor", reason=REASON)
    parent_archive_bytes = plan1.archive_path.read_bytes()
    active_bytes = first.request_path.read_bytes()

    plan2, second = create_continuation_request(tmp_path, 163, backend_name="cursor", reason=REASON)

    assert plan2.already_continued
    assert plan2.would_mutate is False
    assert second.request_id == first.request_id
    assert second.parent_request_id == first.parent_request_id
    assert plan1.archive_path.read_bytes() == parent_archive_bytes
    assert first.request_path.read_bytes() == active_bytes


def test_bridge_consumes_continuation_once_with_continuation_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_uncertain_codex_parent(tmp_path, monkeypatch)
    monkeypatch.setattr("devxkit.agent.dispatch._git_head", lambda _root: CURRENT_HEAD)
    _, record = create_continuation_request(tmp_path, 163, backend_name="cursor", reason=REASON)
    prompt_text = record.prompt_path.read_text(encoding="utf-8")
    fake = FakeHerdrRunner()

    first = run_bridge_once(tmp_path, env=_herdr_env(), command_runner=fake)
    assert len(first) == 1
    assert first[0].state == "completed"
    assert first[0].request_id == record.request_id
    assert fake.calls[1][0][:4] == [
        "herdr",
        "agent",
        "start",
        f"dil-163-cont-cursor-{record.request_id.replace('-', '')[:8]}",
    ]
    assert fake.calls[2][0][4] == prompt_text
    assert "CONTINUATION HANDOFF" in fake.calls[2][0][4]

    second_runner = FakeHerdrRunner()
    second = run_bridge_once(tmp_path, env=_herdr_env(), command_runner=second_runner)
    assert second == ()
    assert second_runner.calls == []


def test_status_json_exposes_request_chain(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write_uncertain_codex_parent(tmp_path, monkeypatch)
    monkeypatch.setattr("devxkit.agent.dispatch._git_head", lambda _root: CURRENT_HEAD)
    parent = read_dispatch_record(tmp_path, 163)
    _, child = create_continuation_request(tmp_path, 163, backend_name="cursor", reason=REASON)
    monkeypatch.chdir(tmp_path)

    chain = list_dispatch_chain(tmp_path, 163)
    assert len(chain) == 2
    assert chain[0].request_id == parent.request_id
    assert chain[1].request_id == child.request_id

    result = runner.invoke(app, ["agent", "dispatch", "status", "163", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["active"]["request_id"] == child.request_id
    assert payload["active"]["parent_request_id"] == parent.request_id
    assert [item["request_id"] for item in payload["chain"]] == [
        parent.request_id,
        child.request_id,
    ]


def test_continuation_has_no_merge_release_deploy_authority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_uncertain_codex_parent(tmp_path, monkeypatch)
    monkeypatch.setattr("devxkit.agent.dispatch._git_head", lambda _root: CURRENT_HEAD)
    plan, record = create_continuation_request(tmp_path, 163, backend_name="cursor", reason=REASON)
    assert plan.checkpoint["authority"]["merge"] is False
    assert plan.checkpoint["authority"]["release"] is False
    assert plan.checkpoint["authority"]["deploy"] is False
    assert plan.checkpoint["authority"]["main_write"] is False
    assert record.continuation["authority"]["merge"] is False
    prompt = record.prompt_path.read_text(encoding="utf-8")
    assert "No merge" in prompt
    assert "No release / deploy" in prompt


def test_continue_cli_create_and_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write_uncertain_codex_parent(tmp_path, monkeypatch)
    monkeypatch.setattr("devxkit.agent.dispatch._git_head", lambda _root: CURRENT_HEAD)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        [
            "agent",
            "dispatch",
            "continue",
            "163",
            "--backend",
            "cursor",
            "--reason",
            REASON,
            "--json",
        ],
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["eligible"] is True
    assert payload["record"]["backend"] == "cursor"
    assert payload["record"]["parent_request_id"]
    assert payload["authority"]["merge"] is False
