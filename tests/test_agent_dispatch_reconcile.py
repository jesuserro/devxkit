"""Focused tests for Delivery Pack-based dispatch reconciliation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.agent.delivery_pack import (
    DELIVERY_PACK_MARKER_V1,
    parse_delivery_pack_v1,
    select_canonical_delivery_packs,
)
from devxkit.agent.dispatch import (
    DispatchError,
    build_reconciliation_plan,
    consume_dispatch,
    create_dispatch_request,
    read_dispatch_record,
    reconcile_dispatch,
)
from devxkit.main import app
from tests.test_agent_dispatch import FakeHerdrRunner, _herdr_env, _prepared_slice

runner = CliRunner()

PRE_DISPATCH_HEAD = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
DELIVERED_HEAD = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
BRANCH = "feature/163-dil-add-neutral-herdr-execution-adapter"


def _delivery_pack_body(
    *,
    head: str = DELIVERED_HEAD,
    branch: str = BRANCH,
    status: str = "IMPLEMENTER_STOP",
) -> str:
    return (
        f"{DELIVERY_PACK_MARKER_V1}\n"
        "# IMPLEMENTER DELIVERY PACK v1\n\n"
        f"STATUS: {status}\n"
        f"HEAD: {head}\n"
        f"BRANCH: {branch}\n"
    )


def _write_uncertain_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _prepared_slice(tmp_path)
    monkeypatch.setattr("devxkit.agent.dispatch.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.dispatch.github.current_branch", lambda _cwd: BRANCH)
    monkeypatch.setattr("devxkit.agent.dispatch._git_head", lambda _root: PRE_DISPATCH_HEAD)
    monkeypatch.setattr("devxkit.agent.dispatch._working_tree_dirty", lambda _root: False)
    record = create_dispatch_request(tmp_path, 163, adapter_name="herdr", backend_name="codex")
    payload = json.loads(record.request_path.read_text(encoding="utf-8"))
    payload["state"] = "uncertain"
    payload["result"] = {
        "agent_name": "dil-163",
        "error_kind": "unverified_settled_state",
        "retry_allowed": False,
        "settled_state": "unknown",
    }
    payload["events"].append(
        {
            "at": "2026-09-26T12:00:00+00:00",
            "state": "uncertain",
            "message": "Herdr did not report a verified settled state; inspect before any retry",
        }
    )
    record.request_path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return record.request_path


def _stub_github_evidence(
    monkeypatch: pytest.MonkeyPatch,
    *,
    pr_number: int = 166,
    head: str = DELIVERED_HEAD,
    branch: str = BRANCH,
    state: str = "OPEN",
    is_draft: bool = True,
    comments: list[dict] | None = None,
) -> list[list[str]]:
    calls: list[list[str]] = []

    def find_pr(_cwd: Path, wanted: str) -> int | None:
        calls.append(["find_pr", wanted])
        return pr_number if wanted == BRANCH else None

    def view_identity(_cwd: Path, number: int) -> dict:
        calls.append(["view_pr_identity", str(number)])
        return {
            "number": number,
            "url": f"https://github.com/example/repo/pull/{number}",
            "state": state,
            "isDraft": is_draft,
            "headRefName": branch,
            "headRefOid": head,
        }

    def list_comments(_cwd: Path, number: int) -> list[dict]:
        calls.append(["list_pr_issue_comments", str(number)])
        if comments is not None:
            return comments
        return [{"id": 42, "body": _delivery_pack_body(head=head, branch=branch)}]

    monkeypatch.setattr("devxkit.agent.dispatch.github.find_pr_for_branch", find_pr)
    monkeypatch.setattr("devxkit.agent.dispatch.github.view_pr_identity", view_identity)
    monkeypatch.setattr("devxkit.agent.dispatch.github.list_pr_issue_comments", list_comments)
    return calls


def test_parse_delivery_pack_v1_requires_exact_identity() -> None:
    pack = parse_delivery_pack_v1(_delivery_pack_body())
    assert pack is not None
    assert pack.is_implementer_stop
    assert pack.head == DELIVERED_HEAD
    assert pack.branch == BRANCH
    assert parse_delivery_pack_v1("no marker") is None
    with pytest.raises(ValueError, match="HEAD"):
        parse_delivery_pack_v1(f"{DELIVERY_PACK_MARKER_V1}\nSTATUS: IMPLEMENTER_STOP\n")


def test_uncertain_with_exact_canonical_delivery_reconciles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request_path = _write_uncertain_request(tmp_path, monkeypatch)
    github_calls = _stub_github_evidence(monkeypatch)
    herdr = FakeHerdrRunner()

    plan, record = reconcile_dispatch(tmp_path, 163, adapter_name="herdr")

    assert plan.eligible
    assert plan.would_mutate
    assert plan.delivered_head == DELIVERED_HEAD
    assert plan.pre_dispatch_head == PRE_DISPATCH_HEAD
    assert plan.delivered_head != plan.pre_dispatch_head
    assert record is not None
    assert record.state == "completed_by_durable_evidence"
    payload = json.loads(request_path.read_text(encoding="utf-8"))
    assert payload["result"]["error_kind"] == "unverified_settled_state"
    assert payload["result"]["retry_allowed"] is False
    assert payload["result"]["reconciliation"]["result"] == "reconciled"
    assert payload["result"]["reconciliation"]["delivered_head"] == DELIVERED_HEAD
    assert payload["result"]["reconciliation"]["pre_dispatch_head"] == PRE_DISPATCH_HEAD
    assert [event["state"] for event in payload["events"]][-1] == "completed_by_durable_evidence"
    assert "uncertain" in [event["state"] for event in payload["events"]]
    assert herdr.calls == []
    assert ["find_pr", BRANCH] in github_calls


def test_delivery_pack_head_mismatch_refuses_reconciliation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_uncertain_request(tmp_path, monkeypatch)
    _stub_github_evidence(
        monkeypatch,
        comments=[
            {
                "id": 1,
                "body": _delivery_pack_body(head="cccccccccccccccccccccccccccccccccccccccc"),
            }
        ],
    )

    plan = build_reconciliation_plan(tmp_path, 163)
    assert not plan.eligible
    assert any("does not match PR HEAD" in item for item in plan.blockers)
    assert read_dispatch_record(tmp_path, 163).state == "uncertain"


def test_duplicate_canonical_delivery_pack_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_uncertain_request(tmp_path, monkeypatch)
    body = _delivery_pack_body()
    _stub_github_evidence(
        monkeypatch,
        comments=[{"id": 1, "body": body}, {"id": 2, "body": body}],
    )

    plan = build_reconciliation_plan(tmp_path, 163)
    assert not plan.eligible
    assert any("2 canonical Delivery Pack" in item for item in plan.blockers)


def test_wrong_branch_refuses_reconciliation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_uncertain_request(tmp_path, monkeypatch)
    _stub_github_evidence(
        monkeypatch,
        comments=[{"id": 1, "body": _delivery_pack_body(branch="feature/other")}],
    )

    plan = build_reconciliation_plan(tmp_path, 163)
    assert not plan.eligible
    assert any("BRANCH is 'feature/other'" in item for item in plan.blockers)


def test_missing_implementer_stop_refuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write_uncertain_request(tmp_path, monkeypatch)
    _stub_github_evidence(
        monkeypatch,
        comments=[{"id": 1, "body": _delivery_pack_body(status="IN_PROGRESS")}],
    )

    plan = build_reconciliation_plan(tmp_path, 163)
    assert not plan.eligible
    assert any("IMPLEMENTER_STOP" in item for item in plan.blockers)


@pytest.mark.parametrize("state", ["pending", "consuming", "prompt_submitted"])
def test_pending_or_consuming_is_not_reconciled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str
) -> None:
    path = _write_uncertain_request(tmp_path, monkeypatch)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["state"] = state
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _stub_github_evidence(monkeypatch)

    plan = build_reconciliation_plan(tmp_path, 163)
    assert not plan.eligible
    assert any("still active" in item for item in plan.blockers)


def test_already_reconciled_is_idempotent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write_uncertain_request(tmp_path, monkeypatch)
    _stub_github_evidence(monkeypatch)
    first_plan, first = reconcile_dispatch(tmp_path, 163)
    assert first is not None
    events_after_first = len(first.events)

    second_plan, second = reconcile_dispatch(tmp_path, 163)
    assert second_plan.already_reconciled
    assert second_plan.would_mutate is False
    assert second is not None
    assert second.state == "completed_by_durable_evidence"
    assert len(second.events) == events_after_first
    assert first_plan.delivered_head == DELIVERED_HEAD


def test_original_error_preserved_and_retry_forbidden(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_uncertain_request(tmp_path, monkeypatch)
    _stub_github_evidence(monkeypatch)
    _, record = reconcile_dispatch(tmp_path, 163)
    assert record is not None
    assert record.result["error_kind"] == "unverified_settled_state"
    assert record.result["retry_allowed"] is False
    assert record.result["reconciliation"]["original_error_kind"] == "unverified_settled_state"

    with pytest.raises(DispatchError, match="already completed"):
        consume_dispatch(tmp_path, 163, env=_herdr_env(), command_runner=FakeHerdrRunner())


def test_reconcile_never_invokes_herdr_control(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_uncertain_request(tmp_path, monkeypatch)
    _stub_github_evidence(monkeypatch)
    herdr_calls: list[list[str]] = []

    def tracking_runner(argv: list[str], **_kwargs: object):
        herdr_calls.append(list(argv))
        raise AssertionError("Herdr must not be invoked during reconciliation")

    monkeypatch.setattr("devxkit.agent.dispatch._run_herdr", tracking_runner)
    reconcile_dispatch(tmp_path, 163)
    assert herdr_calls == []


def test_dry_run_inspects_without_mutating(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write_uncertain_request(tmp_path, monkeypatch)
    _stub_github_evidence(monkeypatch)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        ["agent", "dispatch", "reconcile", "163", "--adapter", "herdr", "--dry-run", "--json"],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["eligible"] is True
    assert payload["would_mutate"] is True
    assert payload["delivered_head"] == DELIVERED_HEAD
    assert payload["pre_dispatch_head"] == PRE_DISPATCH_HEAD
    assert read_dispatch_record(tmp_path, 163).state == "uncertain"


def test_reconcile_appears_in_cli_help(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    help_result = runner.invoke(app, ["agent", "dispatch", "--help"])
    assert help_result.exit_code == 0
    assert "reconcile" in help_result.stdout


def test_select_canonical_packs_ignores_non_marker_comments() -> None:
    packs = select_canonical_delivery_packs(
        [
            {"id": 1, "body": "ordinary comment"},
            {"id": 2, "body": _delivery_pack_body()},
        ]
    )
    assert len(packs) == 1
    assert packs[0].comment_id == 2


def test_historical_style_pre_dispatch_head_is_not_required_to_match_delivered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#165-style: expected_head is pre-build base; delivered HEAD differs and still reconciles."""
    _write_uncertain_request(tmp_path, monkeypatch)
    assert PRE_DISPATCH_HEAD != DELIVERED_HEAD
    _stub_github_evidence(monkeypatch, state="MERGED", is_draft=False)
    plan, record = reconcile_dispatch(tmp_path, 163)
    assert record is not None
    assert plan.pre_dispatch_head == PRE_DISPATCH_HEAD
    assert plan.delivered_head == DELIVERED_HEAD
    assert record.result["reconciliation"]["head_identity_contract"] == (
        "pre_dispatch_expected_head_distinct_from_delivered_head"
    )
