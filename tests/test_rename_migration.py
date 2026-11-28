"""Existing consumer data survives the DevXKit cutover without implicit writes."""

import json
from pathlib import Path

import pytest

from devxkit.agent.config import load_agent_config
from devxkit.agent.slice_skills import _skill_id_in_context_pack, resolve_required_skills
from devxkit.compat import product_env
from devxkit.gitnexus.inventory import InventoryError, load_inventory
from devxkit.skills.config import load_skills_config
from devxkit.skills.distribution import (
    LEGACY_MANIFEST_NAME,
    MANIFEST_NAME,
    DistributionError,
    _tree_digest,
    sync_devxkit_skills,
)


def test_legacy_project_settings_are_read_without_rewriting(tmp_path: Path) -> None:
    project = tmp_path / ".project.toml"
    original = (
        '[devx.agent]\nbase_branch = "trunk"\n'
        '[devx.agent.validation]\ncommands = ["make check"]\n'
        '[devx.skills]\nenabled = ["custom-skill"]\n'
    )
    project.write_text(original)
    config = load_agent_config(tmp_path)
    assert config.base_branch == "trunk"
    assert config.validation_commands == ("make check",)
    assert load_skills_config(tmp_path).enabled == ("custom-skill",)
    assert project.read_text() == original


def test_canonical_table_is_the_only_authority_when_both_exist(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text(
        '[devx.agent]\nbase_branch = "old"\n'
        '[devx.agent.validation]\ncommands = ["unwanted-command"]\n'
        '[devxkit.agent]\nbase_branch = "new"\n'
    )
    config = load_agent_config(tmp_path)
    assert config.base_branch == "new"
    assert config.validation_commands == ()


def test_environment_aliases_prefer_canonical_even_when_empty() -> None:
    assert product_env({"DEVX_REPOS_FILE": "old"}, "DEVXKIT_REPOS_FILE") == "old"
    assert (
        product_env({"DEVX_REPOS_FILE": "old", "DEVXKIT_REPOS_FILE": ""}, "DEVXKIT_REPOS_FILE")
        == ""
    )


def test_existing_skill_requirements_resolve_to_the_new_packaged_skill(tmp_path: Path) -> None:
    (tmp_path / ".project.toml").write_text('[project]\nname = "example"\n')
    records = resolve_required_skills(tmp_path, ("devx-agent-flow",))
    assert records[0].id == "devxkit-agent-flow"
    assert _skill_id_in_context_pack("#### devxkit-agent-flow", "devx-agent-flow")
    assert _skill_id_in_context_pack("#### devx-agent-flow", "devx-agent-flow")


def test_legacy_inventory_preserves_relative_path_resolution(tmp_path: Path) -> None:
    old = tmp_path / "devx" / "repos.toml"
    old.parent.mkdir()
    original = 'schema_version = 1\n[[repos]]\nname = "sample"\npath = "../checkout"\n'
    old.write_text(original)
    env = {"XDG_CONFIG_HOME": str(tmp_path)}
    inventory = load_inventory(env=env)
    assert inventory.source == old
    assert inventory.repos[0].path == tmp_path / "checkout"
    assert old.read_text() == original
    canonical = tmp_path / "devxkit" / "repos.toml"
    canonical.parent.mkdir()
    canonical.write_text("invalid TOML [")
    with pytest.raises(InventoryError, match="cannot read"):
        load_inventory(env=env)
    # An explicit old environment variable still selects exactly that file.
    assert load_inventory(env={"DEVX_REPOS_FILE": str(old)}).source == old
    canonical.unlink()
    canonical.symlink_to(tmp_path / "missing-config")
    with pytest.raises(InventoryError, match="not found"):
        load_inventory(env=env)


def _legacy_skills(target: Path) -> Path:
    directory = target / "devx-agent-flow"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text("Synthetic previous packaged skill.\n")
    manifest = target / LEGACY_MANIFEST_NAME
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "owner": "devx",
                "skills": {directory.name: _tree_digest(directory)},
            }
        )
    )
    return directory


def test_explicit_skill_migration_retires_only_unmodified_owned_copies(tmp_path: Path) -> None:
    old = _legacy_skills(tmp_path)
    unrelated = tmp_path / "personal-note"
    unrelated.write_text("keep me")
    preview = sync_devxkit_skills(tmp_path, dry_run=True)
    assert not preview.has_conflicts
    assert old.is_dir()
    assert not (tmp_path / MANIFEST_NAME).exists()
    applied = sync_devxkit_skills(tmp_path)
    assert applied.applied
    assert not old.exists()
    assert (tmp_path / "devxkit-agent-flow" / "SKILL.md").is_file()
    assert not (tmp_path / LEGACY_MANIFEST_NAME).exists()
    assert unrelated.read_text() == "keep me"
    assert all(a.status == "unchanged" for a in sync_devxkit_skills(tmp_path).actions)


def test_modified_legacy_skill_blocks_all_changes(tmp_path: Path) -> None:
    old = _legacy_skills(tmp_path)
    (old / "SKILL.md").write_text("Personal edit.\n")
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert sync_devxkit_skills(tmp_path).has_conflicts
    after = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert before == after


def test_conflicting_manifests_and_path_traversal_are_refused(tmp_path: Path) -> None:
    _legacy_skills(tmp_path)
    canonical = tmp_path / MANIFEST_NAME
    canonical.write_text("{}")
    with pytest.raises(DistributionError, match="Both current and legacy"):
        sync_devxkit_skills(tmp_path)
    canonical.unlink()
    legacy = tmp_path / LEGACY_MANIFEST_NAME
    data = json.loads(legacy.read_text())
    data["skills"] = {"../outside": "not-a-digest"}
    legacy.write_text(json.dumps(data))
    with pytest.raises(DistributionError, match="Invalid skill ids"):
        sync_devxkit_skills(tmp_path)
