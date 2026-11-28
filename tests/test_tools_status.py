"""Tests for offline toolchain status (uv + optional mise)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from devxkit.main import app
from devxkit.tools.catalog import MISE_STATUS_TOOLS, UV_STATUS_TOOLS
from devxkit.tools.status import (
    ToolStatus,
    build_toolchain_status,
    extract_version_token,
    ownership_pairs,
    render_toolchain_status,
)

runner = CliRunner()


def _write_uv_project(root: Path) -> Path:
    """Write a project-root uv project."""
    (root / "pyproject.toml").write_text(
        """
[project]
name = "devxkit"
version = "0.0.0"
requires-python = ">=3.11"
dependencies = []

[dependency-groups]
dev = [
  "pytest>=8,<10",
  "ruff>=0.11,<1",
  "ty>=0.0.82,<0.1",
  "jsonschema>=4.23,<5",
]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (root / "uv.lock").write_text(
        """
version = 1
revision = 1
requires-python = ">=3.11"

[[package]]
name = "pytest"
version = "9.1.1"

[[package]]
name = "ruff"
version = "0.15.18"

[[package]]
name = "ty"
version = "0.0.82"

[[package]]
name = "jsonschema"
version = "4.26.0"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    _write_env(root)
    return root


def _write_env(root: Path) -> None:
    bin_dir = root / ".venv" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for spec in UV_STATUS_TOOLS:
        executable = bin_dir / spec.name
        executable.touch()
        executable.chmod(0o755)


def _write_mise(root: Path) -> None:
    (root / "mise.toml").write_text(
        """
[tools]
"aqua:rhysd/actionlint" = "1.7.12"
"aqua:google/osv-scanner" = "2.4.0"
""".strip()
        + "\n",
        encoding="utf-8",
    )


def _runner_ok(versions: dict[str, str]):
    def _run(*args, **kwargs):
        _ = kwargs
        cmd = [str(part) for part in (args[0] if args else [])]
        if len(cmd) >= 2 and cmd[0] == "mise" and cmd[1] == "ls" and "--json" in cmd:
            payload = {
                "aqua:rhysd/actionlint": [
                    {"version": versions.get("actionlint", "1.7.12"), "active": True}
                ],
                "aqua:google/osv-scanner": [
                    {"version": versions.get("osv-scanner", "2.4.0"), "active": True}
                ],
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
        for name, version in versions.items():
            if name in cmd or Path(cmd[0]).name == name:
                return SimpleNamespace(
                    returncode=0,
                    stdout=f"{name} {version}\n",
                    stderr="",
                )
        return SimpleNamespace(returncode=1, stdout="", stderr="unknown")

    return _run


def test_extract_version_token() -> None:
    assert extract_version_token("ruff 0.15.18\n") == "0.15.18"
    assert extract_version_token("pytest 9.1.1") == "9.1.1"


def test_uv_matching_versions_are_ok(tmp_path: Path) -> None:
    _write_uv_project(tmp_path)
    _write_mise(tmp_path)
    report = build_toolchain_status(
        tmp_path,
        runner=_runner_ok(
            {
                "ty": "0.0.82",
                "ruff": "0.15.18",
                "pytest": "9.1.1",
                "actionlint": "1.7.12",
                "osv-scanner": "2.4.0",
            }
        ),
        which=lambda name: f"/bin/{name}",
    )
    uv_rows = {row.name: row for row in report.rows if row.owner == "uv"}
    assert uv_rows["ty"].status == "OK"
    assert uv_rows["ty"].locked == "0.0.82"
    assert uv_rows["ty"].effective == "0.0.82"
    assert uv_rows["ruff"].status == "OK"
    assert uv_rows["pytest"].status == "OK"
    assert "jsonschema" not in uv_rows


def test_uv_missing_effective_is_missing(tmp_path: Path) -> None:
    _write_uv_project(tmp_path)
    _write_mise(tmp_path)

    def _run(*args, **kwargs):
        _ = kwargs
        cmd = list(args[0]) if args else []
        if len(cmd) >= 2 and cmd[0] == "mise" and cmd[1] == "ls":
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="not installed")

    report = build_toolchain_status(tmp_path, runner=_run, which=lambda name: f"/bin/{name}")
    ty = next(row for row in report.rows if row.name == "ty")
    assert ty.status == "MISSING"
    assert ty.locked == "0.0.82"
    assert "uv sync --locked" in ty.detail


def test_uv_lock_missing_is_unverifiable(tmp_path: Path) -> None:
    _write_uv_project(tmp_path)
    (tmp_path / "uv.lock").unlink()
    _write_mise(tmp_path)
    report = build_toolchain_status(
        tmp_path,
        runner=_runner_ok({}),
        which=lambda name: f"/bin/{name}",
    )
    ty = next(row for row in report.rows if row.name == "ty")
    assert ty.status == "UNVERIFIABLE"


def test_uv_lock_corrupt_is_unverifiable(tmp_path: Path) -> None:
    _write_uv_project(tmp_path)
    (tmp_path / "uv.lock").write_text("not-toml[[[", encoding="utf-8")
    _write_mise(tmp_path)
    report = build_toolchain_status(
        tmp_path,
        runner=_runner_ok({}),
        which=lambda name: f"/bin/{name}",
    )
    assert any(row.status == "UNVERIFIABLE" for row in report.rows if row.owner == "uv")


def test_uv_not_applicable_without_pyproject(tmp_path: Path) -> None:
    report = build_toolchain_status(
        tmp_path,
        runner=_runner_ok({}),
        which=lambda name: f"/bin/{name}",
    )
    uv_rows = [row for row in report.rows if row.owner == "uv"]
    assert all(row.status == "NOT_APPLICABLE" for row in uv_rows)


def test_mise_declared_and_available(tmp_path: Path) -> None:
    _write_uv_project(tmp_path)
    _write_mise(tmp_path)
    report = build_toolchain_status(
        tmp_path,
        runner=_runner_ok(
            {
                "ty": "0.0.82",
                "ruff": "0.15.18",
                "pytest": "9.1.1",
                "actionlint": "1.7.12",
                "osv-scanner": "2.4.0",
            }
        ),
        which=lambda name: f"/bin/{name}",
    )
    mise_rows = {row.name: row for row in report.rows if row.owner == "mise"}
    assert mise_rows["actionlint"].status == "OK"
    assert mise_rows["actionlint"].declared == "1.7.12"
    assert mise_rows["osv-scanner"].status == "OK"
    assert all(row.legacy for row in report.rows if row.owner == "mise")


def test_mise_missing_binary(tmp_path: Path) -> None:
    _write_uv_project(tmp_path)
    _write_mise(tmp_path)
    report = build_toolchain_status(
        tmp_path,
        runner=_runner_ok({"ty": "0.0.82", "ruff": "0.15.18", "pytest": "9.1.1"}),
        which=lambda name: None if name == "mise" else f"/bin/{name}",
    )
    actionlint = next(row for row in report.rows if row.name == "actionlint")
    assert actionlint.status == "MISSING"
    assert actionlint.owner == "mise"


def test_mise_not_applicable_without_mise_toml(tmp_path: Path) -> None:
    _write_uv_project(tmp_path)
    report = build_toolchain_status(
        tmp_path,
        runner=_runner_ok({"ty": "0.0.82", "ruff": "0.15.18", "pytest": "9.1.1"}),
        which=lambda name: f"/bin/{name}",
    )
    mise_rows = [row for row in report.rows if row.owner == "mise"]
    assert all(row.status == "NOT_APPLICABLE" for row in mise_rows)
    assert all(row.legacy for row in mise_rows)


def test_ownership_separation(tmp_path: Path) -> None:
    _write_uv_project(tmp_path)
    _write_mise(tmp_path)
    report = build_toolchain_status(
        tmp_path,
        runner=_runner_ok(
            {
                "ty": "0.0.82",
                "ruff": "0.15.18",
                "pytest": "9.1.1",
                "actionlint": "1.7.12",
                "osv-scanner": "2.4.0",
            }
        ),
        which=lambda name: f"/bin/{name}",
    )
    pairs = ownership_pairs(report.rows)
    for tool in UV_STATUS_TOOLS:
        assert pairs[tool.name] == {"uv"}
    for tool in MISE_STATUS_TOOLS:
        assert pairs[tool.name] == {"mise"}


def test_status_is_read_only(tmp_path: Path) -> None:
    _write_uv_project(tmp_path)
    _write_mise(tmp_path)
    before_lock = (tmp_path / "uv.lock").read_text(encoding="utf-8")
    before_mise = (tmp_path / "mise.toml").read_text(encoding="utf-8")
    before_py = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    build_toolchain_status(
        tmp_path,
        runner=_runner_ok(
            {
                "ty": "0.0.82",
                "ruff": "0.15.18",
                "pytest": "9.1.1",
                "actionlint": "1.7.12",
                "osv-scanner": "2.4.0",
            }
        ),
        which=lambda name: f"/bin/{name}",
    )
    assert (tmp_path / "uv.lock").read_text(encoding="utf-8") == before_lock
    assert (tmp_path / "mise.toml").read_text(encoding="utf-8") == before_mise
    assert (tmp_path / "pyproject.toml").read_text(encoding="utf-8") == before_py


def test_render_mentions_ty_not_pyright(tmp_path: Path) -> None:
    _write_uv_project(tmp_path)
    _write_mise(tmp_path)
    report = build_toolchain_status(
        tmp_path,
        runner=_runner_ok(
            {
                "ty": "0.0.82",
                "ruff": "0.15.18",
                "pytest": "9.1.1",
                "actionlint": "1.7.12",
                "osv-scanner": "2.4.0",
            }
        ),
        which=lambda name: f"/bin/{name}",
    )
    rendered = render_toolchain_status(report)
    assert "ty" in rendered
    assert "Pyright" in rendered
    assert "offline" in rendered.lower()


def test_legacy_dotfiles_nested_uv_layout(tmp_path: Path) -> None:
    """A Dotfiles-style root with tools/devxkit/pyproject.toml still works."""
    project = tmp_path / "tools" / "devxkit"
    project.mkdir(parents=True)
    (project / "pyproject.toml").write_text(
        """
[project]
name = "devxkit"
version = "0.0.0"
requires-python = ">=3.11"
dependencies = []

[dependency-groups]
dev = ["ty>=0.0.82,<0.1", "ruff>=0.11,<1", "pytest>=8,<10"]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (project / "uv.lock").write_text(
        """
version = 1
revision = 1
requires-python = ">=3.11"

[[package]]
name = "ty"
version = "0.0.82"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    _write_env(project)
    report = build_toolchain_status(
        tmp_path,
        runner=_runner_ok({"ty": "0.0.82"}),
        which=lambda name: f"/bin/{name}",
    )
    ty = next(row for row in report.rows if row.name == "ty")
    assert ty.status == "OK"


def test_cli_help_exposes_tools_status() -> None:
    result = runner.invoke(app, ["tools", "--help"])
    assert result.exit_code == 0
    assert "status" in result.stdout
    status_help = runner.invoke(app, ["tools", "status", "--help"])
    assert status_help.exit_code == 0
    assert "read-only" in status_help.stdout.lower() or "offline" in status_help.stdout.lower()


def test_tool_status_typing_includes_not_applicable() -> None:
    # Ensure the Literal was updated so type checkers see the new status.
    assert "NOT_APPLICABLE" in ToolStatus.__args__  # type: ignore[attr-defined]


def test_tools_status_never_creates_env_or_uses_global_tool(tmp_path, monkeypatch):
    monkeypatch.delenv("UV_PROJECT_ENVIRONMENT", raising=False)
    _write_uv_project(tmp_path)
    import shutil

    shutil.rmtree(tmp_path / ".venv")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("must not run uv or a PATH tool")

    report = build_toolchain_status(tmp_path, runner=forbidden, which=lambda _: "/bin/tool")
    assert all(row.status == "MISSING" for row in report.rows if row.owner == "uv")
    assert not (tmp_path / ".venv").exists()
