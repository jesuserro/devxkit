"""Serena language-server coverage assessment."""

from pathlib import Path

from devxkit.serena_readiness import assess_serena_readiness


def _write_serena(root: Path, servers: list[str], *, local: bool = False) -> None:
    serena = root / ".serena"
    serena.mkdir(exist_ok=True)
    target = serena / ("project.local.yml" if local else "project.yml")
    rendered = "language_servers:\n" + "".join(f"- {server}\n" for server in servers)
    target.write_text(rendered, encoding="utf-8")


def test_typescript_only_is_covered_without_python_warning(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"name":"web"}\n', encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.ts").write_text("export const ok = true;\n", encoding="utf-8")
    _write_serena(tmp_path, ["typescript"])

    result = assess_serena_readiness(tmp_path)

    assert result.status == "OK"
    assert result.detected_languages == ("typescript",)
    assert result.missing_languages == ()
    assert "python" not in result.detail.lower()


def test_python_only_missing_coverage_warns(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='api'\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("print('ok')\n", encoding="utf-8")
    _write_serena(tmp_path, ["typescript"])

    result = assess_serena_readiness(tmp_path)

    assert result.status == "WARN"
    assert result.detected_languages == ("python",)
    assert result.missing_languages == ("python",)
    assert "Python semantic coverage missing" in result.detail
    assert ".serena/project.yml" in result.recommendation


def test_mixed_project_is_covered_by_python_and_typescript(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='mixed'\n", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"name":"mixed"}\n', encoding="utf-8")
    _write_serena(tmp_path, ["python", "typescript"])

    result = assess_serena_readiness(tmp_path)

    assert result.status == "OK"
    assert result.detected_languages == ("python", "typescript")
    assert result.configured_servers == ("python", "typescript")


def test_mixed_project_missing_python_warns(tmp_path: Path) -> None:
    (tmp_path / "service.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "client.ts").write_text("export const value = 1;\n", encoding="utf-8")
    _write_serena(tmp_path, ["typescript"])

    result = assess_serena_readiness(tmp_path)

    assert result.status == "WARN"
    assert result.detected_languages == ("python", "typescript")
    assert result.missing_languages == ("python",)


def test_local_serena_override_is_effective(tmp_path: Path) -> None:
    (tmp_path / "service.py").write_text("VALUE = 1\n", encoding="utf-8")
    _write_serena(tmp_path, ["typescript"])
    _write_serena(tmp_path, ["python_ty"], local=True)

    result = assess_serena_readiness(tmp_path)

    assert result.status == "OK"
    assert result.configured_servers == ("python_ty",)


def test_missing_serena_config_warns_only_for_detected_language(tmp_path: Path) -> None:
    (tmp_path / "service.py").write_text("VALUE = 1\n", encoding="utf-8")

    result = assess_serena_readiness(tmp_path)

    assert result.status == "WARN"
    assert result.config_status == "missing"
    assert ".serena/project.yml" in result.detail


def test_project_contract_language_hint_is_detected(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        "[project]\nname='api'\ntype='python'\n",
        encoding="utf-8",
    )
    _write_serena(tmp_path, ["python"])

    result = assess_serena_readiness(tmp_path)

    assert result.status == "OK"
    assert result.detected_languages == ("python",)


def test_invalid_serena_config_is_diagnostic(tmp_path: Path) -> None:
    (tmp_path / "service.py").write_text("VALUE = 1\n", encoding="utf-8")
    serena = tmp_path / ".serena"
    serena.mkdir()
    (serena / "project.yml").write_text("language_servers: [python\n", encoding="utf-8")

    result = assess_serena_readiness(tmp_path)

    assert result.status == "WARN"
    assert result.config_status == "invalid"
    assert "invalid YAML" in result.detail


def test_derived_tool_sources_do_not_create_false_language_detection(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='api'\n", encoding="utf-8")
    (tmp_path / ".gitnexus").mkdir()
    (tmp_path / ".gitnexus" / "run.cjs").write_text("module.exports = {};\n", encoding="utf-8")
    _write_serena(tmp_path, ["python"])

    result = assess_serena_readiness(tmp_path)

    assert result.status == "OK"
    assert result.detected_languages == ("python",)
