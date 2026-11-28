"""Tests for read-only npm environment hygiene diagnostics."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from typer.testing import CliRunner

from devxkit.env_hygiene import (
    apply_npm_env_hygiene_to_project_report,
    assess_npm_env_hygiene,
    iter_npm_config_env_names,
    npm_config_key_from_env_name,
)
from devxkit.main import app
from devxkit.project import DoctorReport

runner = CliRunner()


def _fake_run_factory(stderr: str, *, returncode: int = 0):
    def _run(*args, **kwargs):
        _ = args, kwargs
        return SimpleNamespace(returncode=returncode, stdout="/tmp/prefix\n", stderr=stderr)

    return _run


def test_npm_config_key_mapping_case_and_underscores() -> None:
    assert npm_config_key_from_env_name("npm_config_devdir") == "devdir"
    assert npm_config_key_from_env_name("NPM_CONFIG_DEVDIR") == "devdir"
    assert npm_config_key_from_env_name("npm_config_foo_bar") == "foo-bar"
    assert npm_config_key_from_env_name("NPM_CONFIG_CACHE") == "cache"


def test_iter_npm_config_env_names_filters_namespace() -> None:
    names = iter_npm_config_env_names(
        {
            "PATH": "/usr/bin",
            "npm_config_devdir": "/secret/path",
            "NPM_CONFIG_PREFIX": "/home/user/.npm-global",
            "OTHER": "1",
        }
    )
    assert names == ("npm_config_devdir", "NPM_CONFIG_PREFIX")


def test_clean_environment_no_warning() -> None:
    report = assess_npm_env_hygiene({"PATH": "/usr/bin"}, runner=_fake_run_factory(""))
    assert report.status == "ok"
    assert report.env_names == ()
    assert "devdir" not in report.detail


def test_known_npm_config_no_false_warning() -> None:
    environ = {
        "PATH": "/usr/bin",
        "NPM_CONFIG_PREFIX": "/home/user/.npm-global",
        "npm_config_cache": "/tmp/npm-cache",
    }
    report = assess_npm_env_hygiene(environ, npm_path="/usr/bin/npm", runner=_fake_run_factory(""))
    assert report.status == "ok"
    assert "unsupported" not in report.detail


def test_unknown_devdir_warns_without_exposing_value() -> None:
    secret = "/tmp/cursor-sandbox-cache/must-not-leak/node-gyp"
    environ = {
        "PATH": "/usr/bin",
        "npm_config_devdir": secret,
        "NPM_CONFIG_PREFIX": "/home/user/.npm-global",
    }
    stderr = (
        'npm warn Unknown env config "devdir". This will stop working '
        "in the next major version of npm.\n"
    )
    report = assess_npm_env_hygiene(
        environ,
        npm_path="/usr/bin/npm",
        runner=_fake_run_factory(stderr),
    )
    assert report.status == "warn"
    assert "npm_config_devdir" in report.detail
    assert "process environment" in report.detail
    assert "values not shown" in report.detail
    assert secret not in report.detail
    assert "must-not-leak" not in report.detail


def test_uppercase_unknown_config_warns() -> None:
    environ = {"PATH": "/usr/bin", "NPM_CONFIG_DEVDIR": "/tmp/hidden"}
    stderr = 'npm warn Unknown env config "devdir".\n'
    report = assess_npm_env_hygiene(
        environ,
        npm_path="/usr/bin/npm",
        runner=_fake_run_factory(stderr),
    )
    assert report.status == "warn"
    assert "NPM_CONFIG_DEVDIR" in report.detail
    assert "/tmp/hidden" not in report.detail


def test_npm_missing_skips_gracefully() -> None:
    report = assess_npm_env_hygiene({"npm_config_devdir": "/tmp/x", "PATH": ""})
    assert report.status == "skipped"
    assert "npm not available" in report.detail


def test_assess_does_not_mutate_environ() -> None:
    environ = {
        "PATH": "/usr/bin",
        "npm_config_devdir": "/tmp/before",
    }
    snapshot = dict(environ)
    assess_npm_env_hygiene(
        environ,
        npm_path="/usr/bin/npm",
        runner=_fake_run_factory('npm warn Unknown env config "devdir".\n'),
    )
    assert environ == snapshot


def test_apply_to_project_report_warn_path() -> None:
    report = DoctorReport()
    fake = assess_npm_env_hygiene(
        {"PATH": "/usr/bin", "npm_config_devdir": "/secret"},
        npm_path="/usr/bin/npm",
        runner=_fake_run_factory('npm warn Unknown env config "devdir".\n'),
    )
    with patch("devxkit.env_hygiene.assess_npm_env_hygiene", return_value=fake):
        apply_npm_env_hygiene_to_project_report(report, {"npm_config_devdir": "/secret"})
    assert any("unsupported" in line for line in report.warnings)
    assert all("/secret" not in line for line in report.warnings)


def test_project_doctor_surfaces_unknown_npm_config(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("npm_config_devdir", "/tmp/doctor-must-not-print-this-path")
    fake = assess_npm_env_hygiene(
        {"PATH": "/usr/bin", "npm_config_devdir": "/tmp/doctor-must-not-print-this-path"},
        npm_path="/usr/bin/npm",
        runner=_fake_run_factory('npm warn Unknown env config "devdir".\n'),
    )
    with patch("devxkit.env_hygiene.assess_npm_env_hygiene", return_value=fake):
        result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "WARN: inherited npm environment configuration may be unsupported" in result.stdout
    assert "npm_config_devdir" in result.stdout
    assert "doctor-must-not-print-this-path" not in result.stdout
    assert "Result: PASS" in result.stdout


def test_project_doctor_clean_when_no_npm_config(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.casefold().startswith("npm_config_"):
            monkeypatch.delenv(key, raising=False)

    fake = assess_npm_env_hygiene({"PATH": "/usr/bin"})
    with patch("devxkit.env_hygiene.assess_npm_env_hygiene", return_value=fake):
        result = runner.invoke(app, ["project", "doctor"])

    assert result.exit_code == 0
    assert "OK: npm env hygiene: no npm_config_* variables detected" in result.stdout
    assert "unsupported" not in result.stdout
