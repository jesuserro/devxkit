"""Focused tests for the DevXKit-owned Herdr cockpit plugin manifest and docs."""

from __future__ import annotations

import os
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "integrations" / "herdr" / "jesuserro-cockpit"
MANIFEST_PATH = PLUGIN_DIR / "herdr-plugin.toml"
LAUNCHER_PATH = PLUGIN_DIR / "bin" / "desktop-commander-tab.sh"
PLUGIN_README = PLUGIN_DIR / "README.md"
COCKPIT_DOC = REPO_ROOT / "docs" / "herdr-cockpit.md"
TOOL_OWNERSHIP = REPO_ROOT / "docs" / "ownership.md"

EXPECTED_COMMAND = ["bash", "bin/desktop-commander-tab.sh"]
EXPECTED_TITLE = "🟢 DC"
EXPECTED_DC_ARGV = ["npx", "@wonderwhy-er/desktop-commander@latest", "remote"]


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


def test_cockpit_desktop_commander_pane_contract() -> None:
    with MANIFEST_PATH.open("rb") as handle:
        payload = tomllib.load(handle)

    panes = payload.get("panes")
    assert isinstance(panes, list) and len(panes) == 2
    pane_ids = [pane["id"] for pane in panes]
    assert len(pane_ids) == len(set(pane_ids))
    assert pane_ids.count("desktop-commander") == 1
    by_id = {pane["id"]: pane for pane in panes}
    dc = by_id["desktop-commander"]
    assert dc["title"] == EXPECTED_TITLE
    assert dc["placement"] == "tab"
    assert dc["command"] == EXPECTED_COMMAND
    assert isinstance(dc["command"], list)
    assert all(isinstance(part, str) for part in dc["command"])
    assert LAUNCHER_PATH.is_file()
    assert LAUNCHER_PATH.stat().st_mode & stat.S_IXUSR

    bridge = by_id["dil-bridge"]
    assert bridge["title"] == "🌉 DIL"
    assert bridge["placement"] == "tab"
    assert bridge["command"] == ["bash", "bin/dil-bridge.sh"]
    bridge_launcher = PLUGIN_DIR / "bin" / "dil-bridge.sh"
    assert bridge_launcher.is_file()
    assert bridge_launcher.stat().st_mode & stat.S_IXUSR
    bridge_text = bridge_launcher.read_text(encoding="utf-8")
    assert "HERDR_ENV" in bridge_text
    assert "Refusing to spoof" in bridge_text or "spoof" in bridge_text
    assert "dispatch bridge" in bridge_text
    assert "/home/example/dotfiles" not in bridge_text


def test_launcher_renames_tab_then_execs_desktop_commander() -> None:
    text = LAUNCHER_PATH.read_text(encoding="utf-8")
    assert "tab rename" in text
    assert EXPECTED_TITLE in text
    assert "HERDR_TAB_ID" in text
    assert "HERDR_BIN_PATH" in text
    assert "|| true" in text
    assert "exec npx" in text
    assert "@wonderwhy-er/desktop-commander@latest" in text
    assert "remote" in text
    # No absolute Dotfiles home hard-coding
    assert "/home/example/dotfiles" not in text


def test_launcher_continues_when_rename_fails(tmp_path: Path) -> None:
    """Rename failure must not prevent the proven npx DC argv from running."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    marker = tmp_path / "npx-args.txt"
    rename_log = tmp_path / "rename.log"

    herdr = fake_bin / "herdr"
    herdr.write_text(
        f'#!/usr/bin/env bash\necho "$*" >> "{rename_log}"\nexit 1\n',
        encoding="utf-8",
    )
    herdr.chmod(0o755)

    npx = fake_bin / "npx"
    npx.write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" > "{marker}"\nexit 0\n',
        encoding="utf-8",
    )
    npx.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
    env["HERDR_TAB_ID"] = "w1:t9"
    env.pop("HERDR_BIN_PATH", None)

    completed = subprocess.run(
        ["bash", str(LAUNCHER_PATH)],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    assert completed.returncode == 0, completed.stderr
    assert rename_log.is_file()
    rename_line = rename_log.read_text(encoding="utf-8")
    assert "tab rename w1:t9" in rename_line
    assert EXPECTED_TITLE in rename_line
    assert marker.read_text(encoding="utf-8").strip() == " ".join(EXPECTED_DC_ARGV[1:])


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
        assert "herdr plugin pane open" in doc
        assert "jesuserro.cockpit" in doc
        assert "desktop-commander" in doc
        assert EXPECTED_TITLE in doc
        assert "tab rename" in doc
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
