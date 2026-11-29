"""Compact aliases, reconciliation and owned-observer cleanup (issue #38)."""

from __future__ import annotations

from pathlib import Path

import pytest

from devxkit.herdr.cleanup import plan_observer_cleanup
from devxkit.herdr.config import HerdrConfig
from devxkit.herdr.distribution import HerdrDistributionError
from devxkit.herdr.layout import PANE_TOKEN, family_label, tab_identity_from_label
from devxkit.herdr.reconcile import _apply_rename, _evaluate, plan_reconcile
from tests.test_herdr_layout import _family_of, _init_repo, _obs, _repo_with_worktrees, _sync
from tests.test_herdr_observe import FakeHerdr

SID_A = "0198a1b2-c3d4-7e5f-8a9b-000000000101"
SID_B = "0198a1b2-c3d4-7e5f-8a9b-000000000202"
KEY_A, KEY_B = "a" * 16, "b" * 16


def _aliases(main: Path, label: str = "API") -> dict[str, str]:
    return {_family_of(main).canonical_checkout: label}


def _cfg(aliases: dict[str, str]) -> HerdrConfig:
    return HerdrConfig(source=Path("herdr.toml"), aliases=aliases)


def _mutations(fake: FakeHerdr) -> list[list[str]]:
    return [c for c in fake.calls if "close" in c or ("workspace" in c and "rename" in c)]


# ------------------------------------------------------------------ labels
def test_alias_is_the_whole_workspace_label_and_tabs_lead_with_agent(tmp_path: Path) -> None:
    main, linked, _ = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    result = _sync(
        fake,
        [_obs(linked, pid=101, sid=SID_A, key=KEY_A)],
        aliases=_aliases(main),
        issue="38",
    )
    assert result["observers"][0]["action"] == "created"
    assert [w["label"] for w in fake.workspaces] == ["API"]
    assert [t["label"] for t in fake.tabs] == ["codex #38 aaaaaa"]


def test_same_name_families_without_alias_stay_distinct(tmp_path: Path) -> None:
    one = _init_repo(tmp_path / "one" / "example-api")
    two = _init_repo(tmp_path / "two" / "example-api")
    assert family_label(_family_of(one)) != family_label(_family_of(two))
    fake = FakeHerdr()
    _sync(
        fake,
        [_obs(one, pid=101, sid=SID_A, key=KEY_A), _obs(two, pid=202, sid=SID_B, key=KEY_B)],
    )
    assert len({w["label"] for w in fake.workspaces}) == 2


def test_renamed_token_workspace_is_found_without_duplicate(tmp_path: Path) -> None:
    main, linked, detached = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    _sync(fake, [_obs(linked, pid=101, sid=SID_A, key=KEY_A)])
    fake.workspaces[0]["label"] = "API"  # renamed to the configured alias
    fake.active.clear()
    result = _sync(
        fake,
        [
            _obs(linked, pid=101, sid=SID_A, key=KEY_A),
            _obs(detached, pid=202, sid=SID_B, key=KEY_B),
        ],
        aliases=_aliases(main),
    )
    assert {o["action"] for o in result["observers"]} <= {"reused", "created", "synced"}
    assert len(fake.workspaces) == 1 and len(fake.tabs) == 2


