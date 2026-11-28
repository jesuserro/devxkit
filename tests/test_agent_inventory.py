"""Tests for read-only `devxkit agent inventory`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from devxkit.agent.config import AgentConfig, AgentConfigError
from devxkit.agent.inventory import (
    LIFECYCLE_ENTRIES,
    InventoryDeps,
    build_inventory,
    classify_gitnexus_freshness,
    render_inventory,
    render_inventory_json,
)
from devxkit.agent.validation_targets import ValidationCommandAssessment, ValidationCommandsReport
from devxkit.context.inspect_package_scripts import PackageScriptsInspection
from devxkit.main import app
from devxkit.tools.status import ToolchainStatusReport, ToolRow

runner = CliRunner()


def _write_project_toml(root: Path, body: str) -> Path:
    path = root / ".project.toml"
    path.write_text(body, encoding="utf-8")
    return path


def _fake_git(*, head: str = "abc", branch: str = "main", dirty: bool = False):
    def _run(argv, cwd=None, check=False, capture_output=True, text=True):
        del cwd, check, capture_output, text
        if argv[:2] == ["git", "rev-parse"] and argv[2] == "HEAD":
            return SimpleNamespace(returncode=0, stdout=head + "\n", stderr="")
        if argv[:3] == ["git", "branch", "--show-current"]:
            return SimpleNamespace(returncode=0, stdout=branch + "\n", stderr="")
        if argv[:3] == ["git", "status", "--porcelain"]:
            stdout = " M file.py\n" if dirty else ""
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    return _run


def _tools_report(root: Path, dotfiles_root: Path | None = None) -> ToolchainStatusReport:
    return ToolchainStatusReport(
        root=root,
        rows=(
            ToolRow("ty", "uv", ">=0", "0.1", "0.1", "OK"),
            ToolRow("ruff", "uv", ">=0", "0.2", "0.2", "OK"),
            ToolRow("pytest", "uv", ">=0", "0.3", "0.3", "OK"),
            ToolRow("actionlint", "mise", "1.0", "1.0", "1.0", "OK", legacy=True),
            ToolRow("osv-scanner", "mise", "1.0", "1.0", "1.0", "OK", legacy=True),
        ),
        notes=("Status is read-only and offline; locked != latest is not a failure.",),
        dotfiles_root=dotfiles_root,
    )


def _skills_index(count: int = 2):
    records = [SimpleNamespace(id=f"skill-{idx}", effective=True) for idx in range(count)] + [
        SimpleNamespace(id="shadowed", effective=False)
    ]
    return SimpleNamespace(records=records)


def _base_deps(
    tmp_path: Path,
    *,
    config: AgentConfig | None = None,
    config_error: Exception | None = None,
    package_present: bool = False,
    package_scripts: tuple[str, ...] = (),
    git_run=None,
    make_targets: set[str] | frozenset[str] | tuple[str, ...] = (),
) -> InventoryDeps:
    def load_config(_root: Path) -> AgentConfig:
        if config_error is not None:
            raise config_error
        return config if config is not None else AgentConfig()

    return InventoryDeps(
        load_config=load_config,
        find_project_toml=lambda root: (
            root / ".project.toml" if (root / ".project.toml").is_file() else None
        ),
        resolve_dotfiles=lambda: tmp_path,
        build_tools=lambda root, dotfiles_root=None: _tools_report(root, dotfiles_root),
        build_skills=lambda _root: _skills_index(),
        inspect_packages=lambda _root: PackageScriptsInspection(
            package_json_present=package_present,
            scripts=package_scripts,
            package_manager="npm" if package_present else None,
        ),
        context_output_dir=lambda _root: ".agents/context",
        collect_make_targets=lambda _root: set(make_targets),
        assess_validation=lambda _root, commands: ValidationCommandsReport(
            assessments=tuple(
                ValidationCommandAssessment(command=item, status="ok", detail="ok")
                for item in commands
            )
        ),
        git_run=git_run or _fake_git(),
    )


def test_classify_gitnexus_states() -> None:
    assert (
        classify_gitnexus_freshness(
            meta_exists=False,
            last_commit=None,
            head="a",
            meta_branch=None,
            current_branch="main",
            working_tree_dirty=False,
        )[0]
        == "MISSING"
    )
    assert (
        classify_gitnexus_freshness(
            meta_exists=True,
            last_commit="old",
            head="new",
            meta_branch="main",
            current_branch="main",
            working_tree_dirty=False,
        )[0]
        == "STALE_VS_HEAD"
    )
    assert (
        classify_gitnexus_freshness(
            meta_exists=True,
            last_commit="same",
            head="same",
            meta_branch="feature/a",
            current_branch="main",
            working_tree_dirty=False,
        )[0]
        == "BRANCH_MISMATCH"
    )
    assert (
        classify_gitnexus_freshness(
            meta_exists=True,
            last_commit="same",
            head="same",
            meta_branch="main",
            current_branch="main",
            working_tree_dirty=True,
        )[0]
        == "POTENTIALLY_STALE"
    )
    assert (
        classify_gitnexus_freshness(
            meta_exists=True,
            last_commit="same",
            head="same",
            meta_branch="main",
            current_branch="main",
            working_tree_dirty=False,
        )[0]
        == "CURRENT"
    )
    assert (
        classify_gitnexus_freshness(
            meta_exists=True,
            last_commit=None,
            head="same",
            meta_branch=None,
            current_branch="main",
            working_tree_dirty=False,
        )[0]
        == "UNKNOWN"
    )


def test_stale_vs_head_precedes_branch_mismatch() -> None:
    state, code, _ = classify_gitnexus_freshness(
        meta_exists=True,
        last_commit="old",
        head="new",
        meta_branch="feature",
        current_branch="main",
        working_tree_dirty=True,
    )
    assert state == "STALE_VS_HEAD"
    assert code == "last_commit_differs"


def test_inventory_project_present_and_validation(tmp_path: Path) -> None:
    _write_project_toml(
        tmp_path,
        """
