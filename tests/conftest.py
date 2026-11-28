import pytest


@pytest.fixture(autouse=True)
def stable_cli_help_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep Typer help output stable in CI: wide enough and without ANSI codes."""
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setenv("NO_COLOR", "1")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "integration: requires an explicitly configured external test service",
    )
