"""Focused tests for independent DIL transport, worker, and delivery lifecycle state."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.agent.dispatch import (
    build_continuation_plan,
    build_reconciliation_plan,
    consume_dispatch,
    create_dispatch_request,
    read_dispatch_record,
)
from devxkit.main import app
from tests.test_agent_dispatch import (
    FakeHerdrRunner,
    _git_identity,
    _herdr_env,
    _prepared_slice,
)
from tests.test_agent_dispatch_continue import REASON
from tests.test_agent_dispatch_fallback import QuotaHerdrRunner, _thread
from tests.test_agent_dispatch_reconcile import DELIVERED_HEAD, _stub_github_evidence

runner = CliRunner()


def test_cursor_transport_settled_does_not_claim_worker_or_delivery_complete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="cursor")

    record = consume_dispatch(
        tmp_path,
        163,
        env=_herdr_env(),
        command_runner=FakeHerdrRunner(),
    )

    assert record.state == "completed"  # legacy transport alias remains compatible
    assert record.lifecycle["transport"]["state"] == "settled"
    assert record.lifecycle["worker"]["state"] == "unknown"
    assert record.lifecycle["worker"]["source"] == "transport_not_worker_authority"
    assert record.lifecycle["delivery"]["state"] == "not_delivered"
    assert record.lifecycle["delivery"]["implementer_stop_equivalent"] is False


def test_codex_quota_interruption_records_blocked_worker_before_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    request = create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")

    child = consume_dispatch(
        tmp_path,
        163,
        env=_herdr_env(),
        command_runner=QuotaHerdrRunner(),
        codex_lifecycle_reader=lambda _session_id: _thread(code="usageLimitExceeded"),
    )

    archived = json.loads(
        (request.request_path.parent / "requests" / f"{child.parent_request_id}.json").read_text(
            encoding="utf-8"
        )
    )
    assert archived["lifecycle"]["transport"]["state"] == "uncertain"
    assert archived["lifecycle"]["worker"]["state"] == "blocked"
    assert archived["lifecycle"]["worker"]["source"].startswith("codex_")
    assert archived["lifecycle"]["delivery"]["state"] == "not_delivered"


def test_status_json_and_human_output_expose_three_independent_states(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="cursor")
    consume_dispatch(tmp_path, 163, env=_herdr_env(), command_runner=FakeHerdrRunner())
    monkeypatch.chdir(tmp_path)

    json_result = runner.invoke(app, ["agent", "dispatch", "status", "163", "--json"])
    human_result = runner.invoke(app, ["agent", "dispatch", "status", "163"])

    assert json_result.exit_code == 0
    active = json.loads(json_result.stdout)["active"]
    assert active["transport_state"] == "settled"
    assert active["worker_state"] == "unknown"
    assert active["delivery_state"] == "not_delivered"
    assert active["lifecycle"]["schema_version"] == 1
    assert "TRANSPORT" in human_result.stdout
    assert "WORKER" in human_result.stdout
    assert "DELIVERY" in human_result.stdout
    assert "settled" in human_result.stdout
    assert "not_delivered" in human_result.stdout


def test_historical_v1_record_is_derived_without_rewrite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    record = create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    payload = json.loads(record.request_path.read_text(encoding="utf-8"))
    payload.pop("lifecycle")
    payload["state"] = "completed"
    payload["result"] = {"settled_state": "blocked", "retry_allowed": False}
    record.request_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    before = record.request_path.read_bytes()

    historical = read_dispatch_record(tmp_path, 163)

    assert historical.lifecycle["legacy_derived"] is True
    assert historical.lifecycle["transport"]["state"] == "settled"
    assert historical.lifecycle["worker"]["state"] == "blocked"
    assert historical.lifecycle["delivery"]["state"] == "not_delivered"
    assert record.request_path.read_bytes() == before


@pytest.mark.parametrize("worker_state", ["running", "idle", "blocked", "stalled"])
def test_reliable_structured_worker_observation_is_representable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, worker_state: str
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    record = create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    payload = json.loads(record.request_path.read_text(encoding="utf-8"))
    payload["lifecycle"]["worker"] = {
        "state": worker_state,
        "source": "structured_worker_observer",
        "observed_at": "2026-09-27T12:00:00+00:00",
    }
    record.request_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")

    observed = read_dispatch_record(tmp_path, 163).lifecycle["worker"]

    assert observed == {
        "state": worker_state,
        "source": "structured_worker_observer",
        "observed_at": "2026-09-27T12:00:00+00:00",
    }


def test_transport_completed_without_delivery_can_continue_and_reconcile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    record = create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    payload = json.loads(record.request_path.read_text(encoding="utf-8"))
    payload["state"] = "completed"
    payload["result"] = {"settled_state": "blocked", "retry_allowed": False}
    payload.pop("lifecycle", None)  # historical #191/#185 shape
    record.request_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    _stub_github_evidence(monkeypatch)

    continuation = build_continuation_plan(tmp_path, 163, backend_name="cursor", reason=REASON)
    reconciliation = build_reconciliation_plan(tmp_path, 163)

    assert continuation.eligible
    assert reconciliation.eligible
    assert reconciliation.delivery_state == "durable_delivery_present"
    assert reconciliation.delivered_head == DELIVERED_HEAD


def test_exact_delivery_reconciliation_is_the_only_delivery_complete_authority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _prepared_slice(tmp_path)
    _git_identity(monkeypatch, tmp_path)
    record = create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    payload = json.loads(record.request_path.read_text(encoding="utf-8"))
    payload["state"] = "completed"
    payload["result"] = {"settled_state": "done", "retry_allowed": False}
    record.request_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    _stub_github_evidence(monkeypatch)

    from devxkit.agent.dispatch import reconcile_dispatch

    plan, reconciled = reconcile_dispatch(tmp_path, 163)

    assert reconciled is not None
    assert plan.delivery_state == "durable_delivery_present"
    assert reconciled.lifecycle["delivery"]["state"] == "reconciled"
    assert reconciled.lifecycle["delivery"]["implementer_stop_equivalent"] is True
    assert reconciled.lifecycle["delivery"]["evidence"]["delivered_head"] == DELIVERED_HEAD
