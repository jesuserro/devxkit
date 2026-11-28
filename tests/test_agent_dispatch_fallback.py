"""Focused tests for classified Codex interruption fallback."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.agent.codex_lifecycle import classify_codex_interruption, read_codex_session_rollout
from devxkit.agent.dispatch import (
    consume_dispatch,
    create_dispatch_request,
    list_dispatch_chain,
    read_dispatch_record,
    run_bridge_once,
)
from devxkit.main import app
from tests.test_agent_dispatch import FakeHerdrRunner, _git_identity, _herdr_env, _prepared_slice

runner = CliRunner()


def _thread(*, status: str = "failed", code: str | None = None) -> dict:
    error = None if code is None else {"message": "sanitized", "codexErrorInfo": code}
    return {
        "result": {
            "thread": {
                "id": "019d710a-94d1-7850-be94-20d5a0415633",
                "turns": [{"id": "turn-1", "status": status, "error": error}],
            }
        }
    }


def _task_complete(*, code: str) -> dict:
    return {
        "result": {
            "thread": {
                "id": "01a0de26-2460-7e61-aa5b-090ee24110bf",
                "events": [
                    {
                        "type": "task_complete",
                        "error": {"message": "sanitized", "codex_error_info": code},
                    }
                ],
            }
        }
    }


@pytest.mark.parametrize(
    ("code", "classification"),
    [
        ("usageLimitExceeded", "quota_exhausted"),
        ("usage_limit_exceeded", "quota_exhausted"),
        ("rateLimitExceeded", "rate_limited"),
        ("rate_limit_exceeded", "rate_limited"),
    ],
)
def test_exact_codex_failure_codes_are_fallback_eligible(code: str, classification: str) -> None:
    if "_" in code:
        result = classify_codex_interruption(_task_complete(code=code))
        evidence_source = "codex_session.task_complete.codex_error_info"
        details = {"codex_error_info": code, "event_type": "task_complete"}
    else:
        result = classify_codex_interruption(_thread(code=code))
        evidence_source = "codex_app_server.thread_read.turn_error"
        details = {"codex_error_info": code, "turn_status": "failed"}

    assert result.classification == classification
    assert result.fallback_eligible is True
    assert result.evidence_source == evidence_source
    assert result.evidence_details == details


@pytest.mark.parametrize(
    "payload",
    [
        _thread(status="completed"),
        _thread(code="sessionBudgetExceeded"),
        _thread(code="serverOverloaded"),
        {"result": {"thread": {"turns": []}, "rateLimits": {"usedPercent": 95}}},
        {"state": "blocked"},
        {"state": "uncertain"},
        {"error_kind": "timeout"},
        {"error_kind": "herdr_command_failed"},
        {
            "result": {
                "thread": {
                    "events": [
                        {
                            "type": "task_complete",
                            "error": {"message": "approaching", "codex_error_info": "other"},
                        }
                    ]
                }
            }
        },
    ],
)
def test_non_exact_or_informational_signals_are_not_fallback_eligible(payload: dict) -> None:
    result = classify_codex_interruption(payload)

    assert result.classification == "unclassified"
    assert result.fallback_eligible is False


def test_session_rollout_reader_maps_real_usage_limit_exceeded(tmp_path: Path) -> None:
    session_id = "01a0de26-2460-7e61-aa5b-090ee24110bf"
    day = tmp_path / "sessions" / "2026" / "09" / "26"
    day.mkdir(parents=True)
    rollout = day / f"rollout-2026-09-26T16-37-16-{session_id}.jsonl"
    rollout.write_text(
        json.dumps(
            {
                "type": "event_msg",
                "payload": {
                    "type": "task_complete",
                    "error": {
                        "message": "sanitized",
                        "codex_error_info": "usage_limit_exceeded",
                    },
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    payload = read_codex_session_rollout(session_id, codex_home=tmp_path)
    result = classify_codex_interruption(payload)

    assert result.classification == "quota_exhausted"
    assert result.fallback_eligible is True
    assert result.evidence_details["codex_error_info"] == "usage_limit_exceeded"


class QuotaHerdrRunner(FakeHerdrRunner):
    def __call__(self, argv: list[str], **kwargs: object):  # type: ignore[no-untyped-def]
        completed = super().__call__(argv, **kwargs)
        if argv[:3] == ["herdr", "agent", "prompt"] and completed.returncode == 0:
            completed.stdout = json.dumps(
                {
                    "result": {
                        "agent": {
                            "name": argv[3],
                            "state": "blocked",
                            "agent_session": {
                                "source": "herdr:codex",
                                "agent": "codex",
                                "kind": "id",
                                "value": "019d710a-94d1-7850-be94-20d5a0415633",
                            },
                        }
                    }
                }
            )
        return completed


class StalledQuotaHerdrRunner(FakeHerdrRunner):
    """Herdr prompt stalls, but agent get still exposes the Codex session id."""

    def __init__(self) -> None:
        super().__init__(prompt_returncode=1, prompt_stderr='{"error":"stalled"}')

    def __call__(self, argv: list[str], **kwargs: object):  # type: ignore[no-untyped-def]
        if argv[:3] == ["herdr", "agent", "get"]:
            self.calls.append((argv, Path(str(kwargs["cwd"]))))
            stdout = json.dumps(
                {
                    "result": {
                        "agent": {
                            "name": argv[3],
                            "state": "blocked",
                            "agent_session": {
                                "source": "herdr:codex",
                                "agent": "codex",
                                "kind": "id",
                                "value": "01a0de26-2460-7e61-aa5b-090ee24110bf",
                            },
                        }
                    }
                }
            )
            return __import__("subprocess").CompletedProcess(argv, 0, stdout, "")
        return super().__call__(argv, **kwargs)


def _prepare_parent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    monkeypatch.setattr("devxkit.agent.dispatch._git_status_porcelain", lambda _root: "")
    monkeypatch.setattr("devxkit.agent.dispatch._git_log_oneline", lambda _root, _baseline: "")
    monkeypatch.setattr("devxkit.agent.dispatch._git_diff_stat", lambda _root, _baseline: "")
    monkeypatch.setattr(
        "devxkit.agent.dispatch.github.find_pr_for_branch", lambda *_args, **_kwargs: None
    )
    return create_dispatch_request(
        tmp_path, 163, adapter_name="herdr", backend_name="codex"
    ).request_path


def test_classified_parent_creates_one_auditable_cursor_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request_path = _prepare_parent(monkeypatch, tmp_path)
    parent_bytes = request_path.read_bytes()

    child = consume_dispatch(
        tmp_path,
        163,
        env=_herdr_env(),
        command_runner=QuotaHerdrRunner(),
        codex_lifecycle_reader=lambda _session_id: _thread(code="usageLimitExceeded"),
    )

    assert child.backend_name == "cursor"
    assert child.state == "pending"
    assert child.parent_request_id
    assert child.continuation["automatic_fallback"] is True
    assert child.continuation["interruption"]["classification"] == "quota_exhausted"
    assert child.continuation["parent_backend"] == "codex"
    assert child.continuation["target_backend"] == "cursor"
    archive = request_path.parent / "requests" / f"{child.parent_request_id}.json"
    archived = json.loads(archive.read_text(encoding="utf-8"))
    assert archived["result"]["retry_allowed"] is False
    assert archived["interruption"]["classification"] == "quota_exhausted"
    assert archive.read_bytes() != parent_bytes  # classification is appended before archival

    chain = list_dispatch_chain(tmp_path, 163)
    assert len(chain) == 2
    assert chain[-1].request_id == child.request_id


def test_stalled_herdr_with_usage_limit_exceeded_creates_cursor_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepare_parent(monkeypatch, tmp_path)

    child = consume_dispatch(
        tmp_path,
        163,
        env=_herdr_env(),
        command_runner=StalledQuotaHerdrRunner(),
        codex_lifecycle_reader=lambda _session_id: _task_complete(code="usage_limit_exceeded"),
    )

    assert child.backend_name == "cursor"
    assert child.continuation["automatic_fallback"] is True
    assert child.continuation["interruption"]["classification"] == "quota_exhausted"
    assert (
        child.continuation["interruption"]["evidence_details"]["codex_error_info"]
        == "usage_limit_exceeded"
    )


def test_continuation_agent_names_include_backend_and_request_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepare_parent(monkeypatch, tmp_path)
    child = consume_dispatch(
        tmp_path,
        163,
        env=_herdr_env(),
        command_runner=QuotaHerdrRunner(),
        codex_lifecycle_reader=lambda _session_id: _thread(code="usageLimitExceeded"),
    )
    fake = FakeHerdrRunner()
    run_bridge_once(tmp_path, env=_herdr_env(), command_runner=fake)

    start = next(call[0] for call in fake.calls if call[0][:3] == ["herdr", "agent", "start"])
    expected = f"dil-163-cont-cursor-{child.request_id.replace('-', '')[:8]}"
    assert start[3] == expected
    assert start[5] == "cursor"
    assert "--profile" not in start
    assert "--" not in start
    assert "--dangerously-bypass-approvals-and-sandbox" not in start


def test_repeated_bridge_check_is_idempotent_and_cursor_uncertainty_does_not_recurse(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepare_parent(monkeypatch, tmp_path)
    quota = QuotaHerdrRunner()

    first = run_bridge_once(
        tmp_path,
        env=_herdr_env(),
        command_runner=quota,
        codex_lifecycle_reader=lambda _session_id: _thread(code="rateLimitExceeded"),
    )
    assert len(first) == 1
    child = read_dispatch_record(tmp_path, 163)
    assert child.backend_name == "cursor"

    payload = json.loads(child.request_path.read_text(encoding="utf-8"))
    payload["state"] = "uncertain"
    payload["result"] = {"error_kind": "timeout", "retry_allowed": False}
    child.request_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")

    second = run_bridge_once(
        tmp_path,
        env=_herdr_env(),
        command_runner=FakeHerdrRunner(),
        codex_lifecycle_reader=lambda _session_id: _thread(code="usageLimitExceeded"),
    )
    assert second == ()
    assert len(list_dispatch_chain(tmp_path, 163)) == 2


def test_bridge_stays_live_when_one_consume_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepare_parent(monkeypatch, tmp_path)
    failing = FakeHerdrRunner(prompt_returncode=1, prompt_stderr='{"error":"stalled"}')

    # Consume failure is recorded as uncertain and must not raise out of bridge once.
    assert run_bridge_once(tmp_path, env=_herdr_env(), command_runner=failing) == ()
    parent = read_dispatch_record(tmp_path, 163)
    assert parent.state == "uncertain"
    assert parent.result["error_kind"] == "stalled"

    # A later pending request for another issue is still consumable.
    _prepared_slice(tmp_path, issue=164)
    monkeypatch.setattr(
        "devxkit.agent.dispatch.github.current_branch",
        lambda _cwd: "feature/163-dil-add-neutral-herdr-execution-adapter",
    )
    create_dispatch_request(tmp_path, 164, adapter_name="herdr", backend_name="codex")
    # Issue 164 uses the same branch identity stubs from _git_identity.
    ok = FakeHerdrRunner()
    consumed = run_bridge_once(tmp_path, env=_herdr_env(), command_runner=ok)
    assert len(consumed) == 1
    assert consumed[0].issue_number == 164
    assert consumed[0].state == "completed"


def test_exact_delivery_reconciles_before_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request_path = _prepare_parent(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.dispatch._collect_durable_delivery_evidence",
        lambda *_args: {
            "pr_number": 166,
            "pr_url": "https://github.com/example/repo/pull/166",
            "pr_state": "OPEN",
            "pr_is_draft": True,
            "delivered_branch": "feature/163-dil-add-neutral-herdr-execution-adapter",
            "delivered_head": "b" * 40,
            "delivery_pack_comment_id": 42,
            "delivery_pack_status": "IMPLEMENTER_STOP",
            "evidence_source": "github_pr_delivery_pack_v1",
            "head_identity_contract": "pre_dispatch_expected_head_distinct_from_delivered_head",
        },
    )

    record = consume_dispatch(
        tmp_path,
        163,
        env=_herdr_env(),
        command_runner=QuotaHerdrRunner(),
        codex_lifecycle_reader=lambda _session_id: _thread(code="rateLimitExceeded"),
    )

    assert record.state == "completed_by_durable_evidence"
    assert record.backend_name == "codex"
    assert not (request_path.parent / "requests").exists()


def test_active_codex_request_does_not_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request_path = _prepare_parent(monkeypatch, tmp_path)
    payload = json.loads(request_path.read_text(encoding="utf-8"))
    payload["state"] = "prompt_submitted"
    payload["interruption"] = {
        "schema_version": 1,
        "classification": "quota_exhausted",
        "evidence_source": "codex_app_server.thread_read.turn_error",
        "evidence_details": {"codex_error_info": "usage_limit_exceeded"},
        "fallback_eligible": True,
        "observed_at": "2026-09-26T12:00:00+00:00",
    }
    request_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    fake = FakeHerdrRunner()

    assert run_bridge_once(tmp_path, env=_herdr_env(), command_runner=fake) == ()
    assert fake.calls == []
    assert not (request_path.parent / "requests").exists()


def test_status_json_exposes_classification_and_fallback_lineage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepare_parent(monkeypatch, tmp_path)
    consume_dispatch(
        tmp_path,
        163,
        env=_herdr_env(),
        command_runner=QuotaHerdrRunner(),
        codex_lifecycle_reader=lambda _session_id: _thread(code="usageLimitExceeded"),
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["agent", "dispatch", "status", "163", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    parent, child = payload["chain"]
    assert parent["interruption"]["classification"] == "quota_exhausted"
    assert parent["fallback"]["eligible"] is True
    assert child["fallback"] == {
        "created_automatically": True,
        "eligible": False,
        "parent_request_id": parent["request_id"],
        "target_backend": "cursor",
    }
