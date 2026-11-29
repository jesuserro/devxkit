"""Native repository-family layout for Herdr observers (issue #26).

Deterministic grouping evidence: real Git checkouts and worktrees resolve
through the canonical common dir; Herdr interactions stay synthetic. The
safety contract (no close/move/rename of foreign state, busy panes untouched,
fail-closed ambiguity) is asserted on the recorded fake command stream.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from devxkit.herdr.distribution import HerdrDistributionError
from devxkit.herdr.layout import (
    family_label,
    resolve_repo_family,
    tab_label,
)
from devxkit.herdr.observe import (
    Observation,
    _dedupe_targets,
    _Target,
    sync_observers,
)
from tests.test_herdr_observe import FakeHerdr

SID_A = "0198a1b2-c3d4-7e5f-8a9b-000000000101"
SID_B = "0198a1b2-c3d4-7e5f-8a9b-000000000202"


def _git(*args: str) -> str:
    completed = subprocess.run(
        ["git", *args], capture_output=True, text=True, timeout=60, check=False
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout


def _init_repo(path: Path) -> Path:
    _git("init", "-q", "-b", "main", str(path))
    _git(
        "-C",
        str(path),
        "-c",
        "user.name=t",
        "-c",
        "user.email=a@b.c",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "c1",
    )
    return path


def _repo_with_worktrees(base: Path) -> tuple[Path, Path, Path]:
    main = _init_repo(base / "example-api")
    linked = base / "example-api-wt26"
    _git("-C", str(main), "worktree", "add", "-q", str(linked), "-b", "feat/26")
    detached = base / "example-api-detached"
    _git("-C", str(main), "worktree", "add", "-q", "--detach", str(detached))
    return main, linked, detached


def _obs(cwd: Path, *, pid: int, sid: str, key: str) -> Observation:
    return Observation(
        agent="codex",
        pid=pid,
        starttime_ticks=pid * 10,
        identity=f"{pid}:{pid * 10}",
        state="RUNNING",
        cwd=str(cwd),
        repo_root=str(cwd),
        worktree=True,
        session_ref=sid,
        evidence="pid+starttime and exact open rollout inode/device",
        observer_key=key,
    )


def _target(cwd: str, key: str, *, mode: str = "log-only") -> _Target:
    return _Target(
        label=f"DXK observe codex {key}",
        key=key,
        cwd=cwd,
        tail_args=("agent", "tail", "codex"),
        identity=None,
        mode=mode,
        agent="codex",
        session_ref=SID_A,
    )


def _sync(fake: FakeHerdr, observations, **kw):
    return sync_observers(observations, [], deps=fake.deps(), command_prefix=("devxkit",), **kw)


def _family_of(cwd: Path):
    family = resolve_repo_family(str(cwd))
    assert family is not None
    return family


# --------------------------------------------------------------------------
# Repository-family resolution
# --------------------------------------------------------------------------


def test_family_resolution_groups_linked_and_detached_worktrees(tmp_path: Path) -> None:
    main, linked, detached = _repo_with_worktrees(tmp_path)
    family = _family_of(main)
    assert family.source == "git-family" and family.name == "example-api"
    assert family.canonical_checkout == str(main.resolve())
    for checkout in (linked, detached):
        other = _family_of(checkout)
        assert other.family_key == family.family_key
        assert family_label(other) == family_label(family)


def test_other_repo_same_basename_is_a_separate_family(tmp_path: Path) -> None:
    main, _linked, _detached = _repo_with_worktrees(tmp_path / "one")
    other = _init_repo(tmp_path / "two" / "example-api")
    assert _family_of(other).family_key != _family_of(main).family_key
    assert _family_of(other).name == "example-api"  # same readable name, distinct identity
    assert family_label(_family_of(other)) != family_label(_family_of(main))


def test_family_resolution_realpaths_and_bare_repos(tmp_path: Path) -> None:
    real = tmp_path / "real"
    _init_repo(real)
    via_link = tmp_path / "link"
    via_link.symlink_to(real)
    assert _family_of(via_link).family_key == _family_of(real).family_key
    bare = _init_repo(tmp_path / "warehouse.git") if False else tmp_path / "warehouse.git"
    _git("init", "-q", "--bare", str(bare))
    bare_family = _family_of(bare)
    assert bare_family.source == "git-family" and bare_family.name == "warehouse"


def test_non_git_directories_fall_back_to_standalone_families(tmp_path: Path) -> None:
    plain = tmp_path / "plain work"
    plain.mkdir()
    family = _family_of(plain)
    assert family.source == "standalone-dir" and family.name == "plain-work"
    assert family.family_key == f"standalone:{plain.resolve()}"
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / ".git").mkdir()
    (broken / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    assert _family_of(broken).source == "standalone-dir"
    assert resolve_repo_family(str(tmp_path / "missing")) is None


# --------------------------------------------------------------------------
# One space per family, one tab per session
# --------------------------------------------------------------------------


def test_same_repo_worktrees_share_one_family_workspace(tmp_path: Path) -> None:
    _main, linked, detached = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    result = _sync(
        fake,
        [
            _obs(linked, pid=101, sid=SID_A, key="a" * 16),
            _obs(detached, pid=202, sid=SID_B, key="b" * 16),
        ],
        issue="26",
    )
    assert [o["action"] for o in result["observers"]] == ["created", "created"]
    assert all(o["layout"] == "family-tab" for o in result["observers"])
    assert len(fake.workspaces) == 1 and len(fake.tabs) == 2
    expected = family_label(_family_of(linked))
    assert fake.workspaces[0]["label"] == expected
    assert {p["cwd"] for p in fake.panes} == {str(linked), str(detached)}
    assert sorted(t["label"] for t in fake.tabs) == sorted(
        (tab_label("codex", SID_A, "a" * 16, "26"), tab_label("codex", SID_B, "b" * 16, "26"))
    )
    assert fake.tabs[0]["label"].startswith("DXK codex #26 ")
    observer = result["observers"][0]
    assert observer["family"]["name"] == "example-api"
    assert observer["family"]["source"] == "git-family"
    assert observer["tab_id"] and observer["pane_id"]
    # creation carries no-focus and native ownership tokens
    create_calls = [c for c in fake.calls if "create" in c]
    assert all("--no-focus" in c for c in create_calls)
    assert any("devxkit_family=" in " ".join(c) for c in fake.calls)
    assert any("devxkit_observer=" in " ".join(c) for c in fake.calls)
    rename_calls = [c for c in fake.calls if c[1:3] == ["tab", "rename"]]
    assert len(rename_calls) == 1  # only the auto-created first tab


def test_sessions_in_one_non_repo_directory_share_a_standalone_space(
    tmp_path: Path,
) -> None:
    plain = tmp_path / "lab"
    plain.mkdir()
    fake = FakeHerdr()
    result = _sync(
        fake,
        [
            _obs(plain, pid=101, sid=SID_A, key="a" * 16),
            _obs(plain, pid=202, sid=SID_B, key="b" * 16),
        ],
    )
    assert [o["action"] for o in result["observers"]] == ["created", "created"]
    assert len(fake.workspaces) == 1 and len(fake.tabs) == 2
    assert fake.workspaces[0]["label"].startswith("DXK dir lab ")
    assert fake.tabs[0]["label"].startswith("DXK codex ")
    assert "# " not in fake.tabs[0]["label"]  # no issue given


def test_auto_tab_is_renamed_to_the_first_target_label(tmp_path: Path) -> None:
    _main, linked, _detached = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    _sync(fake, [_obs(linked, pid=101, sid=SID_A, key="a" * 16)])
    rename = next(c for c in fake.calls if c[1:3] == ["tab", "rename"])
    assert rename[3] == "w1:t1"  # only the tab this sync just created
    assert rename[4] == tab_label("codex", SID_A, "a" * 16, None)
    assert fake.tabs[0]["label"] == rename[4]  # rename took effect
    # the auto tab hosts the pane: no extra tab was created
    assert len(fake.tabs) == 1 and len(fake.panes) == 1


def test_second_sync_reuses_tabs_without_duplicates(tmp_path: Path) -> None:
    _main, linked, detached = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    observations = [
        _obs(linked, pid=101, sid=SID_A, key="a" * 16),
        _obs(detached, pid=202, sid=SID_B, key="b" * 16),
    ]
    first = _sync(fake, observations)
    second = _sync(fake, observations)
    assert [o["action"] for o in first["observers"]] == ["created", "created"]
    assert [o["action"] for o in second["observers"]] == ["reused", "reused"]
    assert len(fake.workspaces) == 1 and len(fake.tabs) == 2 and len(fake.panes) == 2
    assert len([c for c in fake.calls if "run" in c]) == 2
    fake.active.clear()
    third = _sync(fake, observations)
    assert [o["action"] for o in third["observers"]] == ["synced", "synced"]


# --------------------------------------------------------------------------
# Refusals: labels are never trusted alone
# --------------------------------------------------------------------------


def test_duplicate_family_labels_are_refused(tmp_path: Path) -> None:
    _main, linked, _detached = _repo_with_worktrees(tmp_path)
    label = family_label(_family_of(linked))
    fake = FakeHerdr()
    fake.workspaces = [
        {"workspace_id": "w1", "label": label, "cwd": str(linked)},
        {"workspace_id": "w2", "label": label, "cwd": str(linked)},
    ]
    result = _sync(fake, [_obs(linked, pid=101, sid=SID_A, key="a" * 16)])
    assert result["observers"][0]["action"] == "unresolved"
    assert "several workspaces already carry the family label" in result["observers"][0]["note"]
    assert not any("create" in c or "run" in c for c in fake.calls)


def test_foreign_family_workspace_is_never_claimed(tmp_path: Path) -> None:
    _main, linked, _detached = _repo_with_worktrees(tmp_path / "one")
    elsewhere = _init_repo(tmp_path / "two" / "other-api")
    label = family_label(_family_of(linked))
    fake = FakeHerdr()
    fake.workspaces = [{"workspace_id": "w1", "label": label, "cwd": str(elsewhere)}]
    fake.panes = [
        {"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "w1:t1", "cwd": str(elsewhere)}
    ]
    result = _sync(fake, [_obs(linked, pid=101, sid=SID_A, key="a" * 16)])
    assert result["observers"][0]["action"] == "unresolved"
    assert "not verified as this repository family" in result["observers"][0]["note"]
    mutating = [c for c in fake.calls if any(k in c for k in ("create", "run", "rename"))]
    assert mutating == []
    assert len(fake.workspaces) == 1  # untouched, nothing closed or migrated


def test_tokenless_family_workspace_is_reused_via_exact_pane_cwds(tmp_path: Path) -> None:
    """Server restarts drop native tokens; exact pane cwds still verify the family."""
    main, linked, _detached = _repo_with_worktrees(tmp_path)
    label = family_label(_family_of(linked))
    fake = FakeHerdr()
    fake.workspaces = [{"workspace_id": "w1", "label": label, "cwd": str(main)}]
    fake.panes = [{"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "w1:t1", "cwd": str(main)}]
    fake.tabs = [{"tab_id": "w1:t1", "workspace_id": "w1", "label": "1"}]
    result = _sync(fake, [_obs(linked, pid=101, sid=SID_A, key="a" * 16)])
    assert result["observers"][0]["action"] == "created"
    assert len(fake.workspaces) == 1  # reused, not duplicated
    assert len(fake.tabs) == 2  # the existing tab stays; one observer tab added


def test_duplicate_tab_labels_are_refused(tmp_path: Path) -> None:
    _main, linked, _detached = _repo_with_worktrees(tmp_path)
    family = _family_of(linked)
    fake = FakeHerdr()
    fake.workspaces = [
        {
            "workspace_id": "w1",
            "label": family_label(family),
            "cwd": str(linked),
            "tokens": {"devxkit_family": family.identity},
        }
    ]
    name = tab_label("codex", SID_A, "a" * 16, None)
    fake.tabs = [
        {"tab_id": "w1:t1", "workspace_id": "w1", "label": name},
        {"tab_id": "w1:t2", "workspace_id": "w1", "label": name},
    ]
    fake.panes = [
        {"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "w1:t1", "cwd": str(linked)},
        {"pane_id": "w1:p2", "workspace_id": "w1", "tab_id": "w1:t2", "cwd": str(linked)},
    ]
    result = _sync(fake, [_obs(linked, pid=101, sid=SID_A, key="a" * 16)])
    assert result["observers"][0]["action"] == "unresolved"
    assert "several tabs already carry the observer label" in result["observers"][0]["note"]
    assert not any("run" in c for c in fake.calls)


def test_tab_with_matching_label_but_wrong_cwd_is_refused(tmp_path: Path) -> None:
    _main, linked, detached = _repo_with_worktrees(tmp_path)
    family = _family_of(linked)
    name = tab_label("codex", SID_A, "a" * 16, None)
    fake = FakeHerdr()
    fake.workspaces = [
        {
            "workspace_id": "w1",
            "label": family_label(family),
            "cwd": str(linked),
            "tokens": {"devxkit_family": family.identity},
        }
    ]
    fake.tabs = [{"tab_id": "w1:t1", "workspace_id": "w1", "label": name}]
    fake.panes = [
        {"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "w1:t1", "cwd": str(detached)}
    ]
    result = _sync(fake, [_obs(linked, pid=101, sid=SID_A, key="a" * 16)])
    assert result["observers"][0]["action"] == "unresolved"
    assert "not single-pane at the exact worktree" in result["observers"][0]["note"]
    assert not any("run" in c or "rename" in c for c in fake.calls)


def test_legacy_v1_1_observer_workspace_is_reused_first(tmp_path: Path) -> None:
    _main, linked, _detached = _repo_with_worktrees(tmp_path)
    observation = _obs(linked, pid=101, sid=SID_A, key="a" * 16)
    legacy_label = f"DXK observe codex {observation.observer_key}"
    fake = FakeHerdr()
    fake.workspaces = [{"workspace_id": "w1", "label": legacy_label, "cwd": str(linked)}]
    fake.panes = [{"pane_id": "w1:p1", "workspace_id": "w1", "tab_id": "w1:t1", "cwd": str(linked)}]
    fake.tabs = [{"tab_id": "w1:t1", "workspace_id": "w1", "label": "1"}]
    result = _sync(fake, [observation])
    observer = result["observers"][0]
    assert observer["action"] == "synced" and observer["layout"] == "legacy-workspace"
    assert observer["note"].startswith("v1.1 observer workspace reused unchanged")
    assert len(fake.workspaces) == 1  # no family space created
    assert all(c[1] != "tab" for c in fake.calls)  # no tab surface on the legacy path
    assert len([c for c in fake.calls if "run" in c]) == 1


def test_unsupported_tab_api_fails_closed(tmp_path: Path) -> None:
    _main, linked, _detached = _repo_with_worktrees(tmp_path)
    family = _family_of(linked)
    fake = FakeHerdr()
    fake.workspaces = [
        {
            "workspace_id": "w1",
            "label": family_label(family),
            "cwd": str(linked),
            "tokens": {"devxkit_family": family.identity},
        }
    ]
    fake._fail("tab", "list", "method_not_supported")
    with pytest.raises(HerdrDistributionError, match="Unable to list Herdr tabs"):
        _sync(fake, [_obs(linked, pid=101, sid=SID_A, key="a" * 16)])
    assert not any("run" in c or "create" in c[1:3] for c in fake.calls)


def test_conflicting_targets_sharing_one_session_key_are_refused() -> None:
    first = _target("/srv/a", "k" * 16, mode="process")
    second = _target("/srv/a", "k" * 16, mode="log-only")
    kept, conflicts = _dedupe_targets([first, second])
    assert len(kept) == 0 and len(conflicts) == 2
    assert conflicts[0]["action"] == "unresolved"
    assert conflicts[0]["note"] == "conflicting targets share one session key"
    exact, _ = _dedupe_targets([first, first])
    assert len(exact) == 1  # identical duplicates collapse into one observer


def test_tab_labels_with_identical_session_prefixes_stay_distinct() -> None:
    same_prefix = "0198a1b2-c3d4-7e5f-8a9b-000000000101"
    one = tab_label("codex", same_prefix, "a" * 16, "26")
    two = tab_label("codex", same_prefix, "b" * 16, "26")
    assert one != two  # the deterministic session key disambiguates the label
    assert one.split()[-1] != two.split()[-1]
    assert tab_label("codex", same_prefix, "a" * 16, None) != one  # issue part is explicit


def test_issue_label_change_does_not_duplicate_observer(tmp_path: Path) -> None:
    _main, linked, _detached = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    observation = _obs(linked, pid=101, sid=SID_A, key="a" * 16)
    _sync(fake, [observation], issue="26")
    result = _sync(fake, [observation], issue="27")
    assert result["observers"][0]["action"] == "reused"
    assert len(fake.tabs) == 1


def test_matching_tab_without_ownership_is_never_run(tmp_path: Path) -> None:
    _main, linked, _detached = _repo_with_worktrees(tmp_path)
    fake = FakeHerdr()
    observation = _obs(linked, pid=101, sid=SID_A, key="a" * 16)
    _sync(fake, [observation], issue="26")
    fake.panes[0].pop("tokens")
    fake.active.clear()
    fake.calls.clear()
    result = _sync(fake, [observation], issue="27")
    assert result["observers"][0]["action"] == "unresolved"
    assert "no verified observer token" in result["observers"][0]["note"]
    assert len(fake.tabs) == 1
    assert not any("run" in c for c in fake.calls)
