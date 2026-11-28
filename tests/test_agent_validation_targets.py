"""Tests for static validation-command hygiene."""

from pathlib import Path

from devxkit.agent.config import AgentConfig
from devxkit.agent.doctor import DoctorDeps, DoctorReport, build_doctor_report
from devxkit.agent.validation_targets import (
    assess_validation_command,
    assess_validation_commands,
    format_validation_commands_doctor_message,
)


def _deps(
    *,
    git_root: Path | None,
    config: AgentConfig | None = None,
) -> DoctorDeps:
    effective_config = config or AgentConfig()

    def _load_config(_root: Path) -> AgentConfig:
        return effective_config

    return DoctorDeps(
        resolve_git_root=lambda _start: git_root,
        get_origin_url=lambda _root: "git@github.com:owner/repo.git",
        gh_authenticated=lambda _root: True,
        list_local_branches=lambda _root: frozenset({"main"}),
        list_remote_branches=lambda _root: frozenset({"main"}),
        load_config=_load_config,
        project_toml_path=lambda _root: git_root / ".project.toml" if git_root else None,
        runs_dir_gitignored=lambda _root, _runs_dir: True,
    )


def _check(report: DoctorReport, name: str):
    return next(check for check in report.checks if check.name == name)


def test_existing_make_target_is_ok() -> None:
    assessment = assess_validation_command(
        "make test-ci",
        make_targets=frozenset({"test-ci"}),
    )

    assert assessment.status == "ok"


def test_unknown_make_target_warns(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("test-ci:\n\t@echo ok\n", encoding="utf-8")
    report = assess_validation_commands(tmp_path, ("make nonexistent-target",))

    assert len(report.warnings) == 1
    assert report.warnings[0].command == "make nonexistent-target"
    status, message = format_validation_commands_doctor_message(
        ("make nonexistent-target",),
        report,
    )
    assert status == "WARN"
    assert "unknown Make target" in message
    assert "make nonexistent-target" in message


def test_non_make_command_is_unverifiable(tmp_path: Path) -> None:
    assessment = assess_validation_command(
        "uv run pytest",
        make_targets=frozenset({"test-ci"}),
    )

    assert assessment.status == "unverifiable"
    report = assess_validation_commands(tmp_path, ("uv run pytest", "echo one"))
    status, message = format_validation_commands_doctor_message(
        ("uv run pytest", "echo one"),
        report,
    )
    assert status == "OK"
    assert "not statically verifiable" in message


def test_make_without_makefile_is_unverifiable(tmp_path: Path) -> None:
    report = assess_validation_commands(tmp_path, ("make test-ci",))

    assert report.warnings == ()
    assert len(report.unverifiable) == 1
    status, message = format_validation_commands_doctor_message(("make test-ci",), report)
    assert status == "OK"
    assert "not statically verifiable" in message


def test_empty_validation_commands_preserve_warn(tmp_path: Path) -> None:
    report = assess_validation_commands(tmp_path, ())
    status, message = format_validation_commands_doctor_message((), report)

    assert status == "WARN"
    assert "none configured" in message


def test_doctor_warns_on_unknown_make_target(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("test-ci:\n\t@true\n", encoding="utf-8")
    config = AgentConfig(validation_commands=("make nonexistent-target", "make test-ci"))
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path, config=config))

    check = _check(report, "Validation commands")
    assert check.status == "WARN"
    assert "make nonexistent-target" in check.message
    assert report.exit_code == 0


def test_doctor_ok_when_make_targets_exist(tmp_path: Path) -> None:
    (tmp_path / "Makefile").write_text("test-ci:\n\t@true\n", encoding="utf-8")
    config = AgentConfig(validation_commands=("make test-ci",))
    report = build_doctor_report(tmp_path, deps=_deps(git_root=tmp_path, config=config))

    check = _check(report, "Validation commands")
    assert check.status == "OK"
    assert "1 configured" in check.message


def test_assess_does_not_execute_make(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "Makefile").write_text("test-ci:\n\t@echo should-not-run\n", encoding="utf-8")
    calls: list[object] = []

    def _forbidden(*_args: object, **_kwargs: object) -> None:
        calls.append((_args, _kwargs))
        raise AssertionError("subprocess must not run")

    monkeypatch.setattr("subprocess.run", _forbidden)
    monkeypatch.setattr("os.system", _forbidden)

    report = assess_validation_commands(tmp_path, ("make test-ci",))
    assert report.verified
    assert calls == []