def test_tokens_lost_on_restart_reuse_alias_or_old_label(tmp_path: Path) -> None:
    main, _linked, detached = _repo_with_worktrees(tmp_path)
    for label in ("API", family_label(_family_of(main))):
        fake = FakeHerdr()
        fake.workspaces = [{"workspace_id": "w1", "label": label, "cwd": str(main)}]
        fake.tabs = [{"tab_id": "w1:t1", "workspace_id": "w1", "label": "1"}]
        fake.panes = [
            {"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "w1:t1", "cwd": str(main)}
        ]
        result = _sync(
            fake, [_obs(detached, pid=101, sid=SID_A, key=KEY_A)], aliases=_aliases(main)
        )
        assert result["observers"][0]["action"] == "created"
        assert len(fake.workspaces) == 1


def test_human_workspace_with_the_alias_label_is_never_claimed(tmp_path: Path) -> None:
    main, linked, _ = _repo_with_worktrees(tmp_path / "a")
    elsewhere = _init_repo(tmp_path / "b" / "other")
    fake = FakeHerdr()
    fake.workspaces = [{"workspace_id": "w1", "label": "API", "cwd": str(elsewhere)}]
    fake.panes = [
        {"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "w1:t1", "cwd": str(elsewhere)}
    ]
    result = _sync(fake, [_obs(linked, pid=101, sid=SID_A, key=KEY_A)], aliases=_aliases(main))
    assert result["observers"][0]["action"] == "unresolved"
    assert len(fake.workspaces) == 1 and not _mutations(fake)


def test_legacy_dxk_tab_labels_are_recognized_not_duplicated(tmp_path: Path) -> None:
    _main, linked, _ = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    _sync(fake, [_obs(linked, pid=101, sid=SID_A, key=KEY_A)])
    fake.tabs[0]["label"] = "DXK codex #26 0198a1b2 aaaaaa"
    fake.active.clear()
    result = _sync(fake, [_obs(linked, pid=101, sid=SID_A, key=KEY_A)])
    assert result["observers"][0]["action"] != "unresolved"
    assert len(fake.tabs) == 1
    # Tokens lost too: the label alone is never ownership, and nothing duplicates.
    fake.panes[0].pop("tokens")
    again = _sync(fake, [_obs(linked, pid=101, sid=SID_A, key=KEY_A)])
    assert again["observers"][0]["action"] == "unresolved" and len(fake.tabs) == 1
    assert tab_identity_from_label("DXK codex #26 0198a1b2 aaaaaa") == ("codex", "aaaaaa")
    assert tab_identity_from_label("codex #26 aaaaaa") == ("codex", "aaaaaa")
    assert tab_identity_from_label("Pi session") is None


# --------------------------------------------------------------- reconcile
def _with_observer(tmp_path: Path) -> tuple[Path, Path, FakeHerdr]:
    main, linked, _ = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    _sync(fake, [_obs(linked, pid=101, sid=SID_A, key=KEY_A)])
    fake.active.clear()
    return main, linked, fake


def _historic_pane(fake: FakeHerdr, tmp_path: Path, tokens: dict | None) -> None:
    fake.tabs.append({"tab_id": "w1:t9", "workspace_id": "w1", "label": "codex 111111"})
    pane = {
        "pane_id": "w1:p9",
        "workspace_id": "w1",
        "tab_id": "w1:t9",
        "cwd": str(tmp_path / "deleted-worktree"),
    }
    if tokens is not None:
        pane["tokens"] = tokens
    fake.panes.append(pane)


def test_reconcile_renames_verified_workspace_with_deleted_historic_pane(tmp_path: Path) -> None:
    main, _linked, fake = _with_observer(tmp_path)
    _historic_pane(fake, tmp_path, {PANE_TOKEN: "f" * 16})
    config = _cfg(_aliases(main))
    plan = plan_reconcile(config=config, deps=fake.deps())
    assert [c["action"] for c in plan["candidates"]] == ["would_rename"]
    assert not _mutations(fake) and fake.workspaces[0]["label"] != "API"
    applied = plan_reconcile(config=config, apply=True, deps=fake.deps())
    assert [c["action"] for c in applied["candidates"]] == ["renamed"]
    assert fake.workspaces[0]["label"] == "API"
    assert len(fake.tabs) == 2 and not fake.closed_tabs  # panes and tabs preserved
    again = plan_reconcile(config=config, deps=fake.deps())
    assert again["untouched"]["already_current"] == ["w1"] and not again["candidates"]


def test_reconcile_refuses_without_proof(tmp_path: Path) -> None:
    main, _linked, fake = _with_observer(tmp_path)
    config = _cfg(_aliases(main))
    # An unresolvable pane without an observer token is unproven ownership.
    _historic_pane(fake, tmp_path, None)
    refused = plan_reconcile(config=config, deps=fake.deps())
    assert refused["refused"] and not refused["candidates"]
    # A resolvable pane of another family is a conflict.
    fake.panes[-1]["cwd"] = str(_init_repo(tmp_path / "other" / "x"))
    conflict = plan_reconcile(config=config, apply=True, deps=fake.deps())
    assert "different repository family" in conflict["refused"][0]["reason"]
    assert not _mutations(fake)


def test_reconcile_never_renames_a_human_workspace_by_label(tmp_path: Path) -> None:
    main, _linked, _ = _repo_with_worktrees(tmp_path)
    other = _init_repo(tmp_path / "other" / "x")
    fake = FakeHerdr()
    fake.workspaces = [{"workspace_id": "w1", "label": "API", "cwd": str(other)}]
    fake.panes = [{"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "w1:t1", "cwd": str(other)}]
    payload = plan_reconcile(config=_cfg(_aliases(main)), apply=True, deps=fake.deps())
    assert payload["refused"] and not _mutations(fake)
    # token naming another family is refused too
    fake.workspaces[0]["tokens"] = {"devxkit_family": "deadbeef"}
    fake.workspaces[0]["label"] = family_label(_family_of(main))
    assert plan_reconcile(config=_cfg(_aliases(main)), deps=fake.deps())["refused"]


def test_reconcile_refuses_collisions_ambiguity_and_legacy(tmp_path: Path) -> None:
    main, _linked, fake = _with_observer(tmp_path)
    config = _cfg(_aliases(main))
    fake.workspaces.append({"workspace_id": "w7", "label": "API", "cwd": "/x"})
    fake.panes.append({"pane_id": "w7:p1", "workspace_id": "w7", "tab_id": "t", "cwd": "/x"})
    payload = plan_reconcile(config=config, apply=True, deps=fake.deps())
    assert payload["refused"] and not _mutations(fake)
    fake.workspaces[-1]["label"] = "DXK observe codex abcd"
    payload = plan_reconcile(config=config, deps=fake.deps())
    assert payload["unsupported_legacy"][0]["workspace_id"] == "w7"
    assert payload["candidates"][0]["action"] == "would_rename"


def test_reconcile_rechecks_immediately_before_rename(tmp_path: Path) -> None:
    main, _linked, fake = _with_observer(tmp_path)
    family = _family_of(main)
    planned = _evaluate(["herdr"], fake.workspaces, family, "API", fake.deps())
    assert planned["status"] == "would_rename"
    # A collision appears between plan and mutation.
    fake.workspaces.append({"workspace_id": "w8", "label": "API"})
    result = _apply_rename(["herdr"], family, "API", planned, fake.deps())
    assert result["action"] == "refused_on_recheck" and not _mutations(fake)


def test_reconcile_reports_unbound_alias_and_missing_server(tmp_path: Path) -> None:
    _main, linked, fake = _with_observer(tmp_path)
    config = _cfg({str(linked): "WT", str(tmp_path / "gone"): "GONE"})
    payload = plan_reconcile(config=config, deps=fake.deps())
    assert len(payload["untouched"]["unbound_aliases"]) == 2
    down = plan_reconcile(config=config, deps=FakeHerdr(running=False).deps())
    assert down["server"] == "not_running"


# ----------------------------------------------------------------- cleanup
def _two_tabs(tmp_path: Path) -> FakeHerdr:
    _main, linked, detached = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    _sync(
        fake,
        [
            _obs(linked, pid=101, sid=SID_A, key=KEY_A),
            _obs(detached, pid=202, sid=SID_B, key=KEY_B),
        ],
    )
    fake.active.clear()
    return fake


def _pane_of(fake: FakeHerdr, key: str) -> dict:
    return next(p for p in fake.panes if p.get("tokens", {}).get(PANE_TOKEN) == key)


def test_cleanup_dry_run_then_apply_closes_exactly_one_tab(tmp_path: Path) -> None:
    fake = _two_tabs(tmp_path)
    target = _pane_of(fake, KEY_A)
    refused = plan_observer_cleanup(observer_key=KEY_A, deps=fake.deps())
    assert refused["action"] == "refused" and "--verified-complete" in refused["reason"]
    dry = plan_observer_cleanup(pane_id=target["pane_id"], task_complete=True, deps=fake.deps())
    assert dry["action"] == "would_close" and not fake.closed_tabs
    done = plan_observer_cleanup(
        observer_key=KEY_A, task_complete=True, apply=True, deps=fake.deps()
    )
    assert done["action"] == "closed"
    assert fake.closed_tabs == [target["tab_id"]]
    assert len(fake.tabs) == 1 and len(fake.workspaces) == 1


def test_cleanup_refuses_busy_last_tab_multi_pane_and_tokenless(tmp_path: Path) -> None:
    fake = _two_tabs(tmp_path)
    target = _pane_of(fake, KEY_A)
    args = {"observer_key": KEY_A, "task_complete": True, "apply": True}

    fake.active.add(target["pane_id"])
    assert plan_observer_cleanup(**args, deps=fake.deps())["action"] == "refused"
    fake.active.clear()

    fake.panes.append({**target, "pane_id": "extra", "tokens": {}})
    assert "exactly this one pane" in plan_observer_cleanup(**args, deps=fake.deps())["reason"]
    fake.panes.pop()

    del target["tokens"]
    unknown = plan_observer_cleanup(pane_id=target["pane_id"], task_complete=True, deps=fake.deps())
    assert unknown["action"] == "refused" and "observer token" in unknown["reason"]
    target["tokens"] = {PANE_TOKEN: KEY_A}

    other = _pane_of(fake, KEY_B)
    plan_observer_cleanup(observer_key=KEY_B, task_complete=True, apply=True, deps=fake.deps())
    last = plan_observer_cleanup(
        pane_id=target["pane_id"], task_complete=True, apply=True, deps=fake.deps()
    )
    assert "only tab" in last["reason"]
    assert fake.closed_tabs == [other["tab_id"]]


def test_cleanup_legacy_foreign_and_selector_validation(tmp_path: Path) -> None:
    fake = _two_tabs(tmp_path)
    fake.workspaces[0]["label"] = "DXK observe codex abcd"
    legacy = plan_observer_cleanup(observer_key=KEY_A, task_complete=True, deps=fake.deps())
    assert legacy["action"] == "unsupported"
    fake.workspaces[0]["label"] = "API"
    fake.workspaces[0]["tokens"] = {"devxkit_family": "deadbeef"}
    foreign = plan_observer_cleanup(observer_key=KEY_A, task_complete=True, deps=fake.deps())
    assert foreign["action"] == "refused" and not fake.closed_tabs
    missing = plan_observer_cleanup(observer_key="c" * 16, task_complete=True, deps=fake.deps())
    assert missing["action"] == "refused"
    for kwargs in ({}, {"observer_key": KEY_A, "pane_id": "p"}, {"observer_key": "short"}):
        with pytest.raises(HerdrDistributionError):
            plan_observer_cleanup(deps=fake.deps(), **kwargs)


def test_cleanup_accepts_deleted_worktree_with_exact_tokens(tmp_path: Path) -> None:
    fake = _two_tabs(tmp_path)
    _pane_of(fake, KEY_A)["cwd"] = str(tmp_path / "deleted")
    done = plan_observer_cleanup(
        observer_key=KEY_A, task_complete=True, apply=True, deps=fake.deps()
    )
    assert done["action"] == "closed" and len(fake.tabs) == 1


def test_cleanup_without_server_is_reported() -> None:
    payload = plan_observer_cleanup(
        observer_key=KEY_A, task_complete=True, deps=FakeHerdr(running=False).deps()
    )
    assert payload["server"] == "not_running"


def test_cleanup_unknown_inspection_never_plans_or_closes(monkeypatch, tmp_path: Path) -> None:
    fake = _two_tabs(tmp_path)
    monkeypatch.setattr(
        "devxkit.herdr.cleanup._inspect",
        lambda *_args: {"server": "running", "action": "unknown", "checks": []},
    )
    for apply in (False, True):
        result = plan_observer_cleanup(
            observer_key=KEY_A, task_complete=True, apply=apply, deps=fake.deps()
        )
        assert result["action"] == "unknown"
    assert not fake.closed_tabs


def test_cleanup_refuses_replaced_identity_between_checks(monkeypatch, tmp_path: Path) -> None:
    from devxkit.herdr import cleanup

    fake = _two_tabs(tmp_path)
    original = cleanup._inspect
    count = 0

    def inspect(*args):
        nonlocal count
        count += 1
        result = original(*args)
        if count == 2:
            result["target"]["observer_key"] = KEY_B
        return result

    monkeypatch.setattr(cleanup, "_inspect", inspect)
    result = plan_observer_cleanup(
        observer_key=KEY_A, task_complete=True, apply=True, deps=fake.deps()
    )
    assert result["action"] == "refused" and not fake.closed_tabs


def test_cleanup_post_close_query_failure_reports_unknown(monkeypatch, tmp_path: Path) -> None:
    from devxkit.herdr import cleanup

    fake = _two_tabs(tmp_path)
    original = cleanup._pane_list

    def pane_list(*args):
        if fake.closed_tabs:
            raise HerdrDistributionError("post-close list unavailable")
        return original(*args)

    monkeypatch.setattr(cleanup, "_pane_list", pane_list)
    result = plan_observer_cleanup(
        observer_key=KEY_A, task_complete=True, apply=True, deps=fake.deps()
    )
    assert result["action"] == "unknown"
    assert len(fake.closed_tabs) == 1
