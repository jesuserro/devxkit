"""Conservative family-token repair and legacy-observer retirement (issue #42).

The safety contract mirrors cleanup/reconcile: independent Git-family proof
plus native observer tokens decide ownership; labels are supporting evidence;
unknown ownership is HOLD, never a deletion target; dry-run writes nothing and
apply performs exactly one re-verified mutation.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from devxkit.herdr.cleanup import plan_observer_cleanup
from devxkit.herdr.distribution import HerdrDistributionError
from devxkit.herdr.layout import PANE_TOKEN, family_label
from devxkit.herdr.repair import plan_workspace_repair
from devxkit.herdr.retire import plan_legacy_retirement
from tests.test_herdr_layout import _family_of, _init_repo, _obs, _repo_with_worktrees, _sync
from tests.test_herdr_observe import FakeHerdr

SID_A = "0198a1b2-c3d4-7e5f-8a9b-000000000101"
SID_B = "0198a1b2-c3d4-7e5f-8a9b-000000000202"
KEY_A, KEY_B = "a" * 16, "b" * 16


def _with_observer(tmp_path: Path) -> tuple[Path, Path, FakeHerdr]:
    main, linked, detached = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    _sync(
        fake,
        [
            _obs(linked, pid=101, sid=SID_A, key=KEY_A),
            _obs(detached, pid=202, sid=SID_B, key=KEY_B),
        ],
    )
    fake.active.clear()
    return main, linked, fake


def _mutations_since(fake: FakeHerdr, baseline: int) -> list[list[str]]:
    return [
        c
        for c in fake.calls[baseline:]
        if "report-metadata" in c or "close" in c or ("workspace" in c and "rename" in c)
    ]


def _pane_of(fake: FakeHerdr, key: str) -> dict:
    return next(p for p in fake.panes if p.get("tokens", {}).get(PANE_TOKEN) == key)


# ----------------------------------------------------------------- repair


def test_repair_reattaches_lost_family_token_after_session_restoration(
    tmp_path: Path,
) -> None:
    """The #41 root cause: cleanup refuses a tokenless workspace; repair unblocks it."""
    main, _linked, fake = _with_observer(tmp_path)
    baseline = len(fake.calls)
    family = _family_of(main)
    fake.workspaces[0].pop("tokens", None)  # restoration drops display tokens

    refused = plan_observer_cleanup(observer_key=KEY_A, task_complete=True, deps=fake.deps())
    assert refused["action"] == "refused"
    assert "not token-verified" in refused["reason"]

    dry = plan_workspace_repair(workspace_id="w1", deps=fake.deps())
    assert dry["action"] == "would_repair"
    assert dry["family"]["identity"] == family.identity
    assert not _mutations_since(fake, baseline)

    done = plan_workspace_repair(workspace_id="w1", apply=True, deps=fake.deps())
    assert done["action"] == "repaired"
    assert fake.workspaces[0]["tokens"]["devxkit_family"] == family.identity

    cleaned = plan_observer_cleanup(observer_key=KEY_A, task_complete=True, deps=fake.deps())
    assert cleaned["action"] == "would_close"


def test_repair_current_when_token_already_attached(tmp_path: Path) -> None:
    main, _linked, fake = _with_observer(tmp_path)
    baseline = len(fake.calls)
    family = _family_of(main)
    current = plan_workspace_repair(workspace_id="w1", deps=fake.deps())
    assert current["action"] == "current"
    assert current["family"]["identity"] == family.identity
    assert not _mutations_since(fake, baseline)


def test_repair_confirms_with_expect_cwd_and_refuses_a_mismatch(tmp_path: Path) -> None:
    _main, linked, fake = _with_observer(tmp_path)
    baseline = len(fake.calls)
    fake.workspaces[0].pop("tokens", None)
    confirmed = plan_workspace_repair(workspace_id="w1", expect_cwd=str(linked), deps=fake.deps())
    assert confirmed["action"] == "would_repair"
    other = _init_repo(tmp_path / "elsewhere" / "other")
    mismatch = plan_workspace_repair(workspace_id="w1", expect_cwd=str(other), deps=fake.deps())
    assert mismatch["action"] == "refused"
    assert "not the pane-proven" in mismatch["reason"]
    assert not _mutations_since(fake, baseline)


