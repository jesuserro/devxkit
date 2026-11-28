from pathlib import Path

from devxkit.agent.config import AgentConfig, AgentConfigError
from devxkit.agent.doctor import (
    DoctorCheck,
    DoctorDeps,
    DoctorReport,
    build_doctor_report,
    render_doctor_report,
)
from devxkit.agent.templates import (
    DEFAULT_BUILDER_PROMPT_TEMPLATE,
    DEFAULT_OPS_PROMPT_TEMPLATE,
    DEFAULT_PR_BODY_TEMPLATE,
)


def _deps(
    *,
    git_root: Path | None,
    origin_url: str | None = "git@github.com:owner/repo.git",
    gh_auth: bool | None = True,
    local_branches: frozenset[str] = frozenset({"main"}),
    remote_branches: frozenset[str] = frozenset({"main"}),
    config: AgentConfig | None = None,
    project_toml: Path | None = None,
    runs_dir_gitignored: bool = True,
    load_config_error: AgentConfigError | None = None,
) -> DoctorDeps:
    effective_config = config or AgentConfig()

    def _load_config(_root: Path) -> AgentConfig:
        if load_config_error is not None:
            raise load_config_error
        return effective_config

    return DoctorDeps(
        resolve_git_root=lambda _start: git_root,
        get_origin_url=lambda _root: origin_url,
        gh_authenticated=lambda _root: gh_auth,
        list_local_branches=lambda _root: local_branches,
        list_remote_branches=lambda _root: remote_branches,
        load_config=_load_config,
        project_toml_path=lambda _root: project_toml,
        runs_dir_gitignored=lambda _root, _runs_dir: runs_dir_gitignored,
    )


def _check(report: DoctorReport, name: str) -> DoctorCheck:
    for check in report.checks:
        if check.name == name:
            return check
    raise AssertionError(f"missing check: {name}")


def test_not_git_repo_errors(tmp_path: Path) -> None:
    report = build_doctor_report(tmp_path, deps=_deps(git_root=None))

    assert _check(report, "Git repo").status == "ERROR"
    assert report.exit_code == 1
    assert len(report.checks) == 1


def test_git_repo_with_github_origin_ok(tmp_path: Path) -> None:
    report = build_doctor_report(
        tmp_path,
        deps=_deps(git_root=tmp_path, origin_url="git@github.com:acme/widget.git"),
    )

    assert _check(report, "Git repo").status == "OK"
    assert _check(report, "GitHub remote").status == "OK"
    assert _check(report, "GitHub remote").message == "acme/widget"


def test_no_origin_is_error(tmp_path: Path) -> None:
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path, origin_url=None))

    assert _check(report, "GitHub remote").status == "ERROR"


def test_non_github_origin_warns(tmp_path: Path) -> None:
    report = build_doctor_report(
        tmp_path,
        deps=_deps(git_root=tmp_path, origin_url="git@gitlab.com:acme/widget.git"),
    )

    assert _check(report, "GitHub remote").status == "WARN"


def test_gh_not_authenticated_warns(tmp_path: Path) -> None:
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path, gh_auth=False))

    assert _check(report, "gh auth").status == "WARN"


def test_gh_unavailable_warns(tmp_path: Path) -> None:
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path, gh_auth=None))

    assert _check(report, "gh auth").status == "WARN"


def test_base_branch_present_ok(tmp_path: Path) -> None:
    report = build_doctor_report(
        tmp_path,
        deps=_deps(
            git_root=tmp_path,
            local_branches=frozenset({"main"}),
            remote_branches=frozenset({"main"}),
        ),
    )

    assert _check(report, "Base branch").status == "OK"


def test_base_branch_present_ok_with_explicit_dev_override(tmp_path: Path) -> None:
    report = build_doctor_report(
        tmp_path,
        deps=_deps(
            git_root=tmp_path,
            local_branches=frozenset({"dev"}),
            remote_branches=frozenset({"dev"}),
            config=AgentConfig(base_branch="dev"),
        ),
    )

    assert _check(report, "Base branch").status == "OK"


def test_base_branch_missing_errors(tmp_path: Path) -> None:
    report = build_doctor_report(
        tmp_path,
        deps=_deps(
            git_root=tmp_path,
            local_branches=frozenset(),
            remote_branches=frozenset(),
            config=AgentConfig(base_branch="main"),
        ),
    )

    assert _check(report, "Base branch").status == "ERROR"
    assert report.exit_code == 1


def test_runs_dir_ignored_ok(tmp_path: Path) -> None:
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path, runs_dir_gitignored=True))

    assert _check(report, "Runs dir ignored").status == "OK"


