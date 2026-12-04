"""Synthetic OSC 7501 codec contracts — no provider model calls, no TTY writes."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from devxkit.herdr import osc7501
from devxkit.main import app


@pytest.mark.parametrize("state", list(osc7501.OSC_STATES))
def test_encode_decode_roundtrip(state: str) -> None:
    sequence = osc7501.encode_osc7501(app="cursor-agent", state=state)
    assert sequence.startswith("\x1b]7501;")
    assert sequence.endswith("\x1b\\")
    assert osc7501.decode_osc7501(sequence) == {"app": "cursor-agent", "state": state}


def test_decode_accepts_bel_terminator() -> None:
    raw = "\x1b]7501;state=idle:app=claude\x07"
    assert osc7501.decode_osc7501(raw) == {"app": "claude", "state": "idle"}


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "not-osc",
        "\x1b]7501;state=idle\x1b\\",
        "\x1b]7501;state=busy:app=claude\x1b\\",
        "\x1b]7501;state=idle:app=\x1b\\",
    ],
)
def test_decode_rejects_malformed(bad: str) -> None:
    with pytest.raises(osc7501.Osc7501Error):
        osc7501.decode_osc7501(bad)


def test_encode_rejects_invented_state() -> None:
    with pytest.raises(osc7501.Osc7501Error, match="unsupported OSC 7501 state"):
        osc7501.encode_osc7501(app="codex", state="running")


def test_contract_declares_no_side_effects() -> None:
    contract = osc7501.osc7501_contract()
    assert contract["side_effects"] == "none"
    assert contract["core_report"]["hc_report"] == "absent"
    assert any("invent working" in item for item in contract["does_not"])


def test_cli_encode_json_and_contract() -> None:
    runner = CliRunner()
    contract = runner.invoke(app, ["herdr", "osc7501", "contract"])
    assert contract.exit_code == 0, contract.output
    assert json.loads(contract.output)["protocol"] == "OSC 7501"

    encoded = runner.invoke(
        app,
        ["herdr", "osc7501", "encode", "--app", "pi", "--state", "blocked", "--json"],
    )
    assert encoded.exit_code == 0, encoded.output
    payload = json.loads(encoded.output)
    assert payload["state"] == "blocked"
    decoded = runner.invoke(app, ["herdr", "osc7501", "decode", "--text", payload["sequence"]])
    assert decoded.exit_code == 0, decoded.output
    assert json.loads(decoded.output) == {
        "schema_version": 1,
        "app": "pi",
        "state": "blocked",
    }
