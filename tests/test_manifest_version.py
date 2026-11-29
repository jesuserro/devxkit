"""Shared bounded manifest-version discovery."""

from pathlib import Path

import pytest

from devxkit.manifest_version import MAX_MANIFEST_BYTES, discover_manifest_version


@pytest.mark.parametrize(
    ("filename", "content", "version", "package"),
    [
        (
            "pyproject.toml",
            '[project]\nname = "python-app"\nversion = "1.2.3"\n',
            "1.2.3",
            "python-app",
        ),
        ("package.json", '{"name":"node-app","version":"2.3.4"}\n', "2.3.4", "node-app"),
        ("VERSION", "v3.4.5\n", "3.4.5", None),
    ],
)
def test_discovers_supported_manifests(
    tmp_path: Path, filename: str, content: str, version: str, package: str | None
) -> None:
    (tmp_path / filename).write_text(content, encoding="utf-8")

    result = discover_manifest_version(tmp_path)

    assert (result.status, result.version, result.file, result.package) == (
        "found",
        version,
        filename,
        package,
    )


def test_malformed_higher_precedence_manifest_falls_through(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("not = [valid", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"version":"4.5.6"}', encoding="utf-8")
    (tmp_path / "VERSION").write_text("7.8.9\n", encoding="utf-8")

    result = discover_manifest_version(tmp_path)

    assert (result.status, result.version, result.file) == ("found", "4.5.6", "package.json")


def test_malformed_or_oversized_manifest_is_unknown(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text("{" + "x" * MAX_MANIFEST_BYTES, encoding="utf-8")

    result = discover_manifest_version(tmp_path)

    assert result.status == "unknown"
    assert result.version is None
    assert result.detail == f"package.json exceeds the {MAX_MANIFEST_BYTES}-byte read limit"


def test_no_manifest_is_absent_not_an_error(tmp_path: Path) -> None:
    result = discover_manifest_version(tmp_path)

    assert result.status == "absent"
    assert result.version is None
    assert result.detail == "no declared version (pyproject.toml, package.json, VERSION)"