def test_runs_dir_not_ignored_warns(tmp_path: Path) -> None:
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path, runs_dir_gitignored=False))

    assert _check(report, "Runs dir ignored").status == "WARN"
    assert report.exit_code == 0


def test_embedded_templates_ok(tmp_path: Path) -> None:
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path))

    assert _check(report, "Templates").status == "OK"
    assert DEFAULT_PR_BODY_TEMPLATE.is_file()
    assert DEFAULT_BUILDER_PROMPT_TEMPLATE.is_file()
    assert DEFAULT_OPS_PROMPT_TEMPLATE.is_file()


def test_template_override_missing_errors(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    config = AgentConfig(pr_body_template="missing/pr-body.md")
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path, config=config))

    assert _check(report, "Templates").status == "ERROR"
    assert report.exit_code == 1


def test_validation_commands_empty_warns(tmp_path: Path) -> None:
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path))

    assert _check(report, "Validation commands").status == "WARN"
    assert report.exit_code == 0


def test_validation_commands_configured_ok(tmp_path: Path) -> None:
    config = AgentConfig(validation_commands=("make test-ci",))
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path, config=config))

    assert _check(report, "Validation commands").status == "OK"


def test_agent_config_without_project_toml_warns(tmp_path: Path) -> None:
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path, project_toml=None))

    assert _check(report, "Agent config").status == "WARN"


def test_agent_config_load_error(tmp_path: Path) -> None:
    report = build_doctor_report(
        tmp_path,
        deps=_deps(
            git_root=tmp_path,
            load_config_error=AgentConfigError("invalid TOML"),
        ),
    )

    assert _check(report, "Agent config").status == "ERROR"
    assert report.exit_code == 1


def test_exit_code_zero_with_warnings_only(tmp_path: Path) -> None:
    report = build_doctor_report(
        tmp_path,
        deps=_deps(
            git_root=tmp_path,
            gh_auth=False,
            runs_dir_gitignored=False,
            project_toml=None,
        ),
    )

    assert report.exit_code == 0
    assert any(check.status == "WARN" for check in report.checks)
    assert not any(check.status == "ERROR" for check in report.checks)


def test_render_doctor_report_format() -> None:
    report = DoctorReport(
        checks=(
            DoctorCheck("Git repo", "OK", "/tmp/repo"),
            DoctorCheck("Validation commands", "WARN", "none configured"),
        )
    )

    rendered = render_doctor_report(report)
    assert rendered.startswith("devxkit agent doctor\n\n")
    assert "OK    Git repo: /tmp/repo" in rendered
    assert "WARN  Validation commands: none configured" in rendered


def test_doctor_warns_when_workspace_devxkit_is_dirty(monkeypatch, tmp_path: Path) -> None:
    from devxkit.agent.workspace_devxkit import WorkspaceDevxkitState

    monkeypatch.setattr(
        "devxkit.agent.doctor.detect_workspace_devxkit_state",
        lambda _root: WorkspaceDevxkitState(
            status="warn",
            has_local_changes=True,
            dirty_entries=("tools/devxkit/src/devxkit/agent/cli.py",),
        ),
    )
    monkeypatch.setattr(
        "devxkit.agent.doctor.collect_herdr_readiness_checks",
        lambda _root: (),
    )
    report = build_doctor_report(
        tmp_path,
        deps=_deps(git_root=tmp_path, project_toml=tmp_path / ".project.toml"),
    )

    check = _check(report, "Workspace devxkit")
    assert check.status == "WARN"
    assert "uv run --project tools/devxkit devxkit agent doctor" in check.message


def test_doctor_includes_herdr_readiness_checks(monkeypatch, tmp_path: Path) -> None:
    from devxkit.agent.herdr_readiness import ReadyCheck

    monkeypatch.setattr(
        "devxkit.agent.doctor.collect_herdr_readiness_checks",
        lambda _root: (
            ReadyCheck("Herdr", "WARN", "herdr not on PATH"),
            ReadyCheck("Herdr cockpit plugin", "WARN", "skipped"),
        ),
    )
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path))

    assert _check(report, "Herdr").status == "WARN"
    assert _check(report, "Herdr cockpit plugin").status == "WARN"
    assert report.exit_code == 0


def test_cli_exposes_agent_doctor() -> None:
    from typer.testing import CliRunner

    from devxkit.main import app

    result = CliRunner().invoke(app, ["agent", "doctor"])
    assert result.exit_code in {0, 1}
    assert "devxkit agent doctor" in result.stdout
