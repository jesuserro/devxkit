"""Tests for the pure WinGet console parsing boundary."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from devxkit.dotfiles.winget import WinGetConsoleResult, parse_console_text
from devxkit.main import app

runner = CliRunner()
FIXTURES = Path(__file__).parents[1] / "tests" / "fixtures" / "winget" / "console"


@pytest.mark.parametrize(
    "case_name",
    ("english-summary", "spanish-summary", "table-fallback", "no-upgrades"),
)
def test_parse_console_text_matches_characterization_fixtures(case_name: str) -> None:
    result = parse_console_text((FIXTURES / f"{case_name}.input.txt").read_text(encoding="utf-8"))

    assert (
        result.filtered_text.splitlines()
        == (FIXTURES / f"{case_name}.filtered.txt").read_text(encoding="utf-8").splitlines()
    )
    assert (
        list(result.event_lines)
        == (FIXTURES / f"{case_name}.events.txt").read_text(encoding="utf-8").splitlines()
    )
    assert result.upgrade_count == int(
        (FIXTURES / f"{case_name}.count.txt").read_text(encoding="utf-8").strip()
    )


def test_console_result_is_an_immutable_typed_model() -> None:
    result = parse_console_text("2 upgrades available.\n")

    assert isinstance(result, WinGetConsoleResult)
    assert result.upgrade_count == 2
    with pytest.raises(AttributeError):
        result.upgrade_count = 3  # type: ignore[misc]


def test_parser_normalizes_crlf_and_removes_ansi_progress_noise() -> None:
    result = parse_console_text("\x1b[32mDone\x1b[0m\r\n50%\r\n10 MB / 20 MB\r\n")

    assert result.filtered_text == "Done"
    assert result.event_lines == ("Done",)
    assert result.upgrade_count == 0


def test_winget_console_command_emits_one_json_document() -> None:
    result = runner.invoke(
        app,
        ["dotfiles", "winget-console"],
        input="Found Cursor [Anysphere.Cursor]\n2 upgrades available.\n",
    )

    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        "filtered_text": "Found Cursor [Anysphere.Cursor]\n2 upgrades available.",
        "event_lines": [
            "Found Cursor [Anysphere.Cursor]",
            "2 upgrades available.",
        ],
        "upgrade_count": 2,
    }