[project]
name = "demo"

[devxkit.agent]
runs_dir = ".agent-runs"

[devxkit.agent.validation]
commands = ["make check", "make test"]
""",
    )
    config = AgentConfig(validation_commands=("make check", "make test"), runs_dir=".agent-runs")
    inventory = build_inventory(
        tmp_path,
        deps=_base_deps(tmp_path, config=config, git_run=_fake_git(head="abc")),
    )
    assert inventory["schema_version"] == 1
    assert inventory["generator"] == "devxkit agent inventory"
    assert inventory["project"]["project_toml"] == "present"
    assert inventory["validation"]["command_count"] == 2
    assert inventory["validation"]["commands"] == ["make check", "make test"]
    assert inventory["validation"]["role"] == "authoritative"
    assert inventory["project"]["runs_dir"] == ".agent-runs"
    assert "devxkit" in inventory["project"]["sections_present"]


def test_inventory_project_missing(tmp_path: Path) -> None:
    inventory = build_inventory(tmp_path, deps=_base_deps(tmp_path))
    assert inventory["project"]["project_toml"] == "missing"
    assert inventory["project"]["using_defaults"] is True
    assert inventory["validation"]["command_count"] == 0


def test_inventory_malformed_config(tmp_path: Path) -> None:
    _write_project_toml(tmp_path, "not = [valid")
    deps = _base_deps(
        tmp_path,
        config_error=AgentConfigError("unable to read valid TOML"),
    )
    inventory = build_inventory(tmp_path, deps=deps)
    assert inventory["project"]["config_error"]
    assert inventory["validation"]["command_count"] == 0


def test_lifecycle_mutability_labels() -> None:
    by_id = {entry.id: entry for entry in LIFECYCLE_ENTRIES}
    assert by_id["agent_doctor"].effects == ("READ_ONLY",)
    assert by_id["agent_preflight"].effects == ("READ_ONLY",)
    assert by_id["agent_postflight"].effects == ("READ_ONLY",)
    assert by_id["slice_prepare"].effects == ("WRITES",)
    assert by_id["slice_start"].effects == ("MUTATES_GIT",)
    assert by_id["agent_validate"].effects == ("EXECUTES",)
    assert "NETWORK" in by_id["agent_run"].effects


def test_tools_reuse_ownership(tmp_path: Path) -> None:
    inventory = build_inventory(tmp_path, deps=_base_deps(tmp_path))
    assert inventory["tools"]["available"] is True
    assert inventory["tools"]["by_owner"]["uv"] == ["ty", "ruff", "pytest"]
    assert inventory["tools"]["by_owner"]["mise"] == ["actionlint", "osv-scanner"]
    assert inventory["tools"]["entrypoint"] == "devxkit tools status"


def test_tools_project_first_without_dotfiles(tmp_path: Path) -> None:
    deps = _base_deps(tmp_path)
    deps = InventoryDeps(
        load_config=deps.load_config,
        find_project_toml=deps.find_project_toml,
        resolve_dotfiles=lambda: None,
        build_tools=deps.build_tools,
        build_skills=deps.build_skills,
        inspect_packages=deps.inspect_packages,
        context_output_dir=deps.context_output_dir,
        collect_make_targets=deps.collect_make_targets,
        assess_validation=deps.assess_validation,
        git_run=deps.git_run,
    )
    inventory = build_inventory(tmp_path, deps=deps)
    assert inventory["tools"]["available"] is True
    assert inventory["tools"]["project_root"] == str(tmp_path)
    assert "dotfiles_root" not in inventory["tools"]
    assert inventory["tools"]["by_owner"]["uv"] == ["ty", "ruff", "pytest"]


def test_tools_records_include_legacy_flag(tmp_path: Path) -> None:
    inventory = build_inventory(tmp_path, deps=_base_deps(tmp_path))
    rows = inventory["tools"]["rows"]
    uv_rows = [row for row in rows if row["owner"] == "uv"]
    mise_rows = [row for row in rows if row["owner"] == "mise"]
    assert all(row["legacy"] is False for row in uv_rows)
    assert all(row["legacy"] is True for row in mise_rows)


def test_package_scripts_present_and_absent(tmp_path: Path) -> None:
    present = build_inventory(
        tmp_path,
        deps=_base_deps(
            tmp_path,
            package_present=True,
            package_scripts=("check", "test", "test:unit"),
        ),
    )
    assert present["native_hints"]["package_scripts"]["scripts"] == [
        "check",
        "test",
        "test:unit",
    ]
    absent = build_inventory(tmp_path, deps=_base_deps(tmp_path, package_present=False))
    assert absent["native_hints"]["package_scripts"]["present"] is False


def test_context_present_and_missing(tmp_path: Path) -> None:
    missing = build_inventory(tmp_path, deps=_base_deps(tmp_path))
    assert missing["context"]["status"] == "MISSING"
    (tmp_path / ".agents" / "context").mkdir(parents=True)
    present = build_inventory(tmp_path, deps=_base_deps(tmp_path))
    assert present["context"]["status"] == "PRESENT"
    assert present["context"]["output_dir"] == ".agents/context"


def test_gitnexus_missing_current_stale_branch_dirty(tmp_path: Path) -> None:
    missing = build_inventory(tmp_path, deps=_base_deps(tmp_path, git_run=_fake_git()))
    assert missing["gitnexus"]["index_state"] == "MISSING"

    meta = tmp_path / ".gitnexus"
    meta.mkdir()
    (meta / "meta.json").write_text(
        json.dumps({"lastCommit": "abc", "branch": "main", "indexedAt": "2026-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    current = build_inventory(
        tmp_path,
        deps=_base_deps(tmp_path, git_run=_fake_git(head="abc", branch="main", dirty=False)),
    )
    assert current["gitnexus"]["index_state"] == "CURRENT"

    stale = build_inventory(
        tmp_path,
        deps=_base_deps(tmp_path, git_run=_fake_git(head="def", branch="main", dirty=False)),
    )
    assert stale["gitnexus"]["index_state"] == "STALE_VS_HEAD"

    branch = build_inventory(
        tmp_path,
        deps=_base_deps(tmp_path, git_run=_fake_git(head="abc", branch="other", dirty=False)),
    )
    assert branch["gitnexus"]["index_state"] == "BRANCH_MISMATCH"

    dirty = build_inventory(
        tmp_path,
        deps=_base_deps(tmp_path, git_run=_fake_git(head="abc", branch="main", dirty=True)),
    )
    assert dirty["gitnexus"]["index_state"] == "POTENTIALLY_STALE"


def test_gitnexus_unknown_invalid_meta(tmp_path: Path) -> None:
    meta = tmp_path / ".gitnexus"
    meta.mkdir()
    (meta / "meta.json").write_text("{not-json", encoding="utf-8")
    inventory = build_inventory(
        tmp_path,
        deps=_base_deps(tmp_path, git_run=_fake_git(head="abc", branch="main")),
    )
    assert inventory["gitnexus"]["index_state"] == "UNKNOWN"


def test_json_and_human_share_facts(tmp_path: Path) -> None:
    _write_project_toml(
        tmp_path,
        """
