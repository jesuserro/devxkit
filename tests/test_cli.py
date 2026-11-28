from importlib.metadata import version

from typer.testing import CliRunner

from devxkit import __version__
from devxkit.main import app

runner = CliRunner()


def test_version_exits_zero() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == f"devxkit {__version__}"


def test_help_exits_zero() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "context" in result.stdout
    assert "gitnexus" in result.stdout
    assert "playwright" in result.stdout
    assert "profile" in result.stdout
    assert "project" in result.stdout
    assert "skills" in result.stdout


def test_version_matches_distribution_metadata() -> None:
    """The CLI must not ship a stale duplicate version constant."""
    assert __version__ == version("devxkit")
