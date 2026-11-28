"""Exercise the repository contract without GitHub or a dev branch."""

import shutil
import subprocess
from pathlib import Path

from devxkit.agent.config import load_agent_config
from devxkit.agent.github import Issue
from devxkit.agent.metadata import read_metadata
from devxkit.agent.prepare import prepare_slice
from devxkit.agent.start import start_slice
from tests.test_agent_handoff import HANDOFF

ROOT = Path(__file__).resolve().parents[1]


def test_dotfiles_config_uses_main() -> None:
    assert load_agent_config(ROOT).base_branch == "main"


def test_dotfiles_slice_prepares_and_starts_from_main(tmp_path: Path) -> None:
    shutil.copyfile(ROOT / ".project.toml", tmp_path / ".project.toml")
    (tmp_path / ".gitignore").write_text(".agent-runs/\n", encoding="utf-8")
    for args in (
        ["init", "-b", "main"],
        ["config", "user.email", "test@example.invalid"],
        ["config", "user.name", "Test"],
        ["add", "."],
        ["commit", "-m", "test baseline"],
    ):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)
    base = subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "main"])
    prepared = prepare_slice(
        tmp_path, Issue(123, "Main primary smoke", "https://example.test/123", "OPEN", HANDOFF)
    )
    assert read_metadata(prepared.run_dir).base_branch == "main"
    assert "Base branch: main" in (prepared.run_dir / "builder-prompt.md").read_text()
    plan = start_slice(tmp_path, 123, dry_run=True)
    assert plan.base_branch == "main"
    assert plan.would_create_branch
    assert plan.target_branch == "feature/123-main-primary-smoke"
    start_slice(tmp_path, 123)
    assert subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "HEAD"]) == base
    assert (
        subprocess.check_output(
            ["git", "-C", str(tmp_path), "branch", "--show-current"], text=True
        ).strip()
        == plan.target_branch
    )
    assert (
        subprocess.check_output(["git", "-C", str(tmp_path), "branch", "--list", "dev"], text=True)
        == ""
    )