def test_repair_refuses_purely_human_workspace_without_observer_proof(
    tmp_path: Path,
) -> None:
    main, _linked, _detached = _repo_with_worktrees(tmp_path / "a")
    fake = FakeHerdr()
    baseline = len(fake.calls)
    fake.workspaces = [
        {
            "workspace_id": "w1",
            "label": family_label(_family_of(main)),
            "cwd": str(main),
        }
    ]
    fake.panes = [{"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "w1:t1", "cwd": str(main)}]
    payload = plan_workspace_repair(workspace_id="w1", apply=True, deps=fake.deps())
    assert payload["action"] == "refused"
    assert "purely human workspace" in payload["reason"]
    assert not _mutations_since(fake, baseline)


def test_repair_refuses_a_human_label_even_with_observer_evidence(tmp_path: Path) -> None:
    _main, _linked, fake = _with_observer(tmp_path)
    baseline = len(fake.calls)
    fake.workspaces[0]["label"] = "My human space"
    fake.workspaces[0].pop("tokens", None)
    payload = plan_workspace_repair(workspace_id="w1", apply=True, deps=fake.deps())
    assert payload["action"] == "refused"
    assert "label does not match" in payload["reason"]
    assert not _mutations_since(fake, baseline)


def test_repair_refuses_token_conflict_and_mixed_families(tmp_path: Path) -> None:
    _main, _linked, fake = _with_observer(tmp_path)
    baseline = len(fake.calls)
    fake.workspaces[0]["tokens"] = {"devxkit_family": "deadbeef"}
    conflict = plan_workspace_repair(workspace_id="w1", apply=True, deps=fake.deps())
    assert conflict["action"] == "refused"
    assert "already carries family token" in conflict["reason"]

    fake.workspaces[0].pop("tokens", None)
    fake.panes.append(
        {
            "pane_id": "w1:p9",
            "workspace_id": "w1",
            "tab_id": "w1:t9",
            "cwd": str(_init_repo(tmp_path / "b" / "x")),
        }
    )
    mixed = plan_workspace_repair(workspace_id="w1", deps=fake.deps())
    assert mixed["action"] == "refused"
    assert "different repository families" in mixed["reason"]
    assert not _mutations_since(fake, baseline)


def test_repair_refuses_unresolvable_pane_without_observer_token(tmp_path: Path) -> None:
    _main, _linked, fake = _with_observer(tmp_path)
    baseline = len(fake.calls)
    fake.workspaces[0].pop("tokens", None)
    fake.panes.append(
        {
            "pane_id": "w1:p9",
            "workspace_id": "w1",
            "tab_id": "w1:t9",
            "cwd": str(tmp_path / "deleted-worktree"),
        }
    )
    payload = plan_workspace_repair(workspace_id="w1", apply=True, deps=fake.deps())
    assert payload["action"] == "refused"
    assert "no observer token" in payload["reason"]
    assert not _mutations_since(fake, baseline)


def test_repair_accepts_historic_deleted_pane_with_observer_token(tmp_path: Path) -> None:
    _main, _linked, fake = _with_observer(tmp_path)
    fake.workspaces[0].pop("tokens", None)
    fake.panes.append(
        {
            "pane_id": "w1:p9",
            "workspace_id": "w1",
            "tab_id": "w1:t9",
            "cwd": str(tmp_path / "deleted-worktree"),
            "tokens": {PANE_TOKEN: "f" * 16},
        }
    )
    payload = plan_workspace_repair(workspace_id="w1", deps=fake.deps())
    assert payload["action"] == "would_repair"
    assert payload["evidence"]["observer_token_panes"] == 3


def test_repair_needs_one_explicit_workspace() -> None:
    with pytest.raises(HerdrDistributionError):
        plan_workspace_repair(deps=FakeHerdr().deps())
    with pytest.raises(HerdrDistributionError):
        plan_legacy_retirement(deps=FakeHerdr().deps())


def test_repair_reports_missing_server_and_workspace() -> None:
    down = plan_workspace_repair(workspace_id="w1", deps=FakeHerdr(running=False).deps())
    assert down["server"] == "not_running"
    fake = FakeHerdr()
    payload = plan_workspace_repair(workspace_id="nope", deps=fake.deps())
    assert payload["action"] == "refused"
    assert "no longer exists" in payload["reason"]


# ----------------------------------------------------------------- retire


def _legacy_workspace(fake: FakeHerdr, key: str, *, label: str | None = None) -> str:
    wid = f"w{len(fake.workspaces) + 1}"
    fake.workspaces.append(
        {"workspace_id": wid, "label": label or f"DXK observe codex {key}", "cwd": "/legacy"}
    )
    fake.tabs.append({"tab_id": f"{wid}:t1", "workspace_id": wid, "label": "legacy"})
    fake.panes.append(
        {
            "pane_id": f"{wid}:p1",
            "workspace_id": wid,
            "tab_id": f"{wid}:t1",
            "cwd": "/legacy",
            "tokens": {PANE_TOKEN: key},
        }
    )
    return wid


def test_retire_completed_legacy_workspace_dry_run_then_apply(tmp_path: Path) -> None:
    _main, _linked, fake = _with_observer(tmp_path)
    wid = _legacy_workspace(fake, KEY_A)

    unauthorized = plan_legacy_retirement(workspace_id=wid, deps=fake.deps())
    assert unauthorized["action"] == "refused"
    assert "--verified-complete" in unauthorized["reason"]

    dry = plan_legacy_retirement(workspace_id=wid, task_complete=True, deps=fake.deps())
    assert dry["action"] == "would_retire"
    assert dry["target"]["observer_key"] == KEY_A
    assert not fake.closed_tabs

    done = plan_legacy_retirement(
        workspace_id=wid, task_complete=True, apply=True, deps=fake.deps()
    )
    assert done["action"] == "retired"
    assert fake.closed_tabs == [f"{wid}:t1"]
    # the canonical family workspace and its tabs are untouched
    assert len(fake.tabs) == 2 and all(t["workspace_id"] == "w1" for t in fake.tabs)
    assert any(w["workspace_id"] == "w1" for w in fake.workspaces)


def test_retire_holds_unknown_ownership_after_token_loss(tmp_path: Path) -> None:
    _main, _linked, fake = _with_observer(tmp_path)
    wid = _legacy_workspace(fake, KEY_A)
    fake.panes[-1].pop("tokens", None)  # restoration dropped the pane token

    payload = plan_legacy_retirement(
        workspace_id=wid, task_complete=True, apply=True, deps=fake.deps()
    )
    assert payload["action"] == "refused"
    assert "HOLD" in payload["reason"]
    assert not fake.closed_tabs


def test_retire_refuses_busy_legacy_observer_and_multi_tab(tmp_path: Path) -> None:
    _main, _linked, fake = _with_observer(tmp_path)
    wid = _legacy_workspace(fake, KEY_A)
    fake.active.add(f"{wid}:p1")
    busy = plan_legacy_retirement(workspace_id=wid, task_complete=True, deps=fake.deps())
    assert busy["action"] == "refused"
    assert "busy or its process state is unknown" in busy["reason"]

    fake.active.clear()
    fake.tabs.append({"tab_id": f"{wid}:t2", "workspace_id": wid, "label": "second"})
    multi = plan_legacy_retirement(workspace_id=wid, task_complete=True, deps=fake.deps())
    assert multi["action"] == "refused"
    assert "more than one tab" in multi["reason"]
    assert not fake.closed_tabs


def test_retire_refuses_human_and_non_legacy_workspaces(tmp_path: Path) -> None:
    _main, _linked, fake = _with_observer(tmp_path)
    human = _legacy_workspace(fake, KEY_A, label="My terminal")
    refused = plan_legacy_retirement(workspace_id=human, task_complete=True, deps=fake.deps())
    assert refused["action"] == "refused"
    assert "not a legacy DevXKit observer workspace" in refused["reason"]

    family = plan_legacy_retirement(workspace_id="w1", task_complete=True, deps=fake.deps())
    assert family["action"] == "refused"
    assert not fake.closed_tabs


def test_retire_close_failure_refuses_without_side_effects(tmp_path: Path) -> None:
    _main, _linked, fake = _with_observer(tmp_path)
    wid = _legacy_workspace(fake, KEY_A)
    fake._fail("tab", "close", "internal")
    payload = plan_legacy_retirement(
        workspace_id=wid, task_complete=True, apply=True, deps=fake.deps()
    )
    assert payload["action"] == "refused"
    assert "tab close failed" in payload["reason"]
    assert fake.panes[-1]["pane_id"] == f"{wid}:p1"


# ----------------------------------------------- one workspace, new tab


def test_second_worker_gets_a_new_tab_in_the_same_canonical_workspace(tmp_path: Path) -> None:
    """One workspace per repository; every launched worker its own new tab."""
    _main, linked, fake = _with_observer(tmp_path)
    first_pane = _pane_of(fake, KEY_A)

    sid_c = "0198a1b2-c3d4-7e5f-8a9b-000000000303"
    third = _obs(linked, pid=303, sid=sid_c, key="c" * 16)
    _sync(fake, [third])

    assert len(fake.workspaces) == 1
    assert len(fake.tabs) == 3
    new_pane = _pane_of(fake, "c" * 16)
    assert new_pane["pane_id"] != first_pane["pane_id"]
    assert new_pane["tab_id"] != first_pane["tab_id"]


def test_retire_explicit_legacy_log_label_preserves_token_requirement(tmp_path: Path) -> None:
    _main, _linked, fake = _with_observer(tmp_path)
    wid = _legacy_workspace(
        fake, KEY_A, label=f"DXK observe log example project opencode ses_1234 {KEY_A}"
    )
    report = plan_legacy_retirement(workspace_id=wid, task_complete=True, deps=fake.deps())
    assert report["action"] == "would_retire"
    fake.panes[-1].pop("tokens")
    report = plan_legacy_retirement(workspace_id=wid, task_complete=True, deps=fake.deps())
    assert report["action"] == "refused"
    assert "HOLD" in report["reason"]
    assert not fake.closed_tabs
