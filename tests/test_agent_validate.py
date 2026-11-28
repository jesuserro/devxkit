from pathlib import Path

import pytest

from devxkit.agent.metadata import SliceMetadata, write_metadata
from devxkit.agent.validate import (
    GitMetadataWriteProbe,
    ValidationError,
    ValidationPlan,
    build_validation_plan,
    probe_git_metadata_writability,
    render_validation_report,
    run_validation_plan,
    validate_slice,
    validation_exit_code,
)


def _metadata(
    *,
    issue_number: int = 71,
    target_branch: str = "feature/71-add-validate-command",
) -> SliceMetadata:
    return SliceMetadata(
        issue_number=issue_number,
        issue_title="Add validate command",
        issue_url=f"https://example.test/issues/{issue_number}",
        base_branch="dev",
        target_branch=target_branch,
        status="prepared",
        created_by="devxkit agent slice prepare",
    )


def _prepare(
    tmp_path: Path,
    metadata: SliceMetadata,
    *,
    validation_commands: tuple[str, ...] = ("echo one", "echo two"),
) -> None:
    run_dir = tmp_path / ".agent-runs" / str(metadata.issue_number)
    run_dir.mkdir(parents=True)
    write_metadata(run_dir, metadata)
    config = (
        "[project]\nname = 'example'\n\n"
        "[devxkit.agent.validation]\n"
        f"commands = [{', '.join(repr(item) for item in validation_commands)}]\n"
    )
    (tmp_path / ".project.toml").write_text(config, encoding="utf-8")


def test_git_metadata_probe_checks_git_dir_and_common_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    git_dir = tmp_path / ".git" / "worktrees" / "slice"
    common_dir = tmp_path / ".git"
    git_dir.mkdir(parents=True)
    checked: list[Path] = []
    outputs = iter((str(git_dir), str(common_dir)))
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": next(outputs) + "\n"})(),
    )
    monkeypatch.setattr(
        "devxkit.agent.validate._probe_writable_directory",
        lambda path: checked.append(path),
    )

    result = probe_git_metadata_writability(tmp_path)

    assert result == GitMetadataWriteProbe(
        writable=True,
        paths=(git_dir.resolve(), common_dir.resolve()),
        detail="Git metadata is writable",
    )
    assert checked == [git_dir.resolve(), common_dir.resolve()]


def test_git_metadata_probe_reports_read_only_without_mode_bit_guessing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": str(git_dir) + "\n"})(),
    )
    monkeypatch.setattr(
        "devxkit.agent.validate._probe_writable_directory",
        lambda _path: (_ for _ in ()).throw(PermissionError("sandbox denied write")),
    )

    result = probe_git_metadata_writability(tmp_path)

    assert result.writable is False
    assert result.paths == (git_dir.resolve(),)
    assert "sandbox denied write" in result.detail


def test_build_validation_plan_requires_metadata(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: tmp_path)
    (tmp_path / ".project.toml").write_text(
        '[devxkit.agent.validation]\ncommands = ["echo ok"]\n',
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="slice start 71 first"):
        build_validation_plan(tmp_path, 71)


def test_build_validation_plan_requires_validation_commands(monkeypatch, tmp_path: Path) -> None:
    _prepare(tmp_path, _metadata(), validation_commands=())
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.validate.github.current_branch",
        lambda _cwd: "feature/71-add-validate-command",
    )
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": ""})(),
    )

    with pytest.raises(ValidationError, match="no validation commands configured"):
        build_validation_plan(tmp_path, 71)


def test_build_validation_plan_wrong_branch_errors(monkeypatch, tmp_path: Path) -> None:
    _prepare(tmp_path, _metadata())
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr("devxkit.agent.validate.github.current_branch", lambda _cwd: "dev")
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": ""})(),
    )

    with pytest.raises(ValidationError, match="expected 'feature/71-add-validate-command'"):
        build_validation_plan(tmp_path, 71)


def test_build_validation_plan_warns_on_dirty_tree(monkeypatch, tmp_path: Path) -> None:
    _prepare(tmp_path, _metadata())
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.validate.github.current_branch",
        lambda _cwd: "feature/71-add-validate-command",
    )
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": " M file\n"})(),
    )

    plan = build_validation_plan(tmp_path, 71)

    assert plan.warnings == ("working tree is not clean",)


