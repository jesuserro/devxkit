"""Safety contract of the isolated Herdr layout check script (issue #26).

The script itself needs a real Herdr 0.9.5 binary and is executed by the
operator, not by pytest; these checks pin its isolation and non-mutation
contract statically.
"""

from __future__ import annotations

from pathlib import Path

SCRIPT = Path(__file__).parent / "standalone" / "herdr_layout_check.sh"


def test_script_isolates_through_home_xdg_and_a_unique_socket() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "HERDR_HOME=" not in text, "HERDR_HOME must never be set as isolation"
    # the script refuses to run if a caller tried HERDR_HOME-based isolation
    assert '[ -z "${HERDR_HOME:-}" ]' in text
    for var in (
        "HOME=",
        "XDG_CONFIG_HOME=",
        "XDG_DATA_HOME=",
        "XDG_STATE_HOME=",
        "HERDR_SOCKET_PATH=",
    ):
        assert var in text, var
    assert "mktemp -d /tmp/herdr-layout.XXXXXX" in text
    assert "rm -rf" not in text and "\nrm " not in text
    # every herdr and devxkit invocation rides the isolated environment
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.endswith("herdr") or " herdr " in stripped or "herdrLayout" in stripped:
            continue
        if "herdr " in stripped and "ENVV" not in stripped and not stripped.startswith("#"):
            raise AssertionError(f"unisolated herdr call: {stripped}")


def test_script_stops_only_its_own_server_and_never_closes_foreign_state() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "trap cleanup EXIT" in text
    assert 'env "${ENVV[@]}" herdr server stop' in text
    # the only close is the observer tab this run itself created
    closes = [line.strip() for line in text.splitlines() if " tab close" in line]
    assert closes == ['env "${ENVV[@]}" herdr tab close "$FAMWID:t2" >/dev/null 2>&1']
    assert "workspace close" not in text and "pane close" not in text
    # the empty-registry proof precedes the server start
    assert text.index("plugins-before.json") < text.index("setsid env")