[devxkit.agent.validation]
commands = ["make check"]
""",
    )
    config = AgentConfig(validation_commands=("make check",))
    (tmp_path / ".agents" / "context").mkdir(parents=True)
    inventory = build_inventory(
        tmp_path,
        deps=_base_deps(
            tmp_path,
            config=config,
            package_present=True,
            package_scripts=("test",),
            git_run=_fake_git(head="abc", dirty=True),
        ),
    )
    # Force MISSING gitnexus for predictable human text without meta.
    human = render_inventory(inventory)
    payload = json.loads(render_inventory_json(inventory))
    assert payload["validation"]["command_count"] == 1
    assert "devxkit agent inventory (read-only)" in human
    assert "MUTATES_GIT" in human
    assert "make check" in human
    assert payload["context"]["status"] == "PRESENT"
    assert "devxkit tools status" in human
    assert payload["skills"]["effective_count"] == 2


def test_cli_inventory_json(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.cli.build_inventory",
        lambda _root: {
            "schema_version": 1,
            "generator": "devxkit agent inventory",
            "root": str(tmp_path),
            "project": {"project_toml": "missing"},
            "lifecycle": [],
            "validation": {"command_count": 0, "commands": []},
            "native_hints": {},
            "tools": {"available": False},
            "gitnexus": {"index_state": "MISSING"},
            "context": {"status": "MISSING"},
            "skills": {"effective_count": 0},
            "diagnostics": [],
        },
    )
    result = runner.invoke(app, ["agent", "inventory", "--json"])
    assert result.exit_code == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data["generator"] == "devxkit agent inventory"
    assert result.stdout.endswith("\n")
    assert not result.stdout.endswith("\n\n")


def test_inventory_does_not_invoke_mutators(tmp_path: Path, monkeypatch) -> None:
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
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr(subprocess, "run", tracking_run)
    build_inventory(tmp_path, deps=_base_deps(tmp_path, git_run=tracking_run))
    assert calls
    for argv in calls:
        joined = " ".join(argv)
        assert "analyze" not in joined
        assert "validate" not in joined
        assert argv[0] == "git"
        assert argv[1] in {"rev-parse", "branch", "status"}