def test_run_validation_plan_executes_in_order_and_stops_on_failure() -> None:
    calls: list[str] = []

    def fake_runner(_root: Path, command: str) -> tuple[int, float]:
        calls.append(command)
        if command == "fail":
            return 2, 0.1
        return 0, 0.2

    plan = ValidationPlan(
        issue_number=71,
        root=Path("/tmp/repo"),
        target_branch="feature/71-add-validate-command",
        current_branch="feature/71-add-validate-command",
        commands=("ok", "fail", "never"),
    )

    report = run_validation_plan(plan, runner=fake_runner)

    assert calls == ["ok", "fail"]
    assert report.failed_command == "fail"
    assert validation_exit_code(report) == 2


def test_run_validation_plan_passes_all_commands() -> None:
    plan = ValidationPlan(
        issue_number=71,
        root=Path("/tmp/repo"),
        target_branch="feature/71-add-validate-command",
        current_branch="feature/71-add-validate-command",
        commands=("one", "two"),
    )

    report = run_validation_plan(
        plan,
        runner=lambda _root, _command: (0, 0.5),
    )

    assert report.passed
    assert validation_exit_code(report) == 0
    assert len(report.commands) == 2


def test_render_validation_report_summary() -> None:
    from devxkit.agent.validate import ValidationCommandResult, ValidationReport

    report = ValidationReport(
        issue_number=71,
        target_branch="feature/71-add-validate-command",
        commands=(
            ValidationCommandResult("make devxkit-check", 0, 1.2),
            ValidationCommandResult("make test-ci", 2, 3.4),
        ),
        warnings=("working tree is not clean",),
        failed_command="make test-ci",
    )

    rendered = render_validation_report(report)

    assert rendered.startswith("devxkit agent validate 71\n")
    assert "WARN  working tree is not clean" in rendered
    assert "PASS  make devxkit-check" in rendered
    assert "FAIL  make test-ci (exit 2" in rendered
    assert "Validation failed: make test-ci" in rendered


def test_render_validation_report_includes_required_skills_pass() -> None:
    from devxkit.agent.slice_skills import RequiredSkillsValidation
    from devxkit.agent.validate import ValidationCommandResult, ValidationReport

    report = ValidationReport(
        issue_number=71,
        target_branch="feature/71-add-validate-command",
        commands=(ValidationCommandResult("echo ok", 0, 0.1),),
        required_skills_check=RequiredSkillsValidation(
            status="pass",
            skills=("devxkit-agent-flow",),
        ),
    )

    rendered = render_validation_report(report)

    assert "PASS  required skills: 1 resolve and are present in context-pack" in rendered
    assert "Validation passed (1 commands, required skills)" in rendered


def test_render_validation_report_includes_required_skills_fail() -> None:
    from devxkit.agent.slice_skills import RequiredSkillsValidation
    from devxkit.agent.validate import ValidationReport

    report = ValidationReport(
        issue_number=71,
        target_branch="feature/71-add-validate-command",
        commands=(),
        required_skills_check=RequiredSkillsValidation(
            status="fail",
            skills=("missing-skill",),
            issues=("unknown skill 'missing-skill'", "Run: devxkit skills list"),
        ),
    )

    rendered = render_validation_report(report)

    assert "FAIL  required skills: unknown skill 'missing-skill'" in rendered
    assert "Run: devxkit skills list" in rendered
    assert "Validation failed: required skills" in rendered
    assert validation_exit_code(report) == 1


def test_validate_slice_skips_required_skills_when_none_declared(
    monkeypatch, tmp_path: Path
) -> None:
    _prepare(tmp_path, _metadata(), validation_commands=("echo one",))
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.validate.github.current_branch",
        lambda _cwd: "feature/71-add-validate-command",
    )
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": ""})(),
    )

    report = validate_slice(tmp_path, 71, runner=lambda _root, _command: (0, 0.1))

    assert report.required_skills_check is not None
    assert report.required_skills_check.status == "skip"
    assert report.passed


