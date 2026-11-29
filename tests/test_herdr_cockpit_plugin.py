"""Focused tests for the DevXKit-owned Herdr cockpit plugin manifest and docs."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "integrations" / "herdr" / "jesuserro-cockpit"
MANIFEST_PATH = PLUGIN_DIR / "herdr-plugin.toml"
RETIRED_DOC = REPO_ROOT / "docs" / "herdr-plugin-retirement.md"
PLUGIN_README = PLUGIN_DIR / "README.md"
COCKPIT_DOC = REPO_ROOT / "docs" / "herdr-cockpit.md"
TOOL_OWNERSHIP = REPO_ROOT / "docs" / "ownership.md"


def test_cockpit_manifest_exists_and_parses() -> None:
    assert MANIFEST_PATH.is_file()
    with MANIFEST_PATH.open("rb") as handle:
        payload = tomllib.load(handle)

    assert payload["id"] == "jesuserro.cockpit"
    assert payload["name"]
    assert payload["version"]
    assert payload["min_herdr_version"]
    assert payload.get("platforms") == ["linux"]


def test_cockpit_does_not_register_retired_dil_startup_hooks() -> None:
    with MANIFEST_PATH.open("rb") as handle:
        payload = tomllib.load(handle)

    assert "startup" not in payload
    assert "events" not in payload
    assert "dil-bridge-autostart" not in MANIFEST_PATH.read_text(encoding="utf-8")


@pytest.mark.parametrize("workspace_present", [False, True])
def test_installed_cockpit_never_autostarts_legacy_bridge_for_devxkit_workspace_state(
    tmp_path: Path, workspace_present: bool
) -> None:
    """An installed plugin must not inspect or mutate arbitrary Herdr workspaces."""
    installed_manifest = (
        tmp_path
        / "site-packages"
        / "devxkit"
        / "assets"
        / "herdr"
        / "jesuserro-cockpit"
        / "herdr-plugin.toml"
    )
    installed_manifest.parent.mkdir(parents=True)
    installed_manifest.write_text(MANIFEST_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    workspace = tmp_path / "devxkit-workspace"
    if workspace_present:
        workspace.mkdir()

    with installed_manifest.open("rb") as handle:
        payload = tomllib.load(handle)

    assert workspace.exists() is workspace_present
    assert payload.get("startup", []) == []
    assert payload.get("events", []) == []


def test_cockpit_manifest_is_inert_registration() -> None:
    """No pane/action/startup/event entry may exist: linking must never run code."""
    with MANIFEST_PATH.open("rb") as handle:
        payload = tomllib.load(handle)

    for key in ("panes", "actions", "startup", "events", "build"):
        assert key not in payload, key
    assert payload["version"] == "0.4.0"


def test_plugin_ships_no_executable_launchers() -> None:
    assert sorted(p.name for p in PLUGIN_DIR.iterdir()) == ["README.md", "herdr-plugin.toml"]


def test_manifest_code_has_no_obsolete_runtime_references() -> None:
    manifest = MANIFEST_PATH.read_text(encoding="utf-8")
    code = "\n".join(
        line for line in manifest.splitlines() if not line.lstrip().startswith("#")
    ).lower()
    for token in ("npx", "@latest", "bridge", "command", "desktop-commander"):
        assert token not in code


def test_retirement_doc_has_migration_and_reversal() -> None:
    text = RETIRED_DOC.read_text(encoding="utf-8")
    for needle in (
        "devxkit herdr cockpit link",
        "herdr plugin unlink jesuserro.cockpit",
        "Git history",
        "HERDR_HOME",
        "bridge.py",
    ):
        assert needle in text
    assert "/home/" not in text


def test_cockpit_manifest_has_no_fake_tab_color_fields() -> None:
    text = MANIFEST_PATH.read_text(encoding="utf-8")
    lowered = text.lower()
    for forbidden in ("tab_color", "tab-color", "color =", "pane_color", "bg_color"):
        assert forbidden not in lowered


def test_plugin_and_docs_state_ownership_boundary() -> None:
    plugin_readme = PLUGIN_README.read_text(encoding="utf-8")
    cockpit_doc = COCKPIT_DOC.read_text(encoding="utf-8")
    ownership = TOOL_OWNERSHIP.read_text(encoding="utf-8")

    for doc in (plugin_readme, cockpit_doc, ownership):
        assert "Herdr-owned" in doc or "Herdr owns" in doc or "remain Herdr-owned" in doc
        assert (
            "herdr-agent-state" in doc
            or "Do **not** copy Herdr-generated" in doc
            or ("Do not copy Herdr-generated" in doc)
        )

    for doc in (plugin_readme, cockpit_doc):
        assert "herdr plugin link" in doc
        assert "herdr plugin list" in doc
        assert "jesuserro.cockpit" in doc
        assert "move_tab_previous" in doc
        assert "herdr tab move" in doc
        lowered = doc.lower()
        assert "per-tab" in lowered or "tab color" in lowered
        assert "no" in lowered and "tab move" in lowered
        # Must warn against hacks, not prescribe them.
        assert "do not" in lowered or "don't" in lowered or "unsupported" in lowered


def test_docs_do_not_require_live_herdr_server_for_ci_contract() -> None:
    cockpit_doc = COCKPIT_DOC.read_text(encoding="utf-8")
    assert "read-only" in cockpit_doc.lower()
    assert "WARN" in cockpit_doc or "warn" in cockpit_doc.lower()
