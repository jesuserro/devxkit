"""Safety contract of the clean-HOME wheel validation script."""

from __future__ import annotations

import subprocess
from pathlib import Path

SCRIPT = Path(__file__).parent / "standalone" / "clean_home_check.sh"


def _run(arg: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), arg], capture_output=True, text=True, check=False, timeout=30
    )


def test_script_refuses_missing_or_unprepared_vdir_without_touching_it(tmp_path: Path) -> None:
    keep = tmp_path / "home" / "precious.txt"
    keep.parent.mkdir()
    keep.write_text("data", encoding="utf-8")
    (tmp_path / "work").mkdir()

    assert _run(str(tmp_path / "absent")).returncode == 2
    result = _run(str(tmp_path))

    assert result.returncode == 2
    assert "VDIR/venv/bin/devxkit must exist" in result.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == ["home", "work"]
    assert keep.read_text(encoding="utf-8") == "data"


def test_script_never_deletes_and_uses_private_mktemp_dir() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    removals = [line.strip() for line in code if line.lstrip().startswith(("rm ", "rm\t"))]
    # Only the simulated analyzer clears its own marker inside the private run dir.
    assert removals == ["rm -f .gitnexus/runner-stale"]
    assert "rm -rf" not in text
    assert 'mktemp -d "$V/clean-home.XXXXXX"' in text