def test_validate_slice_fails_on_unknown_required_skill(monkeypatch, tmp_path: Path) -> None:
    metadata = _metadata()
    metadata = SliceMetadata(
        issue_number=metadata.issue_number,
        issue_title=metadata.issue_title,
        issue_url=metadata.issue_url,
        base_branch=metadata.base_branch,
        target_branch=metadata.target_branch,
        status=metadata.status,
        created_by=metadata.created_by,
        required_skills=("missing-skill",),
    )
    _prepare(tmp_path, metadata, validation_commands=("echo one",))
    run_dir = tmp_path / ".agent-runs" / "71"
    (run_dir / "karpathy").mkdir(parents=True)
    (run_dir / "karpathy" / "context-pack.md").write_text(
        "## Required skills\n\n| missing-skill | global | path |\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.validate.github.current_branch",
        lambda _cwd: "feature/71-add-validate-command",
    )
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": ""})(),
    )

    report = validate_slice(tmp_path, 71, runner=lambda _root, _command: (0, 0.1))

    assert report.required_skills_check is not None
    assert report.required_skills_check.status == "fail"
    assert report.commands == ()
    assert "unknown skill" in report.required_skills_check.issues[0]
    assert validation_exit_code(report) == 1


def test_validate_slice_passes_required_skills_with_context_pack(
    monkeypatch, tmp_path: Path
) -> None:
    from tests.test_agent_slice_skills import _skills_fixture

    project = _skills_fixture(tmp_path, monkeypatch)
    metadata = SliceMetadata(
        issue_number=71,
        issue_title="Validate skills",
        issue_url="https://example.test/71",
        base_branch="dev",
        target_branch="feature/71-add-validate-command",
        status="prepared",
        created_by="devxkit agent slice prepare",
        required_skills=("devxkit-agent-flow",),
    )
    run_dir = project / ".agent-runs" / "71"
    run_dir.mkdir(parents=True)
    write_metadata(run_dir, metadata)
    (project / ".project.toml").write_text(
        '[devxkit.agent.validation]\ncommands = ["echo ok"]\n',
        encoding="utf-8",
    )
    from devxkit.agent.slice_skills import render_required_skills_section, resolve_required_skills

    records = resolve_required_skills(project, metadata.required_skills)
    (run_dir / "karpathy").mkdir(parents=True)
    section = render_required_skills_section(
        records,
        project_root=project,
        dotfiles_root=tmp_path / "dotfiles",
    )
    (run_dir / "karpathy" / "context-pack.md").write_text(
        f"# CONTEXT PACK\n\n{section}",
        encoding="utf-8",
    )
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: project)
    monkeypatch.setattr(
        "devxkit.agent.validate.github.current_branch",
        lambda _cwd: "feature/71-add-validate-command",
    )
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": ""})(),
    )

    report = validate_slice(project, 71, runner=lambda _root, _command: (0, 0.1))

    assert report.required_skills_check is not None
    assert report.required_skills_check.status == "pass"
    assert report.passed


def test_validate_slice_passes_with_local_skill(monkeypatch, tmp_path: Path) -> None:
    from devxkit.agent.slice_skills import render_required_skills_section, resolve_required_skills
    from tests.test_agent_slice_skills import _skills_fixture, _write_skill

    project = _skills_fixture(tmp_path, monkeypatch)
    _write_skill(
        project / ".agents" / "skills" / "local-agent-flow",
        skill_id="local-agent-flow",
        description="Local skill for validate integration.",
    )
    metadata = SliceMetadata(
        issue_number=72,
        issue_title="Validate local skill",
        issue_url="https://example.test/72",
        base_branch="dev",
        target_branch="feature/72-local-skills",
        status="prepared",
        created_by="devxkit agent slice prepare",
        required_skills=("local-agent-flow",),
    )
    run_dir = project / ".agent-runs" / "72"
    run_dir.mkdir(parents=True)
    write_metadata(run_dir, metadata)
    (project / ".project.toml").write_text(
        '[devxkit.agent.validation]\ncommands = ["echo ok"]\n',
        encoding="utf-8",
    )
    records = resolve_required_skills(project, metadata.required_skills)
    (run_dir / "karpathy").mkdir(parents=True)
    section = render_required_skills_section(
        records,
        project_root=project,
        dotfiles_root=tmp_path / "dotfiles",
    )
    (run_dir / "karpathy" / "context-pack.md").write_text(
        f"# CONTEXT PACK\n\n{section}",
        encoding="utf-8",
    )
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: project)
    monkeypatch.setattr(
        "devxkit.agent.validate.github.current_branch",
        lambda _cwd: "feature/72-local-skills",
    )
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": ""})(),
    )

    report = validate_slice(project, 72, runner=lambda _root, _command: (0, 0.1))

    assert report.required_skills_check is not None
    assert report.required_skills_check.status == "pass"
    assert report.passed


