import json
from pathlib import Path

import jsonschema
import pytest
from typer.testing import CliRunner

from devxkit.context.build import build_context
from devxkit.context.checksums import sha256_digest, verify_pack_checksums
from devxkit.context.models import (
    CONTEXT_GENERATOR,
    CONTEXT_MANIFEST_FILENAME,
    CONTEXT_SCHEMA_VERSION,
)
from devxkit.context.schema import (
    context_schema_path,
    load_context_schema,
    validate_context_manifest,
)
from devxkit.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def stable_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("devxkit.context.build.detect_active_profile", lambda: None)


def _minimal_project(root: Path) -> None:
    (root / "README.md").write_text("# Demo\n", encoding="utf-8")


def _valid_manifest() -> dict:
    return {
        "schema_version": CONTEXT_SCHEMA_VERSION,
        "generator": CONTEXT_GENERATOR,
        "output_dir": ".agents/context",
        "files": [
            "agent.md",
            "commands.md",
            "context.json",
            "README.md",
        ],
        "features": ["agent_guide", "commands_static_detection", "deterministic_main_pack"],
        "checksums": {
            "README.md": "sha256:" + "0" * 64,
            "agent.md": "sha256:" + "1" * 64,
            "commands.md": "sha256:" + "2" * 64,
        },
    }


def test_context_schema_file_exists() -> None:
    assert context_schema_path().is_file()


def test_context_schema_file_is_valid_json() -> None:
    payload = json.loads(context_schema_path().read_text(encoding="utf-8"))

    assert payload["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert payload["required"] == [
        "schema_version",
        "generator",
        "output_dir",
        "files",
        "features",
        "checksums",
    ]


def test_load_context_schema_matches_file() -> None:
    assert load_context_schema() == json.loads(context_schema_path().read_text(encoding="utf-8"))


def test_generated_context_json_validates_against_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    payload = json.loads(
        (tmp_path / ".agents" / "context" / CONTEXT_MANIFEST_FILENAME).read_text(encoding="utf-8")
    )

    validate_context_manifest(payload)


def test_missing_required_field_fails_validation() -> None:
    manifest = _valid_manifest()
    del manifest["generator"]

    with pytest.raises(jsonschema.ValidationError):
        validate_context_manifest(manifest)


def test_wrong_schema_version_fails_validation() -> None:
    manifest = _valid_manifest()
    manifest["schema_version"] = 2

    with pytest.raises(jsonschema.ValidationError):
        validate_context_manifest(manifest)


def test_extra_property_fails_validation() -> None:
    manifest = _valid_manifest()
    manifest["generated_at"] = "2026-01-01T00:00:00Z"

    with pytest.raises(jsonschema.ValidationError):
        validate_context_manifest(manifest)


def test_absolute_output_dir_fails_validation() -> None:
    manifest = _valid_manifest()
    manifest["output_dir"] = "/tmp/outside"

    with pytest.raises(jsonschema.ValidationError):
        validate_context_manifest(manifest)


def test_parent_traversal_output_dir_fails_validation() -> None:
    manifest = _valid_manifest()
    manifest["output_dir"] = "../outside"

    with pytest.raises(jsonschema.ValidationError):
        validate_context_manifest(manifest)


def test_duplicate_features_fail_validation() -> None:
    manifest = _valid_manifest()
    manifest["features"] = ["agent_guide", "agent_guide"]

    with pytest.raises(jsonschema.ValidationError):
        validate_context_manifest(manifest)


def test_duplicate_files_fail_validation() -> None:
    manifest = _valid_manifest()
    manifest["files"] = ["context.json", "context.json", "README.md", "agent.md", "commands.md"]

    with pytest.raises(jsonschema.ValidationError):
        validate_context_manifest(manifest)


def test_context_json_remains_byte_identical_between_builds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    build_context(tmp_path)
    first = (tmp_path / ".agents" / "context" / CONTEXT_MANIFEST_FILENAME).read_text(
        encoding="utf-8"
    )
    build_context(tmp_path)
    second = (tmp_path / ".agents" / "context" / CONTEXT_MANIFEST_FILENAME).read_text(
        encoding="utf-8"
    )

    assert first == second
    validate_context_manifest(json.loads(first))


def test_dry_run_lists_context_json_without_writing_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["context", "build", "--dry-run"])

    assert result.exit_code == 0
    assert ".agents/context/context.json" in result.stdout
    assert not (tmp_path / ".agents").exists()


def test_readme_mentions_context_json_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    readme = (tmp_path / ".agents" / "context" / "README.md").read_text(encoding="utf-8")

    assert "context.json" in readme
    assert "schema_version" in readme


def test_context_json_includes_checksums(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    payload = json.loads(
        (tmp_path / ".agents" / "context" / CONTEXT_MANIFEST_FILENAME).read_text(encoding="utf-8")
    )

    assert "checksums" in payload
    assert payload["checksums"] == dict(sorted(payload["checksums"].items()))


def test_checksums_use_sha256_format(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    payload = json.loads(
        (tmp_path / ".agents" / "context" / CONTEXT_MANIFEST_FILENAME).read_text(encoding="utf-8")
    )

    for digest in payload["checksums"].values():
        assert digest.startswith("sha256:")
        assert len(digest) == len("sha256:") + 64


def test_checksums_cover_core_files_and_exclude_context_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    payload = json.loads(
        (tmp_path / ".agents" / "context" / CONTEXT_MANIFEST_FILENAME).read_text(encoding="utf-8")
    )

    checksums = payload["checksums"]
    for required in ("README.md", "agent.md", "commands.md"):
        assert required in checksums
    assert CONTEXT_MANIFEST_FILENAME not in checksums
    assert set(checksums).issubset(set(payload["files"]))
    assert set(checksums) == set(payload["files"]) - {CONTEXT_MANIFEST_FILENAME}


def test_readme_checksum_matches_generated_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    context_dir = tmp_path / ".agents" / "context"
    payload = json.loads((context_dir / CONTEXT_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    readme = (context_dir / "README.md").read_text(encoding="utf-8")

    assert payload["checksums"]["README.md"] == sha256_digest(readme)


def test_verify_pack_checksums_detects_tampered_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    runner.invoke(app, ["context", "build"])
    context_dir = tmp_path / ".agents" / "context"
    payload = json.loads((context_dir / CONTEXT_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    verify_pack_checksums(context_dir, payload)

    (context_dir / "README.md").write_text("# tampered\n", encoding="utf-8")
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_pack_checksums(context_dir, payload)


def test_invalid_checksum_fails_schema_validation() -> None:
    manifest = _valid_manifest()
    manifest["checksums"]["README.md"] = "sha256:deadbeef"

    with pytest.raises(jsonschema.ValidationError):
        validate_context_manifest(manifest)


def test_missing_checksums_fail_schema_validation() -> None:
    manifest = _valid_manifest()
    del manifest["checksums"]

    with pytest.raises(jsonschema.ValidationError):
        validate_context_manifest(manifest)


def test_full_pack_remains_byte_identical_between_builds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _minimal_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    build_context(tmp_path)
    first = {
        path.relative_to(tmp_path / ".agents" / "context").as_posix(): path.read_text(
            encoding="utf-8"
        )
        for path in sorted((tmp_path / ".agents" / "context").rglob("*"))
        if path.is_file()
    }
    build_context(tmp_path)
    second = {
        path.relative_to(tmp_path / ".agents" / "context").as_posix(): path.read_text(
            encoding="utf-8"
        )
        for path in sorted((tmp_path / ".agents" / "context").rglob("*"))
        if path.is_file()
    }

    assert first == second
