"""Safety contract of the isolated Herdr repair/retirement proof (issue #42).

The script itself needs a real Herdr 0.9.5 binary and is executed by the
operator, not by pytest; these checks pin its isolation and non-mutation
contract statically, mirroring ``test_herdr_layout_check_script.py``.
"""

from __future__ import annotations

from pathlib import Path

SCRIPT = Path(__file__).parent / "standalone" / "herdr_repair_check.sh"


def test_script_isolates_through_home_xdg_and_a_unique_socket() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert "HERDR_HOME=" not in text, "HERDR_HOME must never be set as isolation"
    assert '[ -z "${HERDR_HOME:-}" ]' in text
    for var in (
        "HOME=",
        "XDG_CONFIG_HOME=",
        "XDG_DATA_HOME=",
        "XDG_STATE_HOME=",
        "HERDR_SOCKET_PATH=",
    ):
        assert var in text, var
    assert "mktemp -d /tmp/herdr-repair.XXXXXX" in text
    assert "rm -rf" not in text and "\nrm " not in text
    # every herdr and devxkit invocation rides the isolated environment
    invocations = 0
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        is_call = (
            stripped.startswith('env "${ENVV[@]}" herdr') or 'env "${ENVV[@]}" $DEVX' in stripped
        )
        if is_call:
            invocations += 1
        elif (stripped.startswith("herdr ") or "$DEVX " in stripped) and "ENVV" not in stripped:
            raise AssertionError(f"unisolated invocation: {stripped}")
    assert invocations > 10, "the script must exercise the isolated CLI repeatedly"


def test_script_proves_each_refusal_and_mutation_in_bounded_steps() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    # the #41 evidence state is reproduced before any mutation is attempted
    assert "not token-verified" in text
    # dry-run precedes every apply
    assert text.index("cockpit repair --workspace") < text.index(
        'cockpit repair --workspace "$WID" --apply'
    )
    assert text.index(
        'retire --legacy-workspace "$LWID" --verified-complete \\\n  > "$ISO/retire-dry.out"'
    ) < text.index('retire --legacy-workspace "$LWID" --verified-complete \\\n  --apply')
    # unknown ownership stays HOLD and its tab is verified untouched afterwards
    assert "HOLD" in text
    assert "unknown-after.json" in text
    # stops only its own server
    assert 'env "${ENVV[@]}" herdr server stop' in text