def test_validate_slice_fails_when_local_skill_removed(monkeypatch, tmp_path: Path) -> None:
    from devxkit.agent.slice_skills import render_required_skills_section, resolve_required_skills
    from tests.test_agent_slice_skills import _skills_fixture, _write_skill

    project = _skills_fixture(tmp_path, monkeypatch)
    local_dir = project / ".agents" / "skills" / "local-agent-flow"
    _write_skill(local_dir, skill_id="local-agent-flow")
    metadata = SliceMetadata(
        issue_number=73,
        issue_title="Removed local skill",
        issue_url="https://example.test/73",
        base_branch="dev",
        target_branch="feature/73-local-skills",
        status="prepared",
        created_by="devxkit agent slice prepare",
        required_skills=("local-agent-flow",),
    )
    run_dir = project / ".agent-runs" / "73"
    run_dir.mkdir(parents=True)
    write_metadata(run_dir, metadata)
    (project / ".project.toml").write_text(
        '[devxkit.agent.validation]\ncommands = ["echo ok"]\n',
        encoding="utf-8",
    )
    records = resolve_required_skills(project, metadata.required_skills)
    (run_dir / "karpathy").mkdir(parents=True)
    section = render_required_skills_section(
        records,
        project_root=project,
        dotfiles_root=tmp_path / "dotfiles",
    )
    (run_dir / "karpathy" / "context-pack.md").write_text(
        f"# CONTEXT PACK\n\n{section}",
        encoding="utf-8",
    )
    import shutil

    shutil.rmtree(local_dir)
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: project)
    monkeypatch.setattr(
        "devxkit.agent.validate.github.current_branch",
        lambda _cwd: "feature/73-local-skills",
    )
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": ""})(),
    )

    report = validate_slice(project, 73, runner=lambda _root, _command: (0, 0.1))

    assert report.required_skills_check is not None
    assert report.required_skills_check.status == "fail"
    assert report.commands == ()
    assert "unknown skill" in report.required_skills_check.issues[0]
    assert validation_exit_code(report) == 1


def test_validate_slice_from_repo_root(monkeypatch, tmp_path: Path) -> None:
    _prepare(tmp_path, _metadata(), validation_commands=("echo one",))
    monkeypatch.setattr("devxkit.agent.validate.github.git_root", lambda _cwd: tmp_path)
    monkeypatch.setattr(
        "devxkit.agent.validate.github.current_branch",
        lambda _cwd: "feature/71-add-validate-command",
    )
    monkeypatch.setattr(
        "devxkit.agent.validate.github._run",
        lambda *_args, **_kwargs: type("R", (), {"stdout": ""})(),
    )
    seen: list[Path] = []

    def fake_runner(root: Path, _command: str) -> tuple[int, float]:
        seen.append(root)
        return 0, 0.1

    report = validate_slice(
        tmp_path,
        71,
        runner=fake_runner,
    )

    assert seen == [tmp_path]
    assert report.passed
    assert report.required_skills_check is not None
    assert report.required_skills_check.status == "skip"


def test_cli_exposes_agent_validate() -> None:
    from typer.testing import CliRunner

    from devxkit.main import app

    result = CliRunner().invoke(app, ["agent", "validate", "--help"])
    assert result.exit_code == 0
    assert "Run configured validation commands" in result.stdout
