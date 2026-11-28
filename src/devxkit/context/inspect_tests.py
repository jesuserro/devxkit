"""Static test tooling and command hints."""

from pathlib import Path

from .inspect_package_scripts import inspect_package_scripts, render_package_scripts_section


def inspect_tests(root: Path, make_targets: tuple[str, ...]) -> str:
    tests_dir = root / "tests"
    pyproject_text = ""
    if (root / "pyproject.toml").is_file():
        pyproject_text = (root / "pyproject.toml").read_text(encoding="utf-8", errors="replace")
    commands = [
        target
        for target in make_targets
        if target in {"test", "check", "devxkit-check"}
        or target.startswith("bats-")
        or "pytest" in target
    ]
    lines = [
        "# Tests",
        "",
        f"- tests/: {'yes' if tests_dir.is_dir() else 'no'}",
        f"- pytest configuration: {'yes' if 'pytest' in pyproject_text else 'no'}",
        f"- Bats tests: {'yes' if (tests_dir / 'bats').is_dir() else 'no'}",
        "",
        "## Inferred Make commands",
        "",
    ]
    lines.extend(f"- `make {command}`" for command in sorted(commands))
    if not commands:
        lines.append("No common test targets detected.")
    lines.append("")
    lines.extend(render_package_scripts_section(inspect_package_scripts(root)))
    lines.append("")
    return "\n".join(lines) + "\n"
