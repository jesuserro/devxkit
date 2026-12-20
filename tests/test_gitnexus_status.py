"""Tests for shared GitNexus freshness and `devxkit gitnexus status`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from devxkit.agent.inventory import InventoryDeps, build_inventory
from devxkit.gitnexus.freshness import (
    build_gitnexus_freshness,
    classify_gitnexus_freshness,
    freshness_for_inventory,
    freshness_status_payload,
    render_gitnexus_status,
)
from devxkit.main import app

runner = CliRunner()


def _fake_git(
    *, head: str = "abc", branch: str = "main", dirty: bool = False, linked: bool = False
):
    def _run(argv, cwd=None, check=False, capture_output=True, text=True):
        del check, capture_output, text
        if argv[1:] == ["rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"]:
            common = Path(cwd) / ".git"
            git_dir = common / "worktrees/task" if linked else common
            return SimpleNamespace(returncode=0, stdout=f"{git_dir}\n{common}\n", stderr="")
        if argv[:2] == ["git", "rev-parse"] and argv[2] == "HEAD":
            return SimpleNamespace(returncode=0, stdout=head + "\n", stderr="")
        if argv[:3] == ["git", "branch", "--show-current"]:
            return SimpleNamespace(returncode=0, stdout=branch + "\n", stderr="")
        if argv[:3] == ["git", "status", "--porcelain"]:
            stdout = " M file.py\n" if dirty else ""
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    return _run


def _write_meta(root: Path, *, last_commit: str = "abc", branch: str = "main") -> None:
    meta = root / ".gitnexus"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "meta.json").write_text(
        json.dumps(
            {
                "lastCommit": last_commit,
                "repoPath": str(root),
                "branch": branch,
                "indexedAt": "2026-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )


def test_missing_meta(tmp_path: Path) -> None:
    report = build_gitnexus_freshness(tmp_path, git_run=_fake_git())
    assert report.index_state == "MISSING"
    assert report.reason_code == "missing_meta"


def test_current(tmp_path: Path) -> None:
    _write_meta(tmp_path)
    report = build_gitnexus_freshness(
        tmp_path, git_run=_fake_git(head="abc", branch="main", dirty=False)
    )
    assert report.index_state == "CURRENT"
    assert report.reason_code == "current"


def test_dirty_potentially_stale(tmp_path: Path) -> None:
    _write_meta(tmp_path)
    report = build_gitnexus_freshness(
        tmp_path, git_run=_fake_git(head="abc", branch="main", dirty=True)
    )
    assert report.index_state == "POTENTIALLY_STALE"
    assert report.reason_code == "working_tree_dirty"


def test_stale_vs_head(tmp_path: Path) -> None:
    _write_meta(tmp_path, last_commit="old")
    report = build_gitnexus_freshness(
        tmp_path, git_run=_fake_git(head="new", branch="main", dirty=False)
    )
    assert report.index_state == "STALE_VS_HEAD"
    assert report.reason_code == "last_commit_differs"


def test_branch_mismatch(tmp_path: Path) -> None:
    _write_meta(tmp_path, branch="feature/a")
    report = build_gitnexus_freshness(
        tmp_path, git_run=_fake_git(head="abc", branch="main", dirty=False)
    )
    assert report.index_state == "BRANCH_MISMATCH"
    assert report.reason_code == "branch_mismatch"


def test_invalid_meta(tmp_path: Path) -> None:
    meta = tmp_path / ".gitnexus"
    meta.mkdir()
    (meta / "meta.json").write_text("{not-json", encoding="utf-8")
    report = build_gitnexus_freshness(tmp_path, git_run=_fake_git())
    assert report.index_state == "UNKNOWN"
    assert report.reason_code == "invalid_meta"


def test_human_renderer_includes_state_and_reason(tmp_path: Path) -> None:
    _write_meta(tmp_path)
    report = build_gitnexus_freshness(tmp_path, git_run=_fake_git(head="abc", dirty=True))
    text = render_gitnexus_status(report)
    assert "POTENTIALLY_STALE" in text
    assert "working tree" in text.lower()
    assert "never analyzes" in text


def test_json_payload_schema(tmp_path: Path) -> None:
    _write_meta(tmp_path)
    report = build_gitnexus_freshness(tmp_path, git_run=_fake_git(dirty=True))
    payload = freshness_status_payload(report)
    assert payload["schema_version"] == 1
    assert payload["generator"] == "devxkit gitnexus status"
    assert payload["status"] == "POTENTIALLY_STALE"
    assert payload["reason"] == "working_tree_dirty"
    assert payload["indexed_head"] == "abc"
    assert payload["working_tree_dirty"] is True
    json.dumps(payload)


def test_inventory_shares_builder_semantics(tmp_path: Path) -> None:
    _write_meta(tmp_path)
    git_run = _fake_git(head="abc", branch="main", dirty=True)
    report = build_gitnexus_freshness(tmp_path, git_run=git_run)
    inventory = build_inventory(
        tmp_path,
        deps=InventoryDeps(git_run=git_run),
    )
    section = freshness_for_inventory(report)
    assert inventory["gitnexus"]["index_state"] == section["index_state"] == "POTENTIALLY_STALE"
    assert inventory["gitnexus"]["reason_code"] == section["reason_code"]
    assert inventory["gitnexus"]["hint"] == "devxkit gitnexus status"


def test_cli_status_human_and_json(tmp_path: Path, monkeypatch) -> None:
    _write_meta(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "devxkit.gitnexus.cli.build_gitnexus_freshness",
        lambda _root: build_gitnexus_freshness(tmp_path, git_run=_fake_git(dirty=True)),
    )
    human = runner.invoke(app, ["gitnexus", "status"])
    assert human.exit_code == 0, human.stdout + human.stderr
    assert "POTENTIALLY_STALE" in human.stdout

    raw = runner.invoke(app, ["gitnexus", "status", "--json"])
    assert raw.exit_code == 0, raw.stdout + raw.stderr
    data = json.loads(raw.stdout)
    assert data["status"] == "POTENTIALLY_STALE"
    assert data["reason"] == "working_tree_dirty"
    assert raw.stdout.endswith("\n")
    assert not raw.stdout.endswith("\n\n")


def test_status_does_not_invoke_analyze(tmp_path: Path, monkeypatch) -> None:
    calls: list[list[str]] = []

    def tracking_run(argv, cwd=None, check=False, capture_output=True, text=True):
        del cwd, check, capture_output, text
        calls.append(list(argv))
        if argv[:2] == ["git", "rev-parse"]:
            return SimpleNamespace(returncode=0, stdout="abc\n", stderr="")
        if argv[:3] == ["git", "branch", "--show-current"]:
            return SimpleNamespace(returncode=0, stdout="main\n", stderr="")
        if argv[:3] == ["git", "status", "--porcelain"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"unexpected: {argv}")

    monkeypatch.setattr(subprocess, "run", tracking_run)
    build_gitnexus_freshness(tmp_path, git_run=tracking_run)
    assert calls
    for argv in calls:
        assert argv[0] == "git"
        assert "analyze" not in " ".join(argv)


def test_help_lists_status(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["gitnexus", "--help"], env={"DEVXKIT_DOTFILES_ROOT": str(tmp_path)}
    )
    assert result.exit_code == 0
    assert "status" in result.stdout


def test_classify_reason_codes() -> None:
    _, code, _ = classify_gitnexus_freshness(
        meta_exists=True,
        last_commit="a",
        head="a",
        meta_branch="main",
        current_branch="main",
        working_tree_dirty=True,
    )
    assert code == "working_tree_dirty"


def test_linked_worktree_metadata_is_baseline_only(tmp_path: Path) -> None:
    # A linked checkout can contain copied commit-current metadata.
    (tmp_path / ".git").write_text("gitdir: /synthetic/worktrees/task\n")
    _write_meta(tmp_path)
    report = build_gitnexus_freshness(tmp_path, git_run=_fake_git(linked=True))
    assert report.index_state == "CURRENT"
    payload = freshness_status_payload(report)
    assert payload["linked_worktree"] is True
    assert payload["evidence_scope"] == "baseline_only"
    assert freshness_for_inventory(report)["evidence_scope"] == "baseline_only"
    assert "baseline only" in render_gitnexus_status(report)


def test_primary_checkout_evidence_scope(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    assert build_gitnexus_freshness(tmp_path, git_run=_fake_git()).evidence_scope == "unverified"
    _write_meta(tmp_path)
    assert (
        build_gitnexus_freshness(tmp_path, git_run=_fake_git()).evidence_scope
        == "checkout_freshness"
    )
    assert (
        build_gitnexus_freshness(tmp_path, git_run=_fake_git(head="new")).evidence_scope
        == "baseline_only"
    )
    assert (
        build_gitnexus_freshness(tmp_path, git_run=_fake_git(dirty=True)).evidence_scope
        == "baseline_only"
    )


def test_git_file_with_equal_git_and_common_dirs_is_not_linked(tmp_path: Path) -> None:
    (tmp_path / ".git").write_text("gitdir: /synthetic/separate-git-dir\n")
    _write_meta(tmp_path)
    report = build_gitnexus_freshness(tmp_path, git_run=_fake_git())
    assert report.linked_worktree is False
    assert report.evidence_scope == "checkout_freshness"


def test_current_metadata_requires_matching_repo_path(tmp_path: Path) -> None:
    _write_meta(tmp_path)
    meta = tmp_path / ".gitnexus" / "meta.json"
    payload = json.loads(meta.read_text())
    payload["repoPath"] = str(tmp_path / "foreign")
    meta.write_text(json.dumps(payload))
    report = build_gitnexus_freshness(tmp_path, git_run=_fake_git())
    assert report.index_state == "CURRENT"
    assert report.repo_path_matches is False
    assert report.evidence_scope == "unverified"
    del payload["repoPath"]
    meta.write_text(json.dumps(payload))
    report = build_gitnexus_freshness(tmp_path, git_run=_fake_git())
    assert report.repo_path_matches is None
    assert report.evidence_scope == "unverified"
